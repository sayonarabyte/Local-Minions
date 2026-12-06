"""Directory-scoped rule loader for just-in-time context injection."""

from __future__ import annotations

from dataclasses import dataclass, field
import fnmatch
import json
from pathlib import Path


@dataclass(frozen=True)
class ScopedRule:
    """A markdown rule scoped to one or more file glob patterns."""

    name: str
    globs: list[str]
    body: str


def _parse_rule_file(path: Path) -> ScopedRule | None:
    """Parse a .minion/rules/*.md file with optional YAML-style glob frontmatter."""
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return None

    globs: list[str] = ["*"]
    body = text

    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            header, body = parts[1].strip(), parts[2].strip()
            for line in header.splitlines():
                if line.strip().startswith("globs:"):
                    raw = line.split(":", 1)[1].strip()
                    if raw.startswith("["):
                        globs = [str(g) for g in json.loads(raw)]
                    else:
                        globs = [g.strip().strip("\"'") for g in raw.split(",") if g.strip()]

    if not body:
        return None
    return ScopedRule(name=path.name, globs=globs, body=body)


def load_rules(repo_root: Path) -> list[ScopedRule]:
    """Load all scoped rule files from <repo_root>/.minion/rules/*.md."""
    rules_dir = repo_root / ".minion" / "rules"
    if not rules_dir.is_dir():
        return []

    rules: list[ScopedRule] = []
    for path in sorted(rules_dir.glob("*.md")):
        rule = _parse_rule_file(path)
        if rule is not None:
            rules.append(rule)
    return rules


@dataclass
class RuleTracker:
    """Tracks which scoped rules have already been injected during a run."""

    rules: list[ScopedRule]
    seen: set[str] = field(default_factory=set)

    @classmethod
    def from_repo(cls, repo_root: Path) -> RuleTracker:
        return cls(rules=load_rules(repo_root))

    def match_for_path(self, rel_path: str) -> str:
        """Return formatted text for any unseen rules matching `rel_path`."""
        normalized = rel_path.lstrip("./")
        matched: list[str] = []

        for rule in self.rules:
            if rule.name in self.seen:
                continue
            if any(fnmatch.fnmatch(normalized, pattern) for pattern in rule.globs):
                self.seen.add(rule.name)
                matched.append(f"[Rule: {rule.name}]\n{rule.body}")

        return "\n\n".join(matched)
