import argparse
import uvicorn
from dotenv import load_dotenv

load_dotenv()

from a2a.server.apps import A2AStarletteApplication
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentSkill,
)
from loguru import logger

from executor import Executor


def prepare_agent_card(url: str) -> AgentCard:
    """Create the agent card for the design2code agent."""
    skill = AgentSkill(
        id="html_generation",
        name="HTML Generation",
        description="Generates HTML code from screenshot images for Design2Code evaluation",
        tags=["benchmark", "design2code"],
        examples=[],
    )
    return AgentCard(
        name="design2code_agent",
        description="HTML generation agent for Design2Code evaluation",
        url=url,
        version="1.0.0",
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        capabilities=AgentCapabilities(),
        skills=[skill],
    )


def main():
    parser = argparse.ArgumentParser(description="Run the design2code agent.")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Host to bind the server")
    parser.add_argument("--port", type=int, default=9009, help="Port to bind the server")
    parser.add_argument("--card-url", type=str, help="External URL for the agent card")
    parser.add_argument("--agent-llm", type=str, default="openai/gpt-4o", help="LLM model to use")
    args = parser.parse_args()

    logger.info("Starting design2code agent...")
    card = prepare_agent_card(args.card_url or f"http://{args.host}:{args.port}/")

    request_handler = DefaultRequestHandler(
        agent_executor=Executor(model=args.agent_llm),
        task_store=InMemoryTaskStore(),
    )

    app = A2AStarletteApplication(
        agent_card=card,
        http_handler=request_handler,
    )

    uvicorn.run(
        app.build(),
        host=args.host,
        port=args.port,
        timeout_keep_alive=300,
    )


if __name__ == '__main__':
    main()
