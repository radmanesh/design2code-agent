from typing import Any
import base64
import json
import re
import pytest
import httpx
from uuid import uuid4

from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.types import Message, Part, Role, TextPart


# A2A validation helpers - adapted from https://github.com/a2aproject/a2a-inspector/blob/main/backend/validators.py

def validate_agent_card(card_data: dict[str, Any]) -> list[str]:
    """Validate the structure and fields of an agent card."""
    errors: list[str] = []

    # Use a frozenset for efficient checking and to indicate immutability.
    required_fields = frozenset(
        [
            'name',
            'description',
            'url',
            'version',
            'capabilities',
            'defaultInputModes',
            'defaultOutputModes',
            'skills',
        ]
    )

    # Check for the presence of all required fields
    for field in required_fields:
        if field not in card_data:
            errors.append(f"Required field is missing: '{field}'.")

    # Check if 'url' is an absolute URL (basic check)
    if 'url' in card_data and not (
        card_data['url'].startswith('http://')
        or card_data['url'].startswith('https://')
    ):
        errors.append(
            "Field 'url' must be an absolute URL starting with http:// or https://."
        )

    # Check if capabilities is a dictionary
    if 'capabilities' in card_data and not isinstance(
        card_data['capabilities'], dict
    ):
        errors.append("Field 'capabilities' must be an object.")

    # Check if defaultInputModes and defaultOutputModes are arrays of strings
    for field in ['defaultInputModes', 'defaultOutputModes']:
        if field in card_data:
            if not isinstance(card_data[field], list):
                errors.append(f"Field '{field}' must be an array of strings.")
            elif not all(isinstance(item, str) for item in card_data[field]):
                errors.append(f"All items in '{field}' must be strings.")

    # Check skills array
    if 'skills' in card_data:
        if not isinstance(card_data['skills'], list):
            errors.append(
                "Field 'skills' must be an array of AgentSkill objects."
            )
        elif not card_data['skills']:
            errors.append(
                "Field 'skills' array is empty. Agent must have at least one skill if it performs actions."
            )

    return errors


def _validate_task(data: dict[str, Any]) -> list[str]:
    errors = []
    if 'id' not in data:
        errors.append("Task object missing required field: 'id'.")
    if 'status' not in data or 'state' not in data.get('status', {}):
        errors.append("Task object missing required field: 'status.state'.")
    return errors


def _validate_status_update(data: dict[str, Any]) -> list[str]:
    errors = []
    if 'status' not in data or 'state' not in data.get('status', {}):
        errors.append(
            "StatusUpdate object missing required field: 'status.state'."
        )
    return errors


def _validate_artifact_update(data: dict[str, Any]) -> list[str]:
    errors = []
    if 'artifact' not in data:
        errors.append(
            "ArtifactUpdate object missing required field: 'artifact'."
        )
    elif (
        'parts' not in data.get('artifact', {})
        or not isinstance(data.get('artifact', {}).get('parts'), list)
        or not data.get('artifact', {}).get('parts')
    ):
        errors.append("Artifact object must have a non-empty 'parts' array.")
    return errors


def _validate_message(data: dict[str, Any]) -> list[str]:
    errors = []
    if (
        'parts' not in data
        or not isinstance(data.get('parts'), list)
        or not data.get('parts')
    ):
        errors.append("Message object must have a non-empty 'parts' array.")
    if 'role' not in data or data.get('role') != 'agent':
        errors.append("Message from agent must have 'role' set to 'agent'.")
    return errors


def validate_event(data: dict[str, Any]) -> list[str]:
    """Validate an incoming event from the agent based on its kind."""
    if 'kind' not in data:
        return ["Response from agent is missing required 'kind' field."]

    kind = data.get('kind')
    validators = {
        'task': _validate_task,
        'status-update': _validate_status_update,
        'artifact-update': _validate_artifact_update,
        'message': _validate_message,
    }

    validator = validators.get(str(kind))
    if validator:
        return validator(data)

    return [f"Unknown message kind received: '{kind}'."]


# A2A messaging helpers

def create_blank_image_base64() -> str:
    """Create a minimal 1x1 transparent PNG and return it as base64 string."""
    # Minimal valid 1x1 transparent PNG (67 bytes)
    # PNG signature + IHDR + IDAT + IEND chunks
    png_bytes = bytes([
        0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A,  # PNG signature
        0x00, 0x00, 0x00, 0x0D,  # IHDR chunk length
        0x49, 0x48, 0x44, 0x52,  # IHDR
        0x00, 0x00, 0x00, 0x01,  # width: 1
        0x00, 0x00, 0x00, 0x01,  # height: 1
        0x08, 0x06, 0x00, 0x00, 0x00,  # bit depth, color type, compression, filter, interlace
        0x1F, 0x15, 0xC4, 0x89,  # CRC
        0x00, 0x00, 0x00, 0x0A,  # IDAT chunk length
        0x49, 0x44, 0x41, 0x54,  # IDAT
        0x78, 0x9C, 0x63, 0x00, 0x01, 0x00, 0x00, 0x05, 0x00, 0x01,  # compressed data
        0x0D, 0x0A, 0x2D, 0xB4,  # CRC
        0x00, 0x00, 0x00, 0x00,  # IEND chunk length
        0x49, 0x45, 0x4E, 0x44,  # IEND
        0xAE, 0x42, 0x60, 0x82,  # CRC
    ])
    return base64.b64encode(png_bytes).decode('utf-8')


