# Verify a boundary test

Run from a clone of Mutation Agent. Work in a temporary copy to keep the example reusable.

```bash
repo=$(git rev-parse --show-toplevel)
demo=$(mktemp -d)
cp -R "$repo/examples/age_gate/." "$demo/"
cd "$demo"
git init -q
uv add --dev "$repo"
uv run pytest -q
uv run mutation-agent --no-llm
```

The tests cover ages 5 and 30. Both pass even when the condition changes from `age >= 18` to `age > 18` or `age >= 19`. Add the missing case and rerun.

```bash
cat >> tests/test_age.py <<'PY'


def test_eighteenth_birthday():
    assert allowed(18)
PY
uv run pytest -q
uv run mutation-agent --no-llm
uv run mutation-agent stats
```

Expect three passing tests and two killed mutants. To try Codex, use a fresh copy and run `uv run mutation-agent --limit 2` in place of the manual edit. The model may suggest different code. Verify the same boundary and review the test before committing.
