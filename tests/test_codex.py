"""Exercise provider selection and the CLI boundary without a real Codex session."""

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mutation_agent import cli, generator, triage
from mutation_agent.codex import CodexError, CodexLLM
from mutation_agent.config import load_config
from mutation_agent.mutation import parse_name
from mutation_agent.runlog import RunLog


@pytest.fixture
def codex_cli(monkeypatch):
    monkeypatch.delenv("AGENTIC_PROVIDER", raising=False)
    for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL"):
        monkeypatch.setenv(name, "must-not-pass")
    commands = []
    replies = []

    def run(cmd, **kw):
        commands.append(cmd)
        assert "must-not-pass" not in kw["env"].values()
        if cmd == ["codex", "login", "status"]:
            return subprocess.CompletedProcess(cmd, 0, "", "Logged in using ChatGPT")
        assert cmd[:2] == ["codex", "exec"]
        assert "--ignore-user-config" in cmd and "--ephemeral" in cmd
        assert cmd[cmd.index("--sandbox") + 1] == "read-only"
        assert cmd[-1] == "-" and kw["input"]
        assert Path(kw["cwd"]) != Path.cwd()
        schema = json.loads(Path(cmd[cmd.index("--output-schema") + 1]).read_text())
        assert schema["additionalProperties"] is False
        reply = replies.pop(0)
        if reply is None:
            return subprocess.CompletedProcess(cmd, 1, '{"type":"error","message":"usage limit"}', "")
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text(json.dumps(reply))
        event = {"type": "turn.completed", "usage": {"input_tokens": 42, "output_tokens": 7}}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(event), "")

    monkeypatch.setattr(subprocess, "run", run)
    return commands, replies


def test_default_no_fallback_and_offline(toy_config, codex_cli, monkeypatch):
    commands, replies = codex_cli
    monkeypatch.delenv("AGENTIC_TRIAGE_MODEL", raising=False)
    pipeline = MagicMock()
    monkeypatch.setattr(cli.pipeline, "run", pipeline)
    assert cli.main(["--dry-run"]) == 0
    cfg, _, client = pipeline.call_args.args
    assert isinstance(client, CodexLLM)
    assert cfg.provider == "codex" and cfg.triage_model == "default"
    replies.append(None)
    with pytest.raises(CodexError, match="usage limit"):
        client.structured(model="default", system="s", user="u", name="triage", schema=triage.SCHEMA)
    assert "--model" not in commands[-1]
    assert cli.main(["--no-llm"]) == 0
    assert pipeline.call_args.args[2] is None
    assert len(commands) == 2


def test_explicit_api_opt_in(toy_config, codex_cli, monkeypatch):
    commands, _ = codex_cli
    monkeypatch.delenv("AGENTIC_TRIAGE_MODEL", raising=False)
    monkeypatch.setattr(cli.pipeline, "run", MagicMock())
    sdk = MagicMock()
    monkeypatch.setattr("mutation_agent.llm.OpenAILLM", sdk)
    assert cli.main(["--provider", "openai", "--dry-run"]) == 0
    sdk.return_value.check_models.assert_called_once_with("gpt-5.4-mini")
    assert not commands


def test_config_precedence(toy_project, monkeypatch):
    monkeypatch.setenv("AGENTIC_PROVIDER", "openai")
    assert load_config().provider == "openai"
    assert load_config(provider="codex").provider == "codex"
    monkeypatch.setenv("AGENTIC_PROVIDER", "invalid")
    with pytest.raises(SystemExit, match="Unknown provider"):
        load_config()


def test_rejects_api_login(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, "Using an API key", ""))
    with pytest.raises(CodexError, match="ChatGPT"):
        CodexLLM()


def test_generation_action_and_usage(codex_cli):
    commands, replies = codex_cli
    args = {"test_code": "def test_example(): assert is_adult(18)", "test_class": "", "explanation": "boundary"}
    replies.append({"action": {"name": "try_test", "arguments": args}})
    client = CodexLLM()
    step = client.tool_step(model="example", messages=[{"content": "write a test"}], tools=generator.TOOLS)
    assert step.calls[0].name == "try_test" and step.calls[0].arguments == args
    assert commands[-1][-3:] == ["--model", "example", "-"]
    assert not Path(commands[-1][commands[-1].index("--output-schema") + 1]).exists()
    assert client.usage.to_dict()["codex/example"] == {"calls": 1, "input_tokens": 42, "output_tokens": 7}


def test_batch_maps_by_number_and_caches_per_provider(toy_config, codex_cli):
    _, replies = codex_cli
    cfg = toy_config
    log = RunLog(cfg.cache_dir)
    mutants = [parse_name(f"toy.x_is_adult__mutmut_{i}") for i in (2, 1)]
    for m in mutants:
        m.source_file = "toy.py"
    answer = dict.fromkeys(triage.SCHEMA["properties"], "")
    replies.append({"groups": [
        dict(answer, numbers=[1], better="original", verdict="write_test"),
        dict(answer, numbers=[2], better="mutant", verdict="report_bug"),
    ]})
    client = CodexLLM()
    results = triage.triage_all(cfg, client, mutants, log)
    assert [r.verdict for r in results] == ["report_bug", "write_test"]
    assert all(r.source == "cache" for r in triage.triage_all(cfg, client, mutants, log))
    cfg.provider = "openai"
    with pytest.raises(SystemExit, match="configured provider"):
        triage.triage_all(cfg, None, mutants, log)


@pytest.mark.parametrize("numbers", [[1], [1, 1], [1, 3]])
def test_incomplete_or_ambiguous_batch_is_never_cached(toy_config, codex_cli, numbers):
    _, replies = codex_cli
    mutants = [parse_name(f"toy.x_is_adult__mutmut_{i}") for i in (1, 2)]
    for mutant in mutants:
        mutant.source_file = "toy.py"
    answer = dict.fromkeys(triage.SCHEMA["properties"], "")
    replies.append({"groups": [dict(answer, numbers=numbers, better="same", verdict="ignore")]})
    with pytest.raises(SystemExit, match="Every triage call failed"):
        triage.triage_all(toy_config, CodexLLM(), mutants, RunLog(toy_config.cache_dir))
    assert not (toy_config.cache_dir / "triage_cache.json").exists()


def test_generation_rejects_unrecognized_action(codex_cli):
    _, replies = codex_cli
    replies.append({"action": {"name": "other", "arguments": {}}})
    with pytest.raises(CodexError, match="Invalid Codex action"):
        CodexLLM().tool_step(model="default", messages=[{"content": "write a test"}], tools=generator.TOOLS)


def test_codex_ignores_non_json_stdout_warnings(monkeypatch):
    def run(cmd, **kw):
        if cmd == ["codex", "login", "status"]:
            return subprocess.CompletedProcess(cmd, 0, "", "Logged in using ChatGPT")
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text(json.dumps({"verdict": "ignore"}))
        stdout = "WARNING: CLI update available\n" + json.dumps({"type": "turn.completed", "usage": {"input_tokens": 5, "output_tokens": 2}})
        return subprocess.CompletedProcess(cmd, 0, stdout, "")

    monkeypatch.setattr(subprocess, "run", run)
    client = CodexLLM()
    ans = client.structured(
        model="default",
        system="s",
        user="u",
        name="triage",
        schema={"type": "object", "properties": {"verdict": {"type": "string"}}, "required": ["verdict"], "additionalProperties": False},
    )
    assert ans == {"verdict": "ignore"}
    assert client.usage.to_dict()["codex/default"] == {"calls": 1, "input_tokens": 5, "output_tokens": 2}
