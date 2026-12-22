---
name: mutation-hardening
description: >-
  Harden a Python repository's test suite with mutmut and mutation-agent. Use when
  asked to find test gaps, kill surviving mutants, improve test coverage/quality via
  mutation testing, or audit changed functions on a branch.
---

# Mutation-Guided Test Hardening

Find real gaps in a Python test suite using `mutmut` and `mutation-agent`, triage survivors carefully so you never lock in bugs, write clean idiomatic tests in the right test files, and verify every new test deterministically.

## 1. Measure the baseline (offline, zero extra LLM calls)

Ensure the existing test suite passes first, then run offline mutation analysis:

```bash
uv run pytest -q
# Full repository baseline:
uv run mutation-agent --no-llm
# Or only functions changed on the current branch:
uv run mutation-agent --no-llm --diff-base origin/main
```

Inspect the latest run under `.mutation_agent_cache/runs/<id>/triage.json` (contains every surviving/untested mutant with its diff, real line number, and covering tests).

Check where open mutants cluster before writing tests:

```bash
uv run mutmut results | sed -E 's/__mutmut_[0-9]+:.*//' | sort | uniq -c | sort -rn | head
```

If one large function (e.g., `main()` or a hardware/IO orchestrator) holds a large share of survivors, consider proposing a small dependency-injection refactor before writing brittle mock-heavy tests.

## 2. Three-way triage (do NOT blindly kill every mutant)

Read the mutated function, its callers, `conftest.py`, and nearby tests. For each surviving mutant (skipping those already marked `ignore` by rules), decide which behavior is better **before** deciding what to do:

1. **`ignore`** — Equivalent (no input can distinguish original from mutant) or purely cosmetic (log/error text that is not part of the public contract). Leave it alone and note why.
2. **`report_bug`** — The mutant is *safer or more correct* than the original (for example, the original crashes with `IndexError`/`KeyError`/`TypeError`, drops an error, or leaks a resource that the mutant handles). **Never write a test that locks in a crash or bug.** Instead, record a yes/no question for the user:
   > "When `<input>`, `<function>` does `<original>`. The mutant does `<mutant>` instead. Is `<original>` intended?"
3. **`write_test`** — The mutant breaks intended behavior that the test suite misses. Identify the smallest boundary or behavioral input that distinguishes original from mutant.

## 3. Write clean tests in the right test file

When writing a test for one or more `write_test` mutants in the same function:

- Put the test in the **most appropriate existing test file** (matching the module structure and conventions — pytest functions/fixtures or `unittest.TestCase`).
- Reuse existing fixtures (`conftest.py`, `setUp`, helpers).
- Exercise the mutated function directly with minimal inputs. Patch only its external dependencies, never the function under test.
- Assert on return values, state changes, intentional contract exceptions, or mocked side effects — not on printed text alone or source inspection.
- Group related boundary mutants of the same function into concise, readable tests (one strong boundary test often kills 2-5 mutants).

## 4. Verify every new test deterministically

Run the built-in verifier on each new test against the mutant it targets:

```bash
uv run mutation-agent verify <mutant_name> <path/to/test_file.py::test_name>
```

`verify` enforces all six gates:
1. Static lint (assertions, references the target, no self-patching, no source inspection, no crash-pinning, concise length)
2. Passes on original code (no skips or setup errors)
3. `mutmut` confirms the mutant is killed
4. The single test node independently fails on the mutant inside `mutants/`
5. Passes `flaky_runs` additional runs on the original code
6. The full configured test suite passes (no leaked state)

If `verify` fails, read the stage and pytest output, fix the test, and re-verify until it passes. Use `--json` if you want machine-readable output.

## 5. Final score & report

Once tests are added and verified:

```bash
uv run mutation-agent --no-llm
# or for branch scope:
uv run mutation-agent --no-llm --diff-base origin/main
```

Report to the user:
- Before/after mutation score and counts
- New tests added and which behaviors they protect
- Any `report_bug` questions needing a human decision
- Any remaining equivalent survivors left intentionally untested
