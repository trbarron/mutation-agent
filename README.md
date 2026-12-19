# Mutation Agent

Find gaps in a Python test suite, use Codex to propose tests, and verify each test against the original code and one specific mutation. Run locally on macOS or Linux with Python 3.12+ and pytest. The offline workflow needs neither Codex nor an API key.

## Install in another project

Install the tool **in your project's development environment** so pytest can import your application and dependencies. Choose a reviewed commit from this repository and replace `<commit>` below with its full SHA.

```bash
uv add --dev "mutation-agent @ git+https://github.com/trbarron/mutation-agent.git@<commit>"
```

Merge these settings into your project's `pyproject.toml`. Adjust both paths. The test file must already exist and be part of the mutation test selection.

```toml
[tool.mutmut]
source_paths = ["src/mypkg"]
pytest_add_cli_args_test_selection = ["tests/"]
on_dependency_change = "rerun"

[tool.mutation_agent]
test_file = "tests/test_core.py"
base_branch = "main"
```

Add `mutants/` and `.mutation_agent_cache/` to `.gitignore`. Set pytest's `testpaths` to your test directory so it skips generated copies. Commit the configuration and lockfile. Run from the project's root.

```bash
uv run --locked pytest -q
uv run --locked mutation-agent --no-llm
uv run --locked mutation-agent --no-llm --diff-base origin/main
```

Inspect the report under `.mutation_agent_cache/runs/`. A survivor can be a missing test, an equivalent change or a sign that the current code is wrong. The [playbook](docs/PLAYBOOK.md) explains how to tell them apart and includes a case study from Cat Finder.

## Propose tests with Codex

Install the Codex CLI and sign in through ChatGPT with `codex login`. Use only code you can share with the provider. The CLI receives selected code, tests and failure output. Generated tests execute **before** you approve keeping them. Run this step in a disposable environment with restricted access to the network, files and credentials.

```bash
codex login status
uv run --locked mutation-agent --dry-run --limit 10
uv run --locked mutation-agent --limit 10
```

Codex uses your plan allowance. There is no automatic API fallback. To opt in to API billing, install the `openai` extra and select `--provider openai`. See the [CLI reference](docs/REFERENCE.md) for model selection, quality checks and optional GitHub actions.

## Verify the installation

[Run the age threshold example](examples/age_gate/README.md) to check the full offline measurement on a small project. It starts with two passing tests and two surviving mutations. A single boundary test should kill both. The [consumer workflow](examples/mutations.yml) runs changed-function checks without model credentials.

## Upgrading from 0.1

Version 2 replaces the previous CLI and removes Mutahunter. Move source paths, the target test file and the base branch into the configuration above. Run from the target project's root. Use `--fresh-triage` to ignore cached decisions. `--auto` keeps verified tests locally. Publishing requires `--pr each` or `--pr batch`. The `python -m mutation_agent` entry point remains available.

## Develop this package

```bash
uv sync --locked
uv run --locked pytest -q
uv build --wheel
```

The tests run real mutmut against disposable Git projects. Model calls and GitHub publishing are simulated. No API keys or GitHub account are required. Update the package in one place, then upgrade each consuming repository by changing its pinned revision and reviewing its lockfile and offline score.
