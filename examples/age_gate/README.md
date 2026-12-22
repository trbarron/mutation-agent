# Example: a missing boundary test

`allowed(age)` returns `age >= 18`, but the tests only cover ages 5 and 30. They still pass if the condition becomes `age > 18` or `age >= 19`.

## 1. Find the gap

From a clone of Mutation Agent, work in a temporary copy:

```bash
repo=$(git rev-parse --show-toplevel)
demo=$(mktemp -d)
cp -R "$repo/examples/age_gate/." "$demo/"
cd "$demo"
git init -q
uv add --dev "$repo"
uv run mutation-agent --no-llm
```

Expect a score of 0%, with two survivors.

## 2. Close it

```bash
cat >> tests/test_age.py <<'PY'


def test_eighteenth_birthday():
    assert allowed(18)
PY
uv run mutation-agent verify age_gate.rules.x_allowed__mutmut_1 tests/test_age.py::test_eighteenth_birthday
uv run mutation-agent --no-llm
uv run mutation-agent stats
```

Expect `RESULT: ACCEPTED` for the new test, then a score of 100%, with both mutants killed by the one new test.

## 3. Let a model do it

Start again with a fresh copy, and replace the manual edit with:

```bash
uv run mutation-agent --limit 2
```

This uses Codex. For Antigravity, add `--provider agy`. The test may look different from yours. Check that it covers age 18 before you keep it.
