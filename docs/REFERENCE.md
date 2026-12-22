# Reference

- [Commands](#commands)
- [Settings](#settings)
- [Providers](#providers)
- [Checks on tests](#checks-on-tests)
- [Safety](#safety)
- [Output files](#output-files)
- [Upgrading from 0.1](#upgrading-from-01)
- [Code layout](#code-layout)

## Commands

```bash
uv run mutation-agent [run] [options]   # mutate, triage and write tests (the default)
uv run mutation-agent verify <mutant_name> <test_file.py::test_name>   # check an existing test
uv run mutation-agent stats             # score history and PR acceptance rate
uv run mutation-agent install-skill     # install the Antigravity skill
```

`python -m mutation_agent` works too.

### `run`

**Choose what to test**

| Option | Effect |
|---|---|
| `--diff-base REF` | Only functions changed since the merge base with `REF`, including uncommitted edits to tracked files. |
| `--only GLOB` | Only mutants whose name matches, such as `'cat_finder.x_process_detection*'`. |
| `--limit N` | At most `N` open mutants. With a model, mutants that the built-in rules ignore don't count. |
| `--skip-mutation` | Reuse the last mutmut results. |

**Choose how far to go**

| Option | Effect |
|---|---|
| `--no-llm` | Report open mutants without a model. |
| `--dry-run` | Mutate and triage, but write no tests. |
| `--auto` | Keep every test that passes the checks, without asking. |
| `--max-attempts N` | Tries allowed per mutant. Overrides `max_attempts`. |
| `--no-final-score` | Skip the last full mutmut run. |
| `--max-children N` | Number of parallel mutmut workers. |

**Choose the model**

| Option | Effect |
|---|---|
| `--provider codex\|agy\|openai` | See [Providers](#providers). |
| `--triage-model NAME` | Model for triage. |
| `--model NAME` | Model for writing tests. |
| `--effort LEVEL` | Reasoning effort for `agy`: `none`, `low`, `medium`, `high`, `xhigh` or `max`. |
| `--fresh-triage` | Ignore cached triage answers. |

**Publish to GitHub** (requires the `gh` CLI)

| Option | Effect |
|---|---|
| `--pr each\|batch` | Open one PR per accepted test, or one for the whole run. Can't be combined with `--diff-base`. |
| `--keep-tests` | With `--pr`, also keep the tests in your checkout. |
| `--file-issues` | Open an issue for each possible bug. |
| `--comment-pr N` | Post the summary and questions as a new comment on PR `N`. |

### `verify`

Runs the [checks](#checks-on-tests) on a test that already exists, in any test file. It exits with 0 if the test passes them all.

| Option | Effect |
|---|---|
| `--flaky-runs N` | Extra passes required on the original code. Overrides `flaky_runs`. |
| `--no-lint` | Skip the lint check. |
| `--no-suite` | Skip the full test suite. |
| `--json` | Print the result as JSON. |

### `install-skill`

Installs the `mutation-hardening` skill, which guides an interactive `agy` session through finding gaps, writing tests and running `verify`.

| Option | Installs into |
|---|---|
| none | `.agents/skills/mutation-hardening/` in the current directory |
| `--global` | `~/.gemini/config/skills/mutation-hardening/` |
| `--dest DIR` | `DIR` |

## Settings

Settings live under `[tool.mutation_agent]` in `pyproject.toml`. `source_paths` is always required, here or in `[tool.mutmut]`. `test_file` is required unless you use `--no-llm`.

| Setting | Default | Meaning |
|---|---|---|
| `test_file` | | The existing file that new tests are added to. |
| `source_paths` | from `[tool.mutmut]` | Code to mutate. |
| `test_paths` | mutmut's test selection, then `test_file` | Tests to run as the full suite. |
| `base_branch` | `"main"` | Branch that PRs target. |
| `hints_file` | none | Notes about your project to include in prompts. |
| `provider` | `"codex"` | `"codex"`, `"agy"` or `"openai"`. |
| `triage_model`, `generate_model` | provider's default | Models for each stage. |
| `agy_effort` | `agy`'s default | Reasoning effort for `agy`. |
| `max_attempts` | `5` | Tries allowed per mutant. |
| `flaky_runs` | `3` | Extra passes required on the original code. |
| `max_test_lines` | `60` | Longest test accepted, in non-blank lines. |
| `allow_crash_errors` | `[]` | Built-in exceptions that tests may expect, such as `["KeyError"]`, if they are part of your contract. |
| `triage_workers` | `5` | Parallel triage requests. Codex and `agy` use at most 2. |
| `pytest_timeout` | `300` | Seconds allowed per pytest run. |
| `pr_label` | `"agentic-test"` | Label for PRs. `stats` counts PRs by this label. |
| `issue_label` | `"agentic-bug-report"` | Label for issues. |

These environment variables override the file. Command-line options override both.

| Variable | Same as |
|---|---|
| `AGENTIC_PROVIDER` | `--provider` |
| `AGENTIC_TRIAGE_MODEL` | `--triage-model` |
| `AGENTIC_GENERATE_MODEL` | `--model` |
| `AGENTIC_AGY_EFFORT` | `--effort` |
| `AGENTIC_COMMENT_PR` | `--comment-pr`, only with `--diff-base` |

## Providers

### Codex (default)

Install the [Codex CLI](https://developers.openai.com/codex/cli/) and sign in to ChatGPT with `codex login`. An API key alone is not accepted, so a run can't start API billing by accident. Usage counts toward your plan; check the [limits](https://developers.openai.com/codex/pricing/) before a large run.

Each request runs in an ephemeral, read-only session with your Codex user configuration disabled.

### Antigravity

Install `agy`, sign in with `agy login` and pass `--provider agy`. Mutation Agent runs `agy usage` at startup to check that you are signed in. Each request runs with `--sandbox` and slash commands disabled. Run `agy models` to list models, and use `--effort` to tune reasoning.

### Codex and Antigravity runs

- The CLI runs in a temporary directory and returns JSON. Mutation Agent edits files and runs the checks itself.
- Triage sends up to 32 mutants of one function per request, with at most two requests at a time.
- If the provider fails, the run stops with a nonzero exit code and keeps the triage batches it completed. Rerun the same command without `--skip-mutation` to continue from the cache. It never switches to API billing.
- Pin models with `--triage-model` and `--model` when you need comparable runs. After a CLI's default model changes, use `--fresh-triage`.

### OpenAI API (opt-in, metered)

Install the `openai` extra by using `mutation-agent[openai]` in the install command. Set `OPENAI_API_KEY` in the environment or a local `.env`, then pass `--provider openai`. The default model is `gpt-5.4-mini`.

To use a compatible endpoint, set `OPENAI_BASE_URL`. It must support model lookup, strict structured outputs and tool calls.

## Checks on tests

Every generated test must pass these checks, in this order. The first failure goes back to the model with the real pytest output, and the model tries again, reports a bug or gives up. `verify` runs the same checks except insertion.

1. **Lint.** The test:
   - has at least one assertion, and not only on printed output
   - refers to the mutated function without patching it
   - does not inspect source code
   - does not expect a crash, such as `IndexError` or `TypeError`, unless `allow_crash_errors` permits it
   - is no longer than `max_test_lines`
2. **Insertion.** It fits into the test file under a new name, at module level or in an existing class.
3. **Original code.** It passes.
4. **Mutant.** mutmut reports a kill, and the new test fails on its own against the mutant. A skip, setup error, timeout or process crash does not count.
5. **Flakiness.** It passes `flaky_runs` more times on the original code.
6. **Test suite.** The full configured suite still passes.

You are only asked to approve tests that pass every check.

## Safety

- **Generated code runs before approval and is not sandboxed.** Use a disposable environment and keep production credentials and devices out of reach.
- **Your source is never mutated in place.** mutmut works on copies in `mutants/`.
- **The test file is restored** after any failure, including Ctrl-C, unless a test is accepted. Other side effects of generated code cannot be undone.
- **Credentials are withheld.** Common OpenAI, Google, AWS and GitHub credentials are removed from the environment of pytest, mutmut and the provider CLIs. Credential files and other variables are still reachable.
- **PRs are built in a temporary Git worktree** of `origin/<base_branch>`. Your checkout is never stashed, switched or committed to.
- **With `--pr`, accepted tests are removed from your checkout** once their PRs are open, unless you pass `--keep-tests`. If publishing fails, they stay.

## Output files

Each run writes to `.mutation_agent_cache/runs/<id>/`. A diff with nothing to test stops after `comment.md`.

| File | Contents |
|---|---|
| `comment.md` | Readable report for a PR or CI job. |
| `summary.txt` | Scores before and after, counts, and token use per model. |
| `bug_reports.md` | The "is this intended?" questions. |
| `triage.json` | The verdict for each open mutant. |
| `accepted_tests.py` | The new tests. |
| `outcomes.json` | The result of each attempt to write a test. |
| `events.jsonl` | Log of prompts, answers, tool calls and check results. |
| `mutmut.log` | mutmut's own output. |

Two files are shared between runs: `history.jsonl`, which `stats` reads, and `triage_cache.json`, which reuses a verdict while the provider, model, code, covering tests and hints stay the same.

## Upgrading from 0.1

Version 2 replaces the previous CLI and removes Mutahunter.

- Move the source paths, test file and base branch into the [settings](#settings).
- Run from the root of the project you are testing.
- `--auto` now keeps verified tests locally. To publish them, add `--pr each` or `--pr batch`.

## Code layout

| Module | Purpose |
|---|---|
| `cli.py` | Command-line options. |
| `pipeline.py` | The main loop: mutate, triage, generate, report, publish. |
| `config.py` | Settings. |
| `mutation.py` | mutmut wrapper. |
| `source_context.py` | Function source, line numbers, cosmetic-change rule and diff mode. |
| `triage.py` | Verdicts, prompts and cache. |
| `generator.py` | The test-writing loop. |
| `verify.py`, `lint.py`, `edit.py` | Checks, static rules and test insertion. |
| `codex.py`, `agy.py`, `llm.py` | Codex, Antigravity and OpenAI providers. |
| `skills/` | The bundled Antigravity skill. |
| `reporting.py`, `runlog.py` | Reports, history and run logs. |
| `github.py` | PRs, issues and comments. |

The design follows Meta's work on [mutation-guided test generation](https://arxiv.org/abs/2501.12862). Diff-scoped runs and yes/no questions about behavior come from their later work on [just-in-time catching tests](https://arxiv.org/abs/2601.22832).
