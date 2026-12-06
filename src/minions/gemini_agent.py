"""Bounded Gemini tool-calling agent wired to DockerSandbox and scoped rules."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import shlex
from typing import Any

from google import genai
from google.genai import types

from .blueprint import RunState
from .rules import RuleTracker
from .sandbox import DockerSandbox

SYSTEM_INSTRUCTION = """You are an autonomous coding minion working inside /workspace.
Your job is to complete the requested change cleanly and verify it with targeted tests.
- Read relevant files before editing them.
- Keep changes minimal and idiomatic to the repository.
- Follow any [Rule: ...] instructions injected when you access files.
- When done, reply with a concise summary of what you changed and verified."""


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _tool_declarations() -> list[types.Tool]:
    """Build the 5 workspace tool schemas exposed to Gemini."""
    decls = [
        types.FunctionDeclaration(
            name="read_file",
            description="Read lines from a file in /workspace.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "path": types.Schema(type=types.Type.STRING, description="Relative path in /workspace"),
                    "start_line": types.Schema(type=types.Type.INTEGER, description="1-based start line (default 1)"),
                    "end_line": types.Schema(type=types.Type.INTEGER, description="1-based end line (default 200)"),
                },
                required=["path"],
            ),
        ),
        types.FunctionDeclaration(
            name="write_file",
            description="Create or overwrite a file in /workspace.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "path": types.Schema(type=types.Type.STRING, description="Relative path in /workspace"),
                    "content": types.Schema(type=types.Type.STRING, description="Full file contents"),
                },
                required=["path", "content"],
            ),
        ),
        types.FunctionDeclaration(
            name="edit_file",
            description="Replace an exact, unique text block inside a file in /workspace.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "path": types.Schema(type=types.Type.STRING, description="Relative path in /workspace"),
                    "old_text": types.Schema(type=types.Type.STRING, description="Exact text to replace"),
                    "new_text": types.Schema(type=types.Type.STRING, description="Replacement text"),
                },
                required=["path", "old_text", "new_text"],
            ),
        ),
        types.FunctionDeclaration(
            name="search_code",
            description="Search for a regex pattern in /workspace using ripgrep or grep.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "pattern": types.Schema(type=types.Type.STRING, description="Regex or text pattern"),
                    "path": types.Schema(type=types.Type.STRING, description="Subdirectory or '.' (default '.')"),
                },
                required=["pattern"],
            ),
        ),
        types.FunctionDeclaration(
            name="run_command",
            description="Run a shell command inside the isolated /workspace container.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "command": types.Schema(type=types.Type.STRING, description="Shell command to execute"),
                },
                required=["command"],
            ),
        ),
    ]
    return [types.Tool(function_declarations=decls)]


@dataclass
class GeminiAgent:
    """Agent implementation using Google's Gemini API and DockerSandbox."""

    sandbox: DockerSandbox
    model: str = "gemini-3.5-flash-lite"

    def _dispatch_tool(
        self,
        state: RunState,
        rules: RuleTracker,
        name: str,
        args: dict[str, Any],
    ) -> str:
        """Execute one Gemini tool call inside the container and inject scoped rules."""
        if name == "read_file":
            path = str(args["path"])
            start = int(args.get("start_line", 1))
            end = int(args.get("end_line", 200))
            script = (
                "from pathlib import Path; "
                f"lines = Path({path!r}).read_text().splitlines(); "
                f"chunk = lines[{max(start - 1, 0)}:{end}]; "
                f"print('\\n'.join(f'{{i}}: {{l}}' for i, l in enumerate(chunk, {max(start, 1)})))"
            )
            code, out = self.sandbox.exec_in_container(state, f"python3 -c {shlex.quote(script)}")
            result = out if code == 0 else f"Error reading {path}: {out}"
            return self._attach_rules(rules, path, result)

        if name == "write_file":
            path = str(args["path"])
            content_b64 = _b64(str(args["content"]))
            script = (
                "import base64; from pathlib import Path; "
                f"p = Path({path!r}); p.parent.mkdir(parents=True, exist_ok=True); "
                f"p.write_bytes(base64.b64decode({content_b64!r})); "
                f"print('Wrote', p)"
            )
            code, out = self.sandbox.exec_in_container(state, f"python3 -c {shlex.quote(script)}")
            result = out if code == 0 else f"Error writing {path}: {out}"
            return self._attach_rules(rules, path, result)

        if name == "edit_file":
            path = str(args["path"])
            old_b64 = _b64(str(args["old_text"]))
            new_b64 = _b64(str(args["new_text"]))
            script = (
                "import base64, sys; from pathlib import Path; "
                f"p = Path({path!r}); text = p.read_text(); "
                f"old = base64.b64decode({old_b64!r}).decode(); "
                f"new = base64.b64decode({new_b64!r}).decode(); "
                "count = text.count(old); "
                "sys.exit('old_text not found' if count == 0 else 'old_text not unique') if count != 1 else None; "
                "p.write_text(text.replace(old, new, 1)); print('Edited', p)"
            )
            code, out = self.sandbox.exec_in_container(state, f"python3 -c {shlex.quote(script)}")
            result = out if code == 0 else f"Error editing {path}: {out}"
            return self._attach_rules(rules, path, result)

        if name == "search_code":
            pattern = shlex.quote(str(args["pattern"]))
            target = shlex.quote(str(args.get("path", ".")))
            cmd = f"rg -n {pattern} {target} 2>/dev/null || grep -rn {pattern} {target}"
            _, out = self.sandbox.exec_in_container(state, cmd)
            return out or "(no matches)"

        if name == "run_command":
            code, out = self.sandbox.exec_in_container(state, str(args["command"]))
            return f"exit_code={code}\n{out}".strip()

        return f"Unknown tool: {name}"

    @staticmethod
    def _attach_rules(rules: RuleTracker, path: str, output: str) -> str:
        matched = rules.match_for_path(path)
        if not matched:
            return output
        return f"{output}\n\n{matched}"

    def _run_loop(self, state: RunState, initial_prompt: str, max_turns: int) -> str:
        """Run a bounded multi-turn Gemini tool-calling loop."""
        if state.worktree_path is None:
            raise RuntimeError("Worktree must be set up before running GeminiAgent.")

        client = genai.Client()
        rules = RuleTracker.from_repo(state.worktree_path)
        tools = _tool_declarations()
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            tools=tools,
        )
        messages: list[types.Content] = [
            types.Content(role="user", parts=[types.Part.from_text(text=initial_prompt)])
        ]

        for turn in range(max_turns):
            response = client.models.generate_content(
                model=self.model,
                contents=messages,
                config=config,
            )
            candidate_content = response.candidates[0].content if response.candidates else None
            if candidate_content is not None:
                messages.append(candidate_content)

            function_calls = response.function_calls or []
            if not function_calls:
                return (response.text or "Completed.").strip()

            response_parts: list[types.Part] = []
            for fc in function_calls:
                fn_name = fc.name or ""
                fn_args = dict(fc.args or {})
                print(f"  [turn {turn + 1}/{max_turns}] {fn_name}({list(fn_args.keys())})")
                output = self._dispatch_tool(state, rules, fn_name, fn_args)
                response_parts.append(
                    types.Part.from_function_response(
                        name=fn_name,
                        response={"result": output},
                    )
                )

            messages.append(types.Content(role="user", parts=response_parts))

        return f"Reached max_turns ({max_turns}) without final response."

    def implement(self, state: RunState, max_turns: int = 20) -> str:
        return self._run_loop(state, state.hydrated_context, max_turns=max_turns)

    def fix_errors(self, state: RunState, error_logs: str, max_turns: int = 10) -> str:
        repair_prompt = (
            f"Original task:\n{state.prompt}\n\n"
            f"The following checks failed. Diagnose and fix the root cause:\n{error_logs}"
        )
        return self._run_loop(state, repair_prompt, max_turns=max_turns)
