"""Exercise the Antigravity CLI (agy) provider without a real agy session."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mutation_agent import cli, generator, triage
from mutation_agent.agy import AgyError, AgyLLM
from mutation_agent.config import load_config
from mutation_agent.mutation import parse_name
from mutation_agent.runlog import RunLog


@pytest.fixture
def agy_cli(monkeypatch):
    monkeypatch.delenv("AGENTIC_PROVIDER", raising=False)
    monkeypatch.delenv("AGENTIC_AGY_EFFORT", raising=False)
    for name in (
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
    ):
        monkeypatch.setenv(name, "must-not-pass")
    commands = []
    replies = []

    def run(cmd, **kw):
        commands.append(cmd)
        assert "must-not-pass" not in kw["env"].values()
        if cmd == ["agy", "usage"]:
            return subprocess.CompletedProcess(cmd, 0, "Quota:\nGemini Models 60%\n", "")
        assert cmd[0] == "agy"
        assert "--output-format" in cmd and cmd[cmd.index("--output-format") + 1] == "json"
        assert "--sandbox" in cmd and "--disable-slash-commands" in cmd
        assert any(arg.startswith("--print=") for arg in cmd)
        assert Path(kw["cwd"]) != Path.cwd()
        schema = json.loads(Path(cmd[cmd.index("--json-schema") + 1]).read_text())
        assert schema["additionalProperties"] is False
        reply = replies.pop(0)
        if reply is None:
            envelope = {"status": "ERROR", "error": "quota exhausted", "usage": {}}
            return subprocess.CompletedProcess(cmd, 1, json.dumps(envelope), "")
        envelope = {
            "conversation_id": "conv-1",
            "status": "SUCCESS",
            "response": "",
            "structured_output": reply,
            "usage": {"input_tokens": 120, "output_tokens": 15},
        }
        return subprocess.CompletedProcess(cmd, 0, json.dumps(envelope), "")

    monkeypatch.setattr(subprocess, "run", run)
    return commands, replies


def test_agy_provider_selection_and_effort(toy_config, agy_cli, monkeypatch):
    commands, replies = agy_cli
    monkeypatch.delenv("AGENTIC_TRIAGE_MODEL", raising=False)
    pipeline = MagicMock()
    monkeypatch.setattr(cli.pipeline, "run", pipeline)
    assert cli.main(["--provider", "agy", "--effort", "low", "--dry-run"]) == 0
    cfg, _, client = pipeline.call_args.args
    assert isinstance(client, AgyLLM)
    assert cfg.provider == "agy" and cfg.agy_effort == "low"
    assert client.effort == "low"
    replies.append(None)
    with pytest.raises(AgyError, match="quota exhausted"):
        client.structured(model="default", system="s", user="u", name="triage", schema=triage.SCHEMA)
    assert "--effort" in commands[-1] and commands[-1][commands[-1].index("--effort") + 1] == "low"
    assert "--model" not in commands[-1]


def test_agy_config_precedence(toy_project, monkeypatch):
    monkeypatch.setenv("AGENTIC_PROVIDER", "agy")
    monkeypatch.setenv("AGENTIC_AGY_EFFORT", "medium")
    cfg = load_config()
    assert cfg.provider == "agy"
    assert cfg.agy_effort == "medium"


def test_agy_rejects_unauthenticated(monkeypatch):
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 1, "", "Not logged in. Please run `agy login`.")
    )
    with pytest.raises(AgyError, match="agy login"):
        AgyLLM()


def test_agy_generation_action_and_usage(agy_cli):
    commands, replies = agy_cli
    args = {"test_code": "def test_example(): assert is_adult(18)", "test_class": "", "explanation": "boundary"}
    replies.append({"action": {"name": "try_test", "arguments": args}})
    client = AgyLLM()
    step = client.tool_step(model="gemini-4-neon-medium", messages=[{"content": "write a test"}], tools=generator.TOOLS)
    assert step.calls[0].name == "try_test" and step.calls[0].arguments == args
    assert "--model" in commands[-1] and commands[-1][commands[-1].index("--model") + 1] == "gemini-4-neon-medium"
    assert not Path(commands[-1][commands[-1].index("--json-schema") + 1]).exists()
    assert client.usage.to_dict()["agy/gemini-4-neon-medium"] == {"calls": 1, "input_tokens": 120, "output_tokens": 15}


def test_agy_tolerates_leading_warning_before_json(monkeypatch):
    def run(cmd, **kw):
        if cmd == ["agy", "usage"]:
            return subprocess.CompletedProcess(cmd, 0, "Quota:\nOK\n", "")
        payload = json.dumps({
            "status": "SUCCESS",
            "structured_output": {"verdict": "ignore"},
            "usage": {"input_tokens": 5, "output_tokens": 2},
        })
        return subprocess.CompletedProcess(cmd, 0, f"warning: something\n{payload}\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    client = AgyLLM()
    ans = client.structured(
        model="default",
        system="s",
        user="u",
        name="triage",
        schema={"type": "object", "properties": {"verdict": {"type": "string"}}, "required": ["verdict"], "additionalProperties": False},
    )
    assert ans == {"verdict": "ignore"}


def test_agy_batch_triage_and_error_stops_run(toy_config, agy_cli):
    _, replies = agy_cli
    cfg = toy_config
    cfg.provider = "agy"
    log = RunLog(cfg.cache_dir)
    mutants = [parse_name(f"toy.x_is_adult__mutmut_{i}") for i in (2, 1)]
    for m in mutants:
        m.source_file = "toy.py"
    answer = dict.fromkeys(triage.SCHEMA["properties"], "")
    replies.append({"groups": [
        dict(answer, numbers=[1], better="original", verdict="write_test"),
        dict(answer, numbers=[2], better="mutant", verdict="report_bug"),
    ]})
    client = AgyLLM()
    results = triage.triage_all(cfg, client, mutants, log)
    assert [r.verdict for r in results] == ["report_bug", "write_test"]


def test_agy_rejects_unrecognized_action(agy_cli):
    _, replies = agy_cli
    replies.append({"action": {"name": "other", "arguments": {}}})
    with pytest.raises(AgyError, match="Invalid agy action"):
        AgyLLM().tool_step(model="default", messages=[{"content": "write a test"}], tools=generator.TOOLS)
