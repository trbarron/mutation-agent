"""Shared fixtures: a fake LLM and a tiny project that mutmut can really run on."""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

from mutation_agent.config import load_config
from mutation_agent.llm import ToolCall, ToolStep, UsageTracker


class FakeLLM:
    """Answers from scripts instead of a model.

    ``answers`` is consumed by structured() in order (or chosen by a callable);
    ``steps`` is a list of (tool_name, arguments) consumed by tool_step().
    """

    def __init__(self, answers=None, steps=None):
        self.answers = list(answers or [])
        self.steps = list(steps or [])
        self.structured_calls = []
        self.tool_calls = []
        self.usage = UsageTracker()

    def structured(self, *, model, system, user, name, schema):
        self.structured_calls.append(user)
        answer = self.answers.pop(0) if self.answers else None
        if callable(answer):
            answer = answer(user)
        if answer is None:
            raise AssertionError("FakeLLM ran out of structured answers")
        return answer

    def tool_step(self, *, model, messages, tools):
        self.tool_calls.append([dict(m) for m in messages])
        if not self.steps:
            raise AssertionError("FakeLLM ran out of tool steps")
        name, args = self.steps.pop(0)
        call_id = f"call_{len(self.tool_calls)}"
        message = {"role": "assistant", "content": None,
                   "tool_calls": [{"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}}]}
        return ToolStep(message, [ToolCall(call_id, name, args)])


@pytest.fixture
def fake_llm():
    return FakeLLM


TOY_SOURCE = '''\
def is_adult(age):
    """Whether someone of this age may sign."""
    if age >= 18:
        return True
    return False


def first_item(items):
    return items[0] if items else None


def greet(name):
    print(f"hello {name}")
    return name.upper()
'''

TOY_TESTS = '''\
from toy import is_adult, first_item, greet


class TestToy:
    def test_adult(self):
        assert is_adult(30)

    def test_child(self):
        assert not is_adult(5)

    def test_first_item(self):
        assert first_item([3, 4]) == 3

    def test_greet(self):
        assert greet("a") == "A"
'''

TOY_PYPROJECT = '''\
[tool.mutmut]
source_paths = ["toy.py"]
pytest_add_cli_args_test_selection = ["test_toy.py"]
do_not_mutate_patterns = ['^\\s*print\\(']

[tool.mutation_agent]
test_file = "test_toy.py"
base_branch = "main"
flaky_runs = 1
'''


@pytest.fixture
def toy_project(tmp_path: Path, monkeypatch) -> Path:
    """A git repo with one module, a weak test file and mutmut config."""
    (tmp_path / "toy.py").write_text(TOY_SOURCE)
    (tmp_path / "test_toy.py").write_text(TOY_TESTS)
    (tmp_path / "pyproject.toml").write_text(TOY_PYPROJECT)
    for args in (["init", "-q", "-b", "main"], ["add", "."],
                 ["-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "-m", "init"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def toy_config(toy_project):
    return load_config(toy_project)


def dedent(text: str) -> str:
    return textwrap.dedent(text).strip("\n") + "\n"
