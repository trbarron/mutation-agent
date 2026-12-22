# Mutation Agent CLI

Find changes that the test suite misses. Run offline to review the gaps, or use a model to propose tests and flag possible bugs.

mutmut makes small changes ("mutants") to the code and runs the tests against each one. A mutant that no test catches is "open". When triage is enabled, rules and the selected model classify open mutants into three groups:

| Outcome | Meaning | What happens |
|---|---|---|
| `ignore` | The mutant can't change behavior, or it only changes message text. | Nothing. |
| `write_test` | The change appears to break behavior that the tests miss. | A tool-using LLM loop writes a test and must get it through every gate. |
| `report_bug` | The mutant is *safer* than the current code (for example, the current code crashes and the mutant doesn't). | A test that killed this mutant would lock the bug in, so a person is asked: "is this intended?" |

To bring this to another repository, see [PLAYBOOK.md](PLAYBOOK.md).

## Run it

```bash
uv sync --locked
uv run mutation-agent --no-llm       # full offline baseline
codex login status                              # sign in with ChatGPT via codex login if needed

uv run mutation-agent --dry-run       # mutate and triage only, change nothing
uv run mutation-agent --limit 10      # write tests, approve each one
uv run mutation-agent --auto --pr each   # no prompts, one PR per accepted test
uv run mutation-agent --diff-base origin/main   # only functions this branch changed
uv run mutation-agent --no-llm --diff-base origin/main   # CI: list open mutants, free
uv run mutation-agent --provider agy --limit 10   # use Antigravity CLI (agy)
uv run mutation-agent verify pkg.x_f__mutmut_1 tests/test_pkg.py::test_f  # verify an existing test
uv run mutation-agent install-skill               # install the agy mutation-hardening skill
uv run mutation-agent stats                       # score history and PR acceptance rate
```

Useful options:

- `--provider codex|agy|openai` selects the model provider.
- `--effort none|low|medium|high|xhigh|max` sets reasoning effort for `--provider agy` (or `AGENTIC_AGY_EFFORT`).
- `--only 'cat_finder.x_process_detection*'` limits the run to mutants whose names match.
- `--skip-mutation` reuses the last mutmut results.
- `--fresh-triage` ignores cached triage answers.
- `--file-issues` opens a GitHub issue for each possible bug.
- `--comment-pr N` posts the summary and questions on PR N.

## Choose a provider

**Codex is the default.** Install the [Codex CLI](https://developers.openai.com/codex/cli/) and use `codex login` to sign in with ChatGPT. The framework checks `codex login status` and requires ChatGPT authentication. A configured API key alone cannot enable the paid API. Use `--no-llm` for offline runs and CI.

**Antigravity (`agy`) is supported via `--provider agy`.** Install `agy` and sign in with `agy login`. The framework checks `agy usage` at startup, then runs `agy --output-format json --json-schema <schema> --sandbox --disable-slash-commands` from an isolated temporary directory so the host owns all file edits and test verification. Pin a model from `agy models` with `--triage-model` / `--model` and optionally tune reasoning with `--effort` (or `agy_effort` in `pyproject.toml` / `AGENTIC_AGY_EFFORT`). Like Codex, `agy` batches up to 32 mutations per function with at most two requests in flight and never falls back to API billing.

**The OpenAI API is opt-in.** Install the `mutation-agent[openai]` extra at the same Git revision. Set `OPENAI_API_KEY` in the environment or a local `.env`, then explicitly select `--provider openai`. This uses API billing and defaults to `gpt-5.4-mini`. Compatible endpoints must support model lookup, strict structured outputs and tool calls.

Provider precedence is `--provider`, then `AGENTIC_PROVIDER`, then `provider` under `[tool.mutation_agent]`. Valid choices are `codex`, `agy` and `openai`. Model flags override `AGENTIC_TRIAGE_MODEL` and `AGENTIC_GENERATE_MODEL`, which override `triage_model` and `generate_model` in that table. The cache distinguishes provider and requested model. Use `--fresh-triage` after a change to a CLI default model.

## Verify tests from any editor or interactive agent

Use `mutation-agent verify` to run the same deterministic gates (lint, original pass, mutmut kill, independent single-node failure on the mutant, flakiness reruns, and full configured test suite) on a test written in *any* test file:

```bash
uv run mutation-agent verify <mutant_name> <tests/test_module.py::test_name>
uv run mutation-agent verify <mutant_name> <tests/test_module.py::test_name> --json --flaky-runs 2
```

Install the bundled Antigravity skill with `uv run mutation-agent install-skill` (workspace `.agents/skills/`) or `uv run mutation-agent install-skill --global` (`~/.gemini/config/skills/`).

## What a generated test must pass

The LLM calls `try_test`. That tool runs these gates, cheapest first, and returns the first failure together with the real pytest output:

1. **Lint** (`lint.py`):
   - at least one assertion
   - refers to the mutated function
   - doesn't patch the function under test
   - no source inspection
   - doesn't expect a crash (`IndexError`, `TypeError` and similar)
   - not only print assertions
   - at most `max_test_lines` lines
2. **Inserts cleanly** (`edit.py`, using `ast`): uses a new name at module level or in an existing test class. Methods must take `self`.
3. **Passes on the original code.**
4. **Fails on the mutant.** mutmut must report a kill and the exact pytest node must independently fail inside the mutated copy. A skip, setup error, timeout or process crash fails verification.
5. **Not flaky:** passes `flaky_runs` more times on the original.
6. **The whole test file still passes.**

The model keeps the whole conversation, so each new attempt sees what went wrong. It can also stop with `report_bug` or `give_up`. In interactive mode you approve each test only after it has passed every gate.

## Safety

- **Generated code runs before approval.** Use an isolated, disposable environment. The lint checks and file guard do not sandbox Python. Keep production credentials and devices out of reach. The model receives source snippets, test context and failure output.
- mutmut keeps mutated source in `mutants/` and switches between variants at runtime. The framework never calls `mutmut apply`.
- **The test file is snapshotted before each mutant.** It is restored on any failure, including Ctrl-C, unless a test is accepted.
- **PRs are built in a temporary `git worktree` of `origin/<base>`.** Your checkout is never stashed, switched or committed to.
- With `--pr`, accepted tests are removed from your working copy after their PRs are opened, unless you pass `--keep-tests`. If publishing fails, accepted tests stay in the checkout for recovery.

## Output

Each run writes `.mutation_agent_cache/runs/<id>/`:

| File | Contents |
|---|---|
| `events.jsonl` | Every prompt, answer, tool call and gate result. |
| `triage.json` | The verdict for each open mutant. |
| `comment.md` | Summary for a PR or CI job. A diff with no targets writes only this report. |
| `bug_reports.md` | The "is this intended?" questions. |
| `accepted_tests.py` | The new tests. |
| `outcomes.json` | The result of each test-writing attempt. |
| `summary.txt` | Scores before and after, counts, and token use per model. |
| `mutmut.log` | mutmut's own output. |

`.mutation_agent_cache/history.jsonl` gets one line per run, and `stats` reads it. `triage_cache.json` stores triage answers, keyed by the provider, requested model and prompt content.

## Modules

```
cli.py            argument parsing; run / stats
pipeline.py       the loop: mutate -> triage -> generate -> report -> PRs
config.py         [tool.mutation_agent] settings
mutation.py       mutmut 3 wrapper: run, results, show, stats
source_context.py ast helpers: function source, real line numbers, the cosmetic rule, diff mode
triage.py         rule + LLM triage, schema, cache, verdict consistency check
generator.py      the tool-using loop (try_test / report_bug / give_up)
verify.py         the gates, and the test-file guard
lint.py           static checks on a generated test
edit.py           ast-based insertion of a test
codex.py          ChatGPT-authenticated Codex CLI provider
agy.py            Antigravity CLI (agy) provider
llm.py            provider interface, shared action schema, usage tracking and optional OpenAI API client
skills/           bundled Antigravity skill (mutation-hardening)
reporting.py      bug questions, summary, history, PR comment
github.py         PRs, issues and comments through git worktree + gh
runlog.py         the per-run directory
examples/         sample project, hints and consumer workflow
tests/            unit tests, and integration tests that run real mutmut
```

Run the package's own tests with `uv run pytest tests`. These tests use a scripted fake LLM, so they need no API key.

## Background

This follows Meta's mutation-guided test generation, ACH ([paper](https://arxiv.org/abs/2501.12862)). It adds two ideas from their later JiT catching work ([paper](https://arxiv.org/abs/2601.22832)): diff-scoped runs, and asking engineers a yes/no question about a behavior change instead of handing them test code.
