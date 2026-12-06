#!/usr/bin/env python
from enum import StrEnum, Enum
import json
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Protocol


class Node(StrEnum):
    HYDRATE = "hydrate"
    IMPLEMENT = "implement"
    LOCAL_CHECK = "local_check"
    FIX_LOCAL = "fix_local"
    PUSH_AND_PR = "push_and_pr"
    WAIT_CI = "wait_ci"
    FIX_CI = "fix_ci"
    DONE = "done"
    FAILED = "failed"

def _json_default(obj: object) -> str:
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, Enum):
        return str(obj.value)
    raise TypeError(f"Not JSON serializable: {type(obj)}")

@dataclass
class CheckResult:
    passed: bool
    summary: str
    logs: str = ""

@dataclass
class RunState:
    # identify and target
    run_id: str
    repo_path: Path | None = None
    container_name: str = ""
    # sanbox fields
    branch: str = ""
    worktree_path: Path | None = None
    # context and progress
    hydrated_context: str = ""
    current_node: Node = Node.HYDRATE
    history: list[str] = field(default_factory=list)
    # budgets
    local_retries: int = 0
    ci_retries: int = 0
    max_local_retries: int = 2
    max_ci_retries: int = 1
    # output
    pr_url: str = ""
    prompt: str = ""
    last_error: str = ""
    # two helper methods
    def record(self, event: str) -> None:
        self.history.append(f"[{self.current_node.value}]{event}")
    def save(self, state_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        text = json.dumps(asdict(self), indent=2, default=_json_default)
        (state_dir / f"{self.run_id}.json").write_text(text)

class SandBox(Protocol):
    def setup(self, state: RunState) -> None:
        pass
    def repo_overview(self, state: RunState) -> str:
        pass
    def run_checks(self, state: RunState) -> CheckResult:
        pass
    def has_changes(self, state: RunState) -> bool:
        pass
    def commit_changes(self, state: RunState, message: str) -> None:
        pass
    def teardown(self, state: RunState) -> None:
        pass

class Agent(Protocol):
    def implement(self, state: RunState, max_turns: int = 20) -> str:
        pass
    def fix_errors(self, state: RunState, error_logs: str, max_turns: int = 10) -> str:
        pass

class GitHubClient(Protocol):
    def push_and_open_draft_pr(self, state: RunState) -> str:
        pass
    def push_updates(self, state: RunState) -> None:
        pass
    def watch_ci(self, state: RunState) -> CheckResult:
        pass
    def mark_pr_ready(self, state: RunState) -> None:
        pass


def run_blueprint(
    state: RunState,
    sandbox: SandBox,
    agent: Agent,
    github: GitHubClient | None = None,
    state_dir: Path = Path(".minion_runs"),
    skip_github: bool = False,
) -> RunState:
    """Drive a Minion run through the deterministic Blueprint state machine."""
    try:
        while state.current_node not in (Node.DONE, Node.FAILED):
            state.save(state_dir)

            if state.current_node == Node.HYDRATE:
                sandbox.setup(state)
                overview = sandbox.repo_overview(state)
                state.hydrated_context = (
                    f"Task:\n{state.prompt}\n\nRepository structure:\n{overview}"
                )
                state.record("Sandbox ready and context hydrated")
                state.current_node = Node.IMPLEMENT

            elif state.current_node == Node.IMPLEMENT:
                summary = agent.implement(state, max_turns=20)
                state.record(f"Implementation finished: {summary[:120]}")
                if not sandbox.has_changes(state):
                    state.last_error = "Agent produced no file changes."
                    state.current_node = Node.FAILED
                else:
                    state.current_node = Node.LOCAL_CHECK

            elif state.current_node == Node.LOCAL_CHECK:
                result = sandbox.run_checks(state)
                if result.passed:
                    sandbox.commit_changes(state, f"minion: {state.prompt[:72]}")
                    state.record("Local lint and tests passed; changes committed")
                    if skip_github or github is None:
                        state.current_node = Node.DONE
                    else:
                        state.current_node = Node.PUSH_AND_PR
                elif state.local_retries < state.max_local_retries:
                    state.local_retries += 1
                    state.last_error = result.logs
                    state.record(f"Local checks failed ({result.summary}); retry {state.local_retries}")
                    state.current_node = Node.FIX_LOCAL
                else:
                    state.last_error = result.logs
                    state.record("Exhausted local check retries")
                    state.current_node = Node.FAILED

            elif state.current_node == Node.FIX_LOCAL:
                summary = agent.fix_errors(state, state.last_error, max_turns=10)
                state.record(f"Attempted local fix: {summary[:120]}")
                state.current_node = Node.LOCAL_CHECK

            elif state.current_node == Node.PUSH_AND_PR:
                assert github is not None
                if not state.pr_url:
                    state.pr_url = github.push_and_open_draft_pr(state)
                    state.record(f"Opened draft PR: {state.pr_url}")
                else:
                    github.push_updates(state)
                    state.record("Pushed CI fix to existing PR")
                state.current_node = Node.WAIT_CI

            elif state.current_node == Node.WAIT_CI:
                assert github is not None
                ci_result = github.watch_ci(state)
                if ci_result.passed:
                    github.mark_pr_ready(state)
                    state.record("CI passed; PR marked ready for review")
                    state.current_node = Node.DONE
                elif state.ci_retries < state.max_ci_retries:
                    state.ci_retries += 1
                    state.last_error = ci_result.logs
                    state.record(f"CI failed ({ci_result.summary}); retry {state.ci_retries}")
                    state.current_node = Node.FIX_CI
                else:
                    state.last_error = ci_result.logs
                    state.record("Exhausted CI retries")
                    state.current_node = Node.FAILED

            elif state.current_node == Node.FIX_CI:
                summary = agent.fix_errors(state, state.last_error, max_turns=10)
                state.record(f"Attempted CI fix: {summary[:120]}")
                state.current_node = Node.LOCAL_CHECK

    finally:
        state.save(state_dir)
        sandbox.teardown(state)

    return state
