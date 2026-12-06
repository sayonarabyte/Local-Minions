"""Local sandbox combining git worktrees with ephemeral Docker containers.

Git operations run on the Mac host (because a worktree's .git pointer references
the host repo's .git/worktrees directory), while agent commands, linters, and
tests execute inside a --network=none Docker container.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess

from .blueprint import CheckResult, RunState


def _truncate(text: str, max_chars: int) -> str:
    """Keep output bounded so large logs do not blow up state or LLM context."""
    if len(text) <= max_chars:
        return text
    head = max_chars // 3
    tail = max_chars - head
    omitted = len(text) - max_chars
    return f"{text[:head]}\n\n... [{omitted} chars omitted] ...\n\n{text[-tail:]}"


@dataclass
class DockerSandbox:
    """SandBox implementation backed by git worktree + --network=none Docker."""

    image: str = "minion-python:latest"
    worktrees_dir: Path = Path(".minion_worktrees")
    cpus: str = "2"
    memory: str = "2g"
    lint_cmd: str = "ruff check ."
    test_cmd: str = "pytest -q"
    max_output_chars: int = 8000

    def _run_host(
        self,
        cmd: list[str],
        cwd: Path | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            cwd=cwd,
            text=True,
            capture_output=True,
            check=check,
        )

    def exec_in_container(
        self,
        state: RunState,
        cmd: str,
        timeout: int = 60,
    ) -> tuple[int, str]:
        """Execute a shell command inside the run's isolated Docker container."""
        if not state.container_name:
            raise RuntimeError("Container is not initialized.")

        try:
            proc = subprocess.run(
                ["docker", "exec", state.container_name, "sh", "-c", cmd],
                text=True,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return 124, f"Command timed out after {timeout}s: {cmd}"

        combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
        return proc.returncode, _truncate(combined, self.max_output_chars)

    def setup(self, state: RunState) -> None:
        if state.repo_path is None:
            raise ValueError("RunState.repo_path must be set before setup().")

        repo_path = state.repo_path.resolve()
        worktree_path = (self.worktrees_dir / state.run_id).resolve()
        worktree_path.parent.mkdir(parents=True, exist_ok=True)

        state.branch = f"minion/{state.run_id}"
        state.worktree_path = worktree_path
        state.container_name = f"minion-{state.run_id}"

        self._run_host(
            ["git", "worktree", "add", str(worktree_path), "-b", state.branch, "HEAD"],
            cwd=repo_path,
        )
        self._run_host(
            [
                "docker",
                "run",
                "-d",
                "--name",
                state.container_name,
                "--network=none",
                f"--cpus={self.cpus}",
                f"--memory={self.memory}",
                "-v",
                f"{worktree_path}:/workspace",
                "-w",
                "/workspace",
                self.image,
                "sleep",
                "infinity",
            ]
        )

    def repo_overview(self, state: RunState) -> str:
        if state.worktree_path is None:
            raise RuntimeError("Worktree is not initialized.")

        proc = self._run_host(["git", "ls-files"], cwd=state.worktree_path)
        lines = proc.stdout.splitlines()
        if len(lines) > 200:
            return "\n".join(lines[:200]) + f"\n... ({len(lines) - 200} more files)"
        return "\n".join(lines)

    def has_changes(self, state: RunState) -> bool:
        if state.worktree_path is None:
            return False

        proc = self._run_host(["git", "status", "--porcelain"], cwd=state.worktree_path)
        return bool(proc.stdout.strip())

    def commit_changes(self, state: RunState, message: str) -> None:
        if state.worktree_path is None or not self.has_changes(state):
            return

        self._run_host(["git", "add", "-A"], cwd=state.worktree_path)
        self._run_host(
            [
                "git",
                "-c",
                "user.name=Minion",
                "-c",
                "user.email=minion@local",
                "commit",
                "-m",
                message,
            ],
            cwd=state.worktree_path,
        )

    def run_checks(self, state: RunState) -> CheckResult:
        lint_code, lint_out = self.exec_in_container(state, self.lint_cmd)
        if lint_code != 0:
            return CheckResult(passed=False, summary="Lint failed", logs=lint_out)

        test_code, test_out = self.exec_in_container(state, self.test_cmd)
        if test_code != 0:
            return CheckResult(passed=False, summary="Tests failed", logs=test_out)

        return CheckResult(passed=True, summary="Lint and tests passed", logs=test_out)

    def teardown(self, state: RunState) -> None:
        if state.container_name:
            self._run_host(["docker", "rm", "-f", state.container_name], check=False)

        if state.worktree_path and state.worktree_path.exists() and state.repo_path:
            self._run_host(
                ["git", "worktree", "remove", "--force", str(state.worktree_path)],
                cwd=state.repo_path.resolve(),
                check=False,
            )