async def send_text_message(text: str, url: str, context_id: str | None = None, streaming: bool = False):
    async with httpx.AsyncClient(timeout=10) as httpx_client:
        resolver = A2ACardResolver(httpx_client=httpx_client, base_url=url)
        agent_card = await resolver.get_agent_card()
        config = ClientConfig(httpx_client=httpx_client, streaming=streaming)
        factory = ClientFactory(config)
        client = factory.create(agent_card)

        msg = Message(
            kind="message",
            role=Role.user,
            parts=[Part(TextPart(text=text))],
            message_id=uuid4().hex,
            context_id=context_id,
        )

        events = [event async for event in client.send_message(msg)]

    return events


async def send_screenshot_message(
    screenshot_base64: str,
    text: str | None = None,
    url: str = "",
    context_id: str | None = None,
    streaming: bool = False,
    timeout: int = 60,
):
    """Send a message with a screenshot to the agent.

    Args:
        screenshot_base64: Base64-encoded image data
        text: Optional text to include with the screenshot
        url: Agent URL
        context_id: Optional context ID for conversation continuity
        streaming: Whether to use streaming mode
        timeout: Request timeout in seconds (default: 60 for LLM calls)

    Returns:
        List of events from the agent response
    """
    # Wrap screenshot in tags as expected by the agent
    message_text = f"<screenshot_base64>{screenshot_base64}</screenshot_base64>"
    if text:
        message_text += f"\n{text}"

    async with httpx.AsyncClient(timeout=timeout) as httpx_client:
        resolver = A2ACardResolver(httpx_client=httpx_client, base_url=url)
        agent_card = await resolver.get_agent_card()
        config = ClientConfig(httpx_client=httpx_client, streaming=streaming)
        factory = ClientFactory(config)
        client = factory.create(agent_card)

        msg = Message(
            kind="message",
            role=Role.user,
            parts=[Part(TextPart(text=message_text))],
            message_id=uuid4().hex,
            context_id=context_id,
        )

        events = [event async for event in client.send_message(msg)]

    return events


def extract_text_from_parts(parts: list[Any]) -> str:
    """Extract text content from message/artifact parts."""
    text_chunks = []
    for part in parts:
        # Handle Part objects directly
        if hasattr(part, "root") and hasattr(part.root, "text"):
            text_chunks.append(part.root.text)
        elif hasattr(part, "root") and hasattr(part.root, "data"):
            text_chunks.append(json.dumps(part.root.data, indent=2))
        # Handle dict representation - check if it has 'root' wrapper or direct structure
        elif isinstance(part, dict):
            # Case 1: Parts with 'root' wrapper: {"root": {"kind": "text", "text": "..."}}
            if "root" in part:
                root = part.get("root", {})
                if isinstance(root, dict):
                    if root.get("kind") == "text":
                        text_chunks.append(root.get("text", ""))
                    elif root.get("kind") == "data":
                        # Data parts are JSON serialized
                        text_chunks.append(json.dumps(root.get("data", {}), indent=2))
            # Case 2: Direct structure without 'root': {"kind": "text", "text": "..."}
            elif "kind" in part:
                if part.get("kind") == "text":
                    text_chunks.append(part.get("text", ""))
                elif part.get("kind") == "data":
                    text_chunks.append(json.dumps(part.get("data", {}), indent=2))
    return "\n".join(text_chunks)


# A2A conformance tests

def test_agent_card(agent):
    """Validate agent card structure and required fields."""
    response = httpx.get(f"{agent}/.well-known/agent-card.json")
    assert response.status_code == 200, "Agent card endpoint must return 200"

    card_data = response.json()
    errors = validate_agent_card(card_data)

    assert not errors, f"Agent card validation failed:\n" + "\n".join(errors)

@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [True, False])
async def test_message(agent, streaming):
    """Test that agent returns valid A2A message format."""
    events = await send_text_message("Hello", agent, streaming=streaming)

    all_errors = []
    for event in events:
        match event:
            case Message() as msg:
                errors = validate_event(msg.model_dump())
                all_errors.extend(errors)

            case (task, update):
                errors = validate_event(task.model_dump())
                all_errors.extend(errors)
                if update:
                    errors = validate_event(update.model_dump())
                    all_errors.extend(errors)

            case _:
                pytest.fail(f"Unexpected event type: {type(event)}")

    assert events, "Agent should respond with at least one event"
    assert not all_errors, f"Message validation failed:\n" + "\n".join(all_errors)

