# Mutation Agent

Find the gaps in a Python test suite, then fill them with tests that are proven to work.

Mutation Agent uses [mutmut](https://github.com/boxed/mutmut) to make small changes ("mutants") to your code and run your tests against each one. A mutant that no test catches is a gap:

```text
2 mutant(s) the tests still miss:

- src/age_gate/rules.py:3 `allowed` → `return age > 18`
- src/age_gate/rules.py:3 `allowed` → `return age >= 19`
```

You can stop there: the report needs no model or API key. Or let a model sort each gap into one of three outcomes:

| Outcome | Meaning | What happens |
|---|---|---|
| `ignore` | The change makes no difference worth testing. | Nothing. |
| `write_test` | The change breaks behavior that the tests miss. | The model writes a test. It must pass on your code and fail on the mutant. |
| `report_bug` | The mutant looks *better* than your code. | You are asked whether the current behavior is intended. |

## Quick start

You need macOS or Linux, Python 3.12+, [uv](https://docs.astral.sh/uv/) and a passing pytest suite.

**1. Install it in the project you want to test.** Pin a full commit SHA from this repository:

```bash
uv add --dev "mutation-agent @ git+https://github.com/trbarron/mutation-agent.git@<commit>"
```

**2. Add the settings to that project's `pyproject.toml`.**

```toml
[tool.mutmut]
source_paths = ["src/mypkg"]                      # code to mutate
pytest_add_cli_args_test_selection = ["tests/"]   # tests to run
on_dependency_change = "rerun"

[tool.mutation_agent]
test_file = "tests/test_core.py"                  # existing file that new tests go into
```

Set pytest's `testpaths` to your test directory, and add `mutants/` and `.mutation_agent_cache/` to `.gitignore`.

**3. Measure.**

```bash
uv run mutation-agent --no-llm                           # everything
uv run mutation-agent --no-llm --diff-base origin/main   # only functions you changed
```

Reports are saved in `.mutation_agent_cache/runs/<id>/`. Start with `comment.md`.

To try it on a tiny project first, follow the [age gate example](examples/age_gate/README.md).

## Write tests with a model

> [!WARNING]
> Generated tests run **before** you approve them, and nothing sandboxes them. Use a disposable environment without production credentials. The provider receives parts of your source, tests and failure output, so only use code you may share.

Choose a provider:

| Provider | Setup | Billing |
|---|---|---|
| Codex (default) | Install the [Codex CLI](https://developers.openai.com/codex/cli/) and run `codex login`. | Your ChatGPT plan |
| Antigravity | Install `agy`, run `agy login` and pass `--provider agy`. | Your Antigravity plan |
| OpenAI API | [Install the extra](docs/REFERENCE.md#openai-api-opt-in-metered), set `OPENAI_API_KEY` and pass `--provider openai`. | Metered |

Then:

```bash
uv run mutation-agent --dry-run --limit 10       # sort the gaps, write nothing
uv run mutation-agent --limit 10                 # write tests, approve each one
uv run mutation-agent --auto --pr each           # no prompts, one PR per test
```

Accepted tests are added to `test_file` for you to review and commit, unless you pass `--pr`. The Codex and Antigravity providers never fall back to a paid API.

## Check a test you wrote

`verify` runs the same checks on any test, in any test file:

```bash
uv run mutation-agent verify <mutant_name> tests/test_file.py::test_name
```

To have an interactive `agy` session find gaps, write tests across your repository and verify them, install the bundled skill:

```bash
uv run mutation-agent install-skill            # this repository
uv run mutation-agent install-skill --global   # all repositories
```

## Run it in CI

Copy [`examples/mutations.yml`](examples/mutations.yml) into `.github/workflows/`. It reports gaps in the functions each pull request changes and needs no model credentials.

## Documentation

- [Playbook](docs/PLAYBOOK.md): bring mutation testing to a repository, step by step
- [Reference](docs/REFERENCE.md): options, settings, providers, checks and output files
- [Case study](docs/CASE_STUDY.md): taking a Raspberry Pi project from 43.5% to 98.1%

## Development

```bash
uv sync --locked
uv run pytest -q
uv build --wheel
```

The tests run real mutmut on disposable Git projects. Model calls and GitHub publishing are faked, so you need no API key or GitHub account.
