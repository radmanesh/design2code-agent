import re
from a2a.server.tasks import TaskUpdater
from a2a.types import Message, TaskState, Part, TextPart
from a2a.utils import get_message_text, new_agent_text_message
from litellm import completion
from loguru import logger

from messenger import Messenger


SYSTEM_PROMPT = """You are an expert web developer who specializes in HTML and CSS.
A user will provide you with a screenshot of a webpage.
You need to return a single html file that uses HTML and CSS to reproduce the given website.
Include all CSS code in the HTML file itself.
If it involves any images, use "rick.jpg" as the placeholder.
Some images on the webpage are replaced with a blue rectangle as the placeholder, use "rick.jpg" for those as well.
Do not hallucinate any dependencies to external files. You do not need to include JavaScript scripts for dynamic interactions.
Pay attention to things like size, text, position, and color of all the elements, as well as the overall layout.
Respond with the content of the HTML+CSS file wrapped in <html_code>...</html_code> tags."""


class Agent:
    def __init__(self, model: str):
        self.model = model
        self.messenger = Messenger()
        self.ctx_id_to_messages: dict[str, list[dict]] = {}

    def _extract_screenshot(self, user_input: str) -> tuple[str, str | None]:
        """Extract screenshot base64 from input and return remaining text and image."""
        # Try to extract screenshot from <screenshot_base64>...</screenshot_base64> tags
        match = re.search(
            r"<screenshot_base64>\s*(.*?)\s*</screenshot_base64>", user_input, re.DOTALL
        )
        if match:
            base64_image = match.group(1).strip()
            # Remove the screenshot tags from the input
            remaining_text = re.sub(
                r"<screenshot_base64>.*?</screenshot_base64>", "", user_input, flags=re.DOTALL
            ).strip()
            return remaining_text, base64_image
        return user_input, None

    async def run(self, message: Message, updater: TaskUpdater) -> None:
        """Implement Design2Code agent logic.

        Args:
            message: The incoming message
            updater: Report progress (update_status) and results (add_artifact)
        """
        user_input = get_message_text(message)
        context_id = message.context_id or "default"
        logger.info(f"Received input: {user_input[:200] if user_input else 'None'}...")

        # Extract screenshot and remaining text
        text_content, screenshot_base64 = self._extract_screenshot(user_input)

        # Initialize or get conversation history
        if context_id not in self.ctx_id_to_messages:
            self.ctx_id_to_messages[context_id] = [
                {"role": "system", "content": SYSTEM_PROMPT}
            ]

        messages = self.ctx_id_to_messages[context_id].copy()

        # Ensure system prompt is always first in messages
        has_system_prompt = any(msg.get("role") == "system" for msg in messages)
        if not has_system_prompt:
            messages.insert(0, {"role": "system", "content": SYSTEM_PROMPT})
            # Also ensure it's in stored messages
            if not any(
                msg.get("role") == "system"
                for msg in self.ctx_id_to_messages[context_id]
            ):
                self.ctx_id_to_messages[context_id].insert(
                    0, {"role": "system", "content": SYSTEM_PROMPT}
                )

        # Build user message with image if present
        user_message = None
        if screenshot_base64:
            # Add image as data URL - use list format for vision models
            image_url = f"data:image/png;base64,{screenshot_base64}"
            content = [
                {
                    "type": "image_url",
                    "image_url": {"url": image_url}
                }
            ]
            if text_content:
                content.append({
                    "type": "text",
                    "text": text_content
                })
            user_message = {
                "role": "user",
                "content": content
            }
            messages.append(user_message)
        else:
            # No image, use simple text format
            user_message = {
                "role": "user",
                "content": text_content or "Generate HTML code."
            }
            messages.append(user_message)

        # Add user message to stored conversation history
        if user_message:
            self.ctx_id_to_messages[context_id].append(user_message)

        # Ensure system prompt is still in messages before LLM call
        final_has_system = any(msg.get("role") == "system" for msg in messages)
        if not final_has_system:
            messages.insert(0, {"role": "system", "content": SYSTEM_PROMPT})

        await updater.update_status(
            TaskState.working, new_agent_text_message("Generating HTML...", context_id=context_id)
        )

        # Call LLM with vision support
        try:
            response = completion(
                messages=messages,
                model=self.model,
                temperature=0.0,
            )
            assistant_content = response.choices[0].message.content
            if not assistant_content:
                assistant_content = '<html_code>\n<!-- Error: Empty response from LLM -->\n</html_code>'
            logger.info(f"LLM response: {assistant_content[:200]}...")
        except Exception as e:
            logger.error(f"LLM error: {e}")
            assistant_content = '<html_code>\n<!-- Error: Failed to generate HTML -->\n</html_code>'

        # Add assistant response to history
        # Ensure system prompt is still in stored messages
        stored_messages = self.ctx_id_to_messages[context_id]
        if not any(msg.get("role") == "system" for msg in stored_messages):
            stored_messages.insert(0, {"role": "system", "content": SYSTEM_PROMPT})

        stored_messages.append({
            "role": "assistant",
            "content": assistant_content
        })

        # Ensure HTML is wrapped in tags
        if "<html_code>" not in assistant_content:
            assistant_content = f"<html_code>\n{assistant_content}\n</html_code>"

        # Send response back via TaskUpdater
        await updater.add_artifact(
            parts=[Part(root=TextPart(text=assistant_content))],
            name="Generated HTML",
        )
