# Playbook: bring mutation testing to a Python repository

Steps 1 to 3 and CI work without a model or API key. Steps 4 to 7 use a model.

1. [Set up](#1-set-up)
2. [Measure the baseline](#2-measure-the-baseline)
3. [Cut the noise](#3-cut-the-noise)
4. [Write a hints file](#4-write-a-hints-file)
5. [Check the triage](#5-check-the-triage)
6. [Generate and review tests](#6-generate-and-review-tests)
7. [Answer the bug questions](#7-answer-the-bug-questions)
8. [Keep it running](#8-keep-it-running)

[Troubleshooting](#troubleshooting) and notes on [other languages](#other-languages) are at the end.

## 1. Set up

Check that the repository is ready:

- **The tests pass every time.** Mutation testing runs them hundreds of times, so fix flaky tests first.
- **The tests are fast.** Aim for seconds to a few minutes. Mark slow integration tests and leave them out of the mutation run.
- **The code is in functions or methods.** mutmut does not mutate module-level code.
- **The test environment has Python 3.12+.** Your application can target an older version.

Then follow the [quick start](../README.md#quick-start). If the project has no `pyproject.toml`, run `uv init --bare --python 3.12` first. A fuller configuration looks like this:

```toml
[tool.pytest.ini_options]
pythonpath = ["src"]                                  # omit for a flat layout
testpaths = ["tests"]
norecursedirs = ["mutants", ".mutation_agent_cache"]

[tool.mutmut]
source_paths = ["src/mypkg"]                          # flat layout: the module's filename
pytest_add_cli_args_test_selection = ["tests/"]
on_dependency_change = "rerun"

[tool.mutation_agent]
test_file = "tests/test_core.py"
base_branch = "main"
hints_file = "docs/mutation-hints.md"
```

Generated tests go into one file, so choose the one where new unit tests belong. If you want tests placed across several files, or the code refactored first, use the [interactive skill](#work-interactively) instead. The [reference](REFERENCE.md#settings) lists every setting.

Commit the configuration and lockfile. The package pins mutmut so that scores stay comparable.

## 2. Measure the baseline

```bash
uv run pytest -q
uv run mutation-agent --no-llm
```

The score is killed ÷ (total − skipped). Untested mutants, timeouts and crashes earn no credit. Record the commit and any exclusions with the score, and only compare full runs with the same settings. A refactor can change the total.

Next, see which functions have the most open mutants:

```bash
uv run mutmut results | sed -E 's/__mutmut_[0-9]+:.*//' | sort | uniq -c | sort -rn | head
```

| Pattern | What it suggests |
|---|---|
| Most survivors are in one function | It is probably hard to test. Extract functions that take their dependencies as arguments, then test those. |
| Many `no tests` mutants | No test reaches that code. This is a coverage gap, and good input for test generation. |
| Survivors in strings or constants | Check whether the value is part of the public contract. Paths, keys and status codes often are. |

## 3. Cut the noise

Exclude mutants that don't matter before you spend time or tokens on them. In `[tool.mutmut]`:

```toml
# Skip statements that start on a matching line
do_not_mutate_patterns = ['^\s*print\(', '^\s*(logger|logging|log)\.\w+\(']
# Skip whole files
do_not_mutate = ["src/mypkg/generated/*"]
# Turn off whole mutation types
disable_mutation_types = ["string.lower", "string.upper"]
```

For a single line, use `# pragma: no mutate`.

First check that the excluded calls have no side effects and that their text isn't part of a contract. Mutation Agent also ignores changes to message text and docstrings during triage, so review those verdicts if exception or log text matters to you.

## 4. Write a hints file

The model already sees the mutated function, the diff, the tests that reach it, the top of the test file and nearby pytest fixtures. Use `hints_file` for what the code can't show, in five to ten bullets:

- How external systems are faked, such as hardware libraries, cloud clients and the network.
- Which fixtures or helpers to reuse.
- What never to do, such as real network calls, writes outside a temp directory or sleeping.
- Which entry points loop forever, and how existing tests stop them.

See the [Cat Finder hints](../examples/cat_finder.md) for an example.

## 5. Check the triage

Read the [safety notes](REFERENCE.md#safety) and [set up a provider](REFERENCE.md#providers), then start small. `--limit` caps the number of mutants, but one mutant can take several model calls.

```bash
uv run mutation-agent --dry-run --limit 1
uv run mutation-agent --dry-run --limit 30
```

Compare about ten verdicts in `.mutation_agent_cache/runs/<id>/triage.json` with the code:

- **`ignore`** on a clear bug means the model is too lenient. Use a stronger triage model or add a hint.
- **`write_test`** needs a concrete input that separates the two versions. A vague one predicts a failed test.
- **`report_bug`** must describe a mutant that is *better* than your code. Read these closely: they are the most valuable output.

## 6. Generate and review tests

```bash
uv run mutation-agent --limit 10
```

Every test you see has passed [all the checks](REFERENCE.md#checks-on-tests), but it can still be a bad test. Before you keep it, ask:

- Does it test behavior someone relies on, or an accident such as an exact log string?
- Do its name and assertion make sense without knowing about the mutant?
- Does it mock only what it must? Heavy mocking means the code needs a refactor.
- Would it survive a reasonable refactor of the function?

Accepted tests stay in `test_file`. Review them with `git diff` and commit them yourself. Once you trust the results, run unattended:

```bash
uv run mutation-agent --auto --pr each    # one small PR per test
uv run mutation-agent --auto --pr batch   # one PR for the whole run
```

Close any PR that fails the review. `mutation-agent stats` compares merged with closed PRs, which is the best measure of quality.

To write tests for a branch, use `--diff-base` without `--pr`. The tests stay on your current branch, because PRs are built from the base branch and wouldn't contain your changes.

### Work interactively

The automated loop suits code that is already easy to test. For larger changes, run `uv run mutation-agent install-skill` and ask an `agy` session to harden your tests. It can read the whole repository, refactor and choose the right test file.

However a test was written, check it with:

```bash
uv run mutation-agent verify <mutant_name> tests/test_file.py::test_name
```

## 7. Answer the bug questions

`bug_reports.md` asks one question per finding: "When X, the code does Y. The mutant does Z instead. Is Y intended?" Use `--file-issues` to open these as GitHub issues.

- **Not intended:** fix the code. The mutant usually shows how.
- **Intended:** write a test that documents the behavior, so the next run doesn't ask again.

## 8. Keep it running

**On every pull request,** check the changed functions. Copy the [example workflow](../examples/mutations.yml) into `.github/workflows/` and adjust the push branch. It writes to the job summary and maintains one comment on PRs from the same repository. Forks and Dependabot get only the summary. Keep credentials and generated code out of PR jobs, and run model-backed triage separately on trusted revisions.

To run the same check locally:

```bash
git fetch origin main
uv run mutation-agent --no-llm --diff-base origin/main
```

This mode doesn't see changes to module constants or changes to tests alone. Those need a full run.

**Before each release,** repeat the full run, review new gaps and record why any remaining survivors are equivalent. You can stop when each material behavior is tested and each possible bug has a decision.

**When you upgrade,** change the pinned commit, then review the lockfile and the offline score.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Codex or `agy` cannot start | Check `codex login status` or `agy usage`, the CLI version and plan usage. Use `--no-llm` for an offline report. |
| "Model ... is not available", or every triage call fails | Check the provider error, model access and credit. Switch models with `--triage-model` and `--model`. |
| `RateLimitError ... no credits remaining` | The OpenAI API account is out of credit. |
| "The test suite fails before any change" | Fix the suite first. mutmut also refuses to run on a failing suite. |
| mutmut: "forced fail check" or "clean run" errors | The tests fail inside `mutants/`, usually because mutmut didn't copy a file. Add it to `also_copy` in `[tool.mutmut]`. |
| Results don't change after you edit a test | mutmut is reusing old results. Set `on_dependency_change = "rerun"` in `[tool.mutmut]`. |
| Every mutant is reported as a segfault on macOS | A test dependency isn't fork-safe. Set `process_isolation = "forkserver"` in `[tool.mutmut]`. |
| Generated tests keep failing at `suite` | The test leaks state, such as patched modules or changed globals. Add a hint about how existing tests clean up. |
| Generated tests keep failing at `mutant` | The triage chose a wrong input, or the mutant is equivalent. Look at the attempts in `events.jsonl`. |
| Diff mode finds no mutants | Diff mode works out module names from `source_paths`, so `src/pkg/mod.py` becomes `pkg.mod`. If mutmut uses other names in your layout, use `--only` without `--diff-base`. |

## Other languages

Mutation Agent only supports Python, but the method carries over. You need a mutation tool that lists surviving mutants with diffs and source locations, reruns a single mutant, and never leaves your real source modified.

Candidates: Stryker (JavaScript, TypeScript, C#, Scala), PIT (Java, Kotlin), cargo-mutants (Rust), gremlins or go-mutesting (Go), Infection (PHP) and Mull (C, C++).
