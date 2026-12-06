# Local Minions

A local, one-shot coding agent orchestrator inspired by Stripe's Minions architecture—powered by Google's Gemini API, deterministic Blueprints, `git worktree`, and ephemeral `--network=none` Docker containers.

## Architecture

- **`src/minions/blueprint.py`**: Deterministic state machine (`HYDRATE` → `IMPLEMENT` → `LOCAL_CHECK` ↔ `FIX_LOCAL` → `DONE` / `FAILED`) with hard turn/retry budgets and JSON state persistence.
- **`src/minions/sandbox.py`**: Creates an isolated `git worktree` per run and executes code, linters (`ruff`), and tests (`pytest`) inside a `--network=none` Docker container.
- **`src/minions/rules.py`**: Loads directory-scoped `.minion/rules/*.md` files and injects matching rules just-in-time when Gemini reads or edits matching paths.
- **`src/minions/gemini_agent.py`**: Bounded Gemini tool-calling loop (`read_file`, `write_file`, `edit_file`, `search_code`, `run_command`) executed inside the container.
- **`src/minions/cli.py`**: CLI entrypoint (`minion run`).

## Prerequisites

- Python 3.11+
- Docker (e.g., Docker Desktop) running locally
- A `GEMINI_API_KEY` from Google AI Studio

## Setup

1. Build the Docker devbox image:

   ```bash
   docker build -f Dockerfile.minion -t minion-python:latest .
   ```

2. Create a virtual environment and install `minions`:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e .
   ```

3. Export your Gemini API key:

   ```bash
   export GEMINI_API_KEY="your-key-here"
   ```

## Usage

Run a one-shot task against any local git repository:

```bash
minion run \
  --repo /path/to/your/repo \
  --prompt "Add a multiply(a, b) function to src/calc.py and unit tests in tests/test_calc.py."
```

Optional flags:
- `--model`: Gemini model name (default: `gemini-3.5-flash-lite`)
- `--image`: Docker image name (default: `minion-python:latest`)

When the run finishes, inspect the committed branch in the target repository:

```bash
git -C /path/to/your/repo diff main..minion/<run_id>
```

## Scoped Rules

You can add path-scoped instructions to any target repository under `.minion/rules/*.md`:

```markdown
---
globs: ["tests/*"]
---
- Use `pytest` functions and `pytest.raises` for exception assertions.
```

Rules are injected automatically the first time Gemini reads or edits a matching file.
