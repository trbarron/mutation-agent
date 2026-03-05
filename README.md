# mutation-agent

Automated mutation testing with LLM-powered test generation. A closed-loop pipeline that generates mutants, triages them with an LLM, generates tests to kill the survivors, and self-corrects failures.

Inspired by Meta's [ACH: Mutation-Guided LLM-based Test Generation](https://engineering.fb.com/2025/02/05/security/revolutionizing-software-testing-llm-powered-bug-catchers-meta-ach/).

## Quick Start

```bash
pip install -e .
export OPENAI_API_KEY=sk-...

# Run against your project
cd /path/to/your/project
python -m mutation_agent --source-file my_module.py --test-file test_my_module.py
```

## How It Works

```
┌──────────────┐    ┌───────────┐    ┌──────────────┐    ┌──────────┐    ┌──────────┐
│   Mutate     │───>│  Triage   │───>│   Generate   │───>│  Verify  │───>│  Commit  │
│  (mutmut /   │    │  (LLM)    │    │   Test (LLM) │    │  (pytest │    │  (PR)    │
│  mutahunter) │    │           │    │              │    │  + swap) │    │          │
└──────────────┘    └───────────┘    └──────┬───────┘    └────┬─────┘    └──────────┘
                                           │                  │
                                           └──── Fix (LLM) <──┘
                                             (up to 5 attempts)
```

1. **Mutation Generation**: Runs mutmut (rule-based) or mutahunter (LLM-powered) to generate code mutations
2. **LLM Triage**: Filters survived mutants -- skips cosmetic changes (print statements, logging), keeps mutations that affect correctness
3. **Pre-Filter**: Bulk-checks all mutants against existing tests, skipping already-killed ones
4. **Test Generation**: LLM generates targeted tests with full source context
5. **Self-Correction**: Automatically fixes failed tests using error tracebacks (up to 5 iterations)
6. **Verification**: Confirms tests pass with original code and fail with mutant code

## CLI Options

```bash
python -m mutation_agent [OPTIONS]

Required:
  --source-file FILE        Source file to mutate (e.g., my_module.py)
  --test-file FILE          Test file (e.g., test_my_module.py)

Options:
  --auto                    Auto mode: skip human approval, create PR at end
  --dry-run                 Don't modify files or create PR
  --limit N                 Process only first N mutants
  --skip-mutation           Use existing mutation results
  --skip-triage             Use existing triage results
  --mutation-engine ENGINE  mutmut (default) or mutahunter
  --base-branch BRANCH      Base branch for PR (default: main)
  --project-dir DIR         Project directory (default: cwd)
```

## Examples

```bash
# Interactive mode -- approve each test before applying
python -m mutation_agent --source-file app.py --test-file test_app.py

# Fully automated -- generates tests, verifies, creates PR
python -m mutation_agent --source-file app.py --test-file test_app.py --auto

# Quick test with 5 mutants
python -m mutation_agent --source-file app.py --test-file test_app.py --limit 5 --auto

# Skip mutation step (re-use cached results)
python -m mutation_agent --source-file app.py --test-file test_app.py --skip-mutation

# Use LLM-powered mutations (slower but finds semantic bugs)
python -m mutation_agent --source-file app.py --test-file test_app.py --mutation-engine mutahunter
```

## LLM Models

| Component | Model | Purpose |
|-----------|-------|---------|
| Triage | gpt-4o-mini | Yes/no classification of mutant importance |
| Test generation | gpt-5-mini | Writing correct test code with mocks |
| Test fixer | gpt-4o-mini | Fixing failing tests from error tracebacks |
| Mutahunter | gpt-5-mini | Generating semantic mutations (optional) |

## Environment

- `OPENAI_API_KEY` -- required for LLM calls
- Python 3.10+ for mutmut engine
- Python 3.11 required for mutahunter engine

## References

- [Meta's ACH: Mutation-Guided LLM-based Test Generation](https://engineering.fb.com/2025/02/05/security/revolutionizing-software-testing-llm-powered-bug-catchers-meta-ach/)
- [mutmut](https://github.com/boxed/mutmut)
- [mutahunter](https://github.com/codeintegrity-ai/mutahunter)