# Add your custom tests here


@pytest.mark.asyncio
async def test_screenshot_generation(agent):
    """Test that agent correctly processes screenshot and returns HTML wrapped in html_code tags."""
    # Create blank image
    screenshot_base64 = create_blank_image_base64()

    # Send screenshot message to agent
    events = await send_screenshot_message(
        screenshot_base64=screenshot_base64,
        text="Generate HTML from this screenshot.",
        url=agent,
        streaming=False,
        timeout=60,
    )

    # Validate events structure and extract HTML content
    all_errors = []
    html_content = None

    for event in events:
        match event:
            case Message() as msg:
                errors = validate_event(msg.model_dump())
                all_errors.extend(errors)
                # Extract text from message parts if present
                msg_dict = msg.model_dump()
                parts = msg_dict.get("parts", [])
                if parts:
                    text = extract_text_from_parts(parts)
                    if text and "<html_code>" in text:
                        html_content = text

            case (task, update):
                # Validate task
                errors = validate_event(task.model_dump())
                all_errors.extend(errors)

                # Validate update if present
                if update:
                    errors = validate_event(update.model_dump())
                    all_errors.extend(errors)

                    # Extract artifact content if it's an artifact-update
                    update_dict = update.model_dump()
                    if update_dict.get("kind") == "artifact-update":
                        artifact = update_dict.get("artifact", {})
                        parts = artifact.get("parts", [])
                        if parts:
                            text = extract_text_from_parts(parts)
                            if text and "<html_code>" in text:
                                html_content = text

                # Check task artifacts - try both object and dict access
                task_dict = task.model_dump()

                # Method 1: Check artifacts from task dict
                if "artifacts" in task_dict and task_dict["artifacts"]:
                    for artifact in task_dict["artifacts"]:
                        parts = artifact.get("parts", [])
                        if parts:
                            text = extract_text_from_parts(parts)
                            if text and "<html_code>" in text:
                                html_content = text

                # Method 2: Check artifacts from task object directly
                if hasattr(task, "artifacts") and task.artifacts:
                    for artifact in task.artifacts:
                        text = None
                        if hasattr(artifact, "parts"):
                            # Convert Part objects to dicts for extraction
                            parts_list = []
                            for part in artifact.parts:
                                if hasattr(part, "model_dump"):
                                    parts_list.append(part.model_dump())
                                else:
                                    parts_list.append(part)
                            if parts_list:
                                text = extract_text_from_parts(parts_list)
                        elif hasattr(artifact, "model_dump"):
                            artifact_dict = artifact.model_dump()
                            parts = artifact_dict.get("parts", [])
                            if parts:
                                text = extract_text_from_parts(parts)

                        if text and "<html_code>" in text:
                            html_content = text

            case _:
                # Unknown event type - validate it if possible
                if hasattr(event, "model_dump"):
                    errors = validate_event(event.model_dump())
                    all_errors.extend(errors)
                else:
                    pytest.fail(f"Unexpected event type: {type(event)}")

    # Assert we received events
    assert events, "Agent should respond with at least one event"

    # Debug: Print event types if html_content is None
    if html_content is None:
        event_info = []
        for event in events:
            if isinstance(event, tuple) and len(event) == 2:
                task, update = event
                task_dict = task.model_dump()
                event_info.append(f"Task: {task_dict.get('kind')}, artifacts: {task_dict.get('artifacts')}, has_attr_artifacts: {hasattr(task, 'artifacts')}")
                if hasattr(task, "artifacts"):
                    event_info.append(f"  task.artifacts = {task.artifacts}")
                if update:
                    update_dict = update.model_dump()
                    event_info.append(f"  Update: {update_dict.get('kind')}")
            else:
                event_info.append(f"Event type: {type(event)}")
        pytest.fail(f"HTML content not found in response. Events: {event_info}")

    # Assert no validation errors
    assert not all_errors, f"Event validation failed:\n" + "\n".join(all_errors)

    # Assert HTML content is present and wrapped in html_code tags
    assert html_content is not None, "Response should contain HTML content wrapped in <html_code> tags"

    # Remove markdown code fences if present (some LLMs wrap output in ```html...```)
    if html_content.startswith("```") and "```" in html_content[3:]:
        # Remove markdown code fences
        lines = html_content.split("\n")
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        html_content = "\n".join(lines)

    assert "<html_code>" in html_content, "HTML content should start with <html_code> tag"
    assert "</html_code>" in html_content, "HTML content should end with </html_code> tag"

    # Extract HTML code between tags and validate it's not empty
    html_match = re.search(r'<html_code>(.*?)</html_code>', html_content, re.DOTALL)
    assert html_match is not None, "HTML should be properly wrapped in <html_code>...</html_code> tags"

    html_code = html_match.group(1).strip()
    assert len(html_code) > 0, "HTML code should not be empty"
