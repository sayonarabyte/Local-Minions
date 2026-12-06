"""CLI entrypoint for running a local Minion Blueprint."""

from __future__ import annotations

import argparse
from pathlib import Path
import uuid

from .blueprint import RunState, run_blueprint
from .gemini_agent import GeminiAgent
from .sandbox import DockerSandbox


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="minion", description="Run a local Gemini Minion.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_cmd = subparsers.add_parser("run", help="Execute a one-shot coding task.")
    run_cmd.add_argument("--repo", type=Path, required=True, help="Path to target git repository.")
    run_cmd.add_argument("--prompt", type=str, required=True, help="Task description.")
    run_cmd.add_argument("--model", type=str, default="gemini-3.5-flash-lite", help="Gemini model name.")
    run_cmd.add_argument("--image", type=str, default="minion-python:latest", help="Docker devbox image.")

    args = parser.parse_args(argv)

    if args.command == "run":
        run_id = uuid.uuid4().hex[:8]
        state = RunState(
            run_id=run_id,
            repo_path=args.repo.resolve(),
            prompt=args.prompt,
        )
        sandbox = DockerSandbox(image=args.image)
        agent = GeminiAgent(sandbox=sandbox, model=args.model)

        print(f"Starting Minion run {run_id} on {state.repo_path}...")
        final_state = run_blueprint(
            state=state,
            sandbox=sandbox,
            agent=agent,
            skip_github=True,
        )

        print("\n=== Run Summary ===")
        print(f"Status : {final_state.current_node.value}")
        print(f"Branch : {final_state.branch}")
        for entry in final_state.history:
            print(f"  {entry}")
        if final_state.last_error:
            print(f"\nLast error:\n{final_state.last_error}")
        return 0 if final_state.current_node.value == "done" else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
