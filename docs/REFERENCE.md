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
uv run mutation-agent stats           # score history and PR acceptance rate
```

Useful options:

- `--only 'cat_finder.x_process_detection*'` limits the run to mutants whose names match.
- `--skip-mutation` reuses the last mutmut results.
- `--fresh-triage` ignores cached triage answers.
- `--file-issues` opens a GitHub issue for each possible bug.
- `--comment-pr N` posts the summary and questions on PR N.

## Choose a provider

**Codex is the default.** Install the [Codex CLI](https://developers.openai.com/codex/cli/) and use `codex login` to sign in with ChatGPT. The framework checks `codex login status` and requires ChatGPT authentication. A configured API key alone cannot enable the paid API. Use `--no-llm` for offline runs and CI.

The CLI receives prompts on stdin and returns schema-constrained JSON from an ephemeral, read-only session in a temporary directory. The framework runs the checks itself. Codex uses its default model with user configuration disabled. Pin a supported model with `--triage-model` and `--model` for reproducible comparisons. Codex usage counts toward your plan. Check [usage and limits](https://developers.openai.com/codex/pricing/) before large runs.

Codex triages up to 32 mutations of the same function per request with at most two requests in flight. When a new test passes all checks, the loop rechecks the remaining mutants in that function together. If Codex fails, the command stops with a nonzero exit code and keeps completed triage batches. Once access is restored, rerun the same command without `--skip-mutation` to pick up the current test file and reuse matching cache entries. There is no automatic switch to API billing.

**The OpenAI API is opt-in.** Install the `mutation-agent[openai]` extra at the same Git revision. Set `OPENAI_API_KEY` in the environment or a local `.env`, then explicitly select `--provider openai`. This uses API billing and defaults to `gpt-5.4-mini`. Compatible endpoints must support model lookup, strict structured outputs and tool calls.

Provider precedence is `--provider`, then `AGENTIC_PROVIDER`, then `provider` under `[tool.mutation_agent]`. Valid choices are `codex` and `openai`. Model flags override `AGENTIC_TRIAGE_MODEL` and `AGENTIC_GENERATE_MODEL`, which override `triage_model` and `generate_model` in that table. The cache distinguishes provider and requested model. Use `--fresh-triage` after a change to the CLI default model.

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
llm.py            provider interface, usage tracking and optional OpenAI API client
reporting.py      bug questions, summary, history, PR comment
github.py         PRs, issues and comments through git worktree + gh
runlog.py         the per-run directory
examples/         sample project, hints and consumer workflow
tests/            unit tests, and integration tests that run real mutmut
```

Run the package's own tests with `uv run pytest tests`. These tests use a scripted fake LLM, so they need no API key.

## Background

This follows Meta's mutation-guided test generation, ACH ([paper](https://arxiv.org/abs/2501.12862)). It adds two ideas from their later JiT catching work ([paper](https://arxiv.org/abs/2601.22832)): diff-scoped runs, and asking engineers a yes/no question about a behavior change instead of handing them test code.
