"""Runs real mutmut on a tiny project, with a scripted fake LLM."""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from mutation_agent import generator, mutation, pipeline, triage, verify
from mutation_agent import source_context as sc
from mutation_agent.runlog import RunLog

GOOD_TEST = "def test_exactly_18(self):\n    assert is_adult(18)\n"
WEAK_TEST = "def test_forty(self):\n    assert is_adult(40)\n"
BROKEN_TEST = "def test_wrong(self):\n    assert not is_adult(18)\n"


@pytest.fixture
def mutated(toy_config):
    mutation.run(toy_config)
    return toy_config


def _boundary_mutant(cfg):
    """The ``>= 18`` -> ``> 18`` mutant of is_adult."""
    for name, status in mutation.results(cfg).items():
        if status != "survived" or "is_adult" not in name:
            continue
        m = sc.enrich(cfg, mutation.parse_name(name, status), with_tests=False)
        if "age > 18" in m.diff:
            return m
    raise AssertionError("expected the >= -> > mutant to survive")


def _answer(verdict, **kw):
    base = {"verdict": verdict, "ignore_kind": "n/a", "reason": "r", "distinguishing_input": "",
            "original_behavior": "", "mutant_behavior": "", "test_plan": "", "question": ""}
    base.update(kw)
    return base


def test_mutmut_results_and_enrich(mutated):
    m = _boundary_mutant(mutated)
    assert m.source_file == "toy.py"
    assert m.line == 3  # the real line of `if age >= 18:`
    assert m.qualname == "is_adult"
    stats = mutation.cicd_stats(mutated)
    assert stats["total"] > 0 and stats["survived"] > 0


def test_print_statements_are_not_mutated(mutated):
    for name in mutation.results(mutated):
        if "greet" in name:
            changed = [line for line in mutation.show(mutated, name).splitlines()
                       if line[:1] in "+-" and line[:3] not in {"+++", "---"}]
            assert not any("print" in line for line in changed)


def test_check_candidate_gates(mutated):
    cfg = mutated
    m = _boundary_mutant(cfg)
    source_before = (cfg.root / "toy.py").read_text()

    with verify.FileGuard(cfg.test_path) as guard:
        v = verify.check_candidate(cfg, m, "TestToy", BROKEN_TEST, guard)
        assert (v.accepted, v.stage) == (False, "original")
        v = verify.check_candidate(cfg, m, "TestToy", WEAK_TEST, guard)
        assert (v.accepted, v.stage) == (False, "mutant")
        v = verify.check_candidate(cfg, m, "TestToy", "def test_x(self):\n    pass\n", guard)
        assert (v.accepted, v.stage) == (False, "lint")
        v = verify.check_candidate(cfg, m, "TestToy", GOOD_TEST, guard)
        assert v.accepted, v.message
        assert v.node_id == "test_toy.py::TestToy::test_exactly_18"
        guard.accept()

    assert "test_exactly_18" in cfg.test_path.read_text()
    assert (cfg.root / "toy.py").read_text() == source_before  # the source is never written


def test_guard_restores_on_interrupt(mutated):
    cfg = mutated
    before = cfg.test_path.read_text()
    with pytest.raises(KeyboardInterrupt):
        with verify.FileGuard(cfg.test_path) as guard:
            guard.write(before + "\n# half-written\n")
            raise KeyboardInterrupt
    assert cfg.test_path.read_text() == before


def test_generator_iterates_on_feedback(mutated, fake_llm, tmp_path):
    cfg = mutated
    m = _boundary_mutant(cfg)
    t = triage.TriageResult(m, "write_test", "llm", distinguishing_input="age 18")
    llm = fake_llm(steps=[
        ("try_test", {"test_class": "TestToy", "test_code": WEAK_TEST, "explanation": "40"}),
        ("try_test", {"test_class": "TestToy", "test_code": GOOD_TEST, "explanation": "18 is an adult"}),
    ])
    outcome = generator.generate(cfg, llm, t, RunLog(tmp_path / "logs"))
    assert outcome.status == "accepted" and outcome.attempts == 2
    # The second request carries the first attempt's real result.
    second = llm.tool_calls[1]
    assert second[-1]["role"] == "tool" and "PASSES on the mutant" in second[-1]["content"]


def test_generator_rejected_by_reviewer_leaves_file_alone(mutated, fake_llm, tmp_path):
    cfg = mutated
    m = _boundary_mutant(cfg)
    before = cfg.test_path.read_text()
    llm = fake_llm(steps=[("try_test", {"test_class": "TestToy", "test_code": GOOD_TEST, "explanation": ""})])
    outcome = generator.generate(cfg, llm, triage.TriageResult(m, "write_test", "llm"), RunLog(tmp_path / "l"),
                                 approve=lambda *a: False)
    assert outcome.status == "rejected"
    assert cfg.test_path.read_text() == before


def test_generator_can_report_a_bug(mutated, fake_llm, tmp_path):
    m = _boundary_mutant(mutated)
    llm = fake_llm(steps=[("report_bug", {"question": "Is 18 meant to be an adult?", "evidence": "e"})])
    outcome = generator.generate(mutated, llm, triage.TriageResult(m, "write_test", "llm"), RunLog(tmp_path / "l"))
    assert outcome.status == "report_bug" and outcome.question.startswith("Is 18")


def test_pipeline_end_to_end(toy_config, fake_llm):
    cfg = toy_config

    def answer_for(prompt):
        if "age > 18" in prompt:
            return _answer("write_test", distinguishing_input="age 18", test_plan="TestToy, is_adult(18)")
        if "first_item" in prompt:
            return _answer("report_bug", question="When items is empty, ...?")
        return _answer("ignore", ignore_kind="equivalent")

    llm = fake_llm(steps=[("try_test", {"test_class": "TestToy", "test_code": GOOD_TEST, "explanation": "18"})])
    llm.answers = [answer_for] * 200
    result = pipeline.run(cfg, pipeline.Options(), llm)
    c = result["counts"]
    assert c["generate_accepted"] == 1
    assert c["write_test"] >= 1
    assert c["report_bug_triage"] >= 1
    run_dir = cfg.cache_dir / "runs" / result["run_id"]
    assert "When items is empty" in (run_dir / "bug_reports.md").read_text()
    assert "test_exactly_18" in cfg.test_path.read_text()
    history = [json.loads(line) for line in (cfg.cache_dir / "history.jsonl").read_text().splitlines()]
    assert history[-1]["score_after"] > history[-1]["score_before"]

    # A second run reuses cached triage answers: no new LLM calls for unchanged mutants.
    calls_before = len(llm.structured_calls)
    pipeline.run(cfg, pipeline.Options(dry_run=True), llm)
    assert len(llm.structured_calls) == calls_before


def test_diff_mode_only_mutates_changed_functions(toy_config, toy_project, fake_llm):
    cfg = toy_config
    path = toy_project / "toy.py"
    path.write_text(path.read_text().replace("if items else None", "if len(items) > 0 else None"))
    seen = []

    def answer(prompt):
        seen.append(prompt)
        return _answer("ignore", ignore_kind="equivalent")

    llm = fake_llm()
    llm.answers = [answer] * 50
    pipeline.run(cfg, pipeline.Options(diff_base="main", dry_run=True), llm)
    assert seen and all("in first_item" in p for p in seen)


def test_open_test_prs_uses_a_throwaway_worktree(toy_config, toy_project, tmp_path_factory, monkeypatch):
    """PRs are built from origin/<base> in a temporary worktree; this checkout is untouched."""
    from mutation_agent import github

    cfg = toy_config
    remote = tmp_path_factory.mktemp("remote") / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    subprocess.run(["git", "remote", "add", "origin", str(remote)], cwd=toy_project, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=toy_project, check=True)

    bin_dir = tmp_path_factory.mktemp("bin")
    calls = bin_dir / "calls.txt"
    gh = bin_dir / "gh"
    gh.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\n'
                  'if [ "$1 $2" = "pr create" ]; then echo https://github.com/o/r/pull/7; fi\n')
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    # Commits inside the worktree need an identity.
    for key, value in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(key, value)

    local_before = cfg.test_path.read_text()
    branch_before = subprocess.run(["git", "branch", "--show-current"], cwd=toy_project,
                                   capture_output=True, text=True).stdout.strip()
    mutant = mutation.parse_name("toy.x_is_adult__mutmut_3", "survived")
    mutant.source_file, mutant.line, mutant.diff = "toy.py", 3, "-    if age >= 18:\n+    if age > 18:"
    outcome = generator.Outcome("accepted", mutant.name, 1, "TestToy", GOOD_TEST, "18 is an adult",
                                "test_toy.py::TestToy::test_exactly_18", ["passes"])
    results = github.open_test_prs(cfg, [outcome], {mutant.name: triage.TriageResult(mutant, "write_test", "llm")},
                                   "each", "RUN1")

    assert results[0]["error"] is None, results
    assert results[0]["url"] == "https://github.com/o/r/pull/7"
    branch = results[0]["branch"]
    pushed = subprocess.run(["git", "show", f"{branch}:test_toy.py"], cwd=remote, capture_output=True, text=True)
    assert "def test_exactly_18" in pushed.stdout
    assert "pr create --base main" in calls.read_text()
    # This checkout: same branch, same test file, no leftover worktree.
    assert cfg.test_path.read_text() == local_before
    assert subprocess.run(["git", "branch", "--show-current"], cwd=toy_project,
                          capture_output=True, text=True).stdout.strip() == branch_before
    worktrees = subprocess.run(["git", "worktree", "list"], cwd=toy_project, capture_output=True, text=True).stdout
    assert len(worktrees.strip().splitlines()) == 1


def test_interrupt_at_approval_rolls_back(mutated, fake_llm, tmp_path):
    cfg = mutated
    m = _boundary_mutant(cfg)
    before = cfg.test_path.read_bytes()
    llm = fake_llm(steps=[("try_test", {"test_class": "TestToy", "test_code": GOOD_TEST})])

    def interrupt(*args):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        generator.generate(cfg, llm, triage.TriageResult(m, "write_test", "llm"),
                           RunLog(tmp_path / "logs"), approve=interrupt)
    assert cfg.test_path.read_bytes() == before


def test_candidate_must_fail_independently(mutated):
    cfg = mutated
    m = _boundary_mutant(cfg)
    # A separate test now kills this mutant. The weak test still passes on it.
    cfg.test_path.write_text(cfg.test_path.read_text() + "\ndef test_boundary():\n    assert is_adult(18)\n")
    with verify.FileGuard(cfg.test_path) as guard:
        verdict = verify.check_candidate(cfg, m, "TestToy", WEAK_TEST, guard)
        assert not verdict.accepted and "alone" in verdict.message


def test_no_llm_ignores_cached_verdicts(mutated, fake_llm):
    cfg = mutated
    llm = fake_llm(answers=[_answer("report_bug", question="Unexpected?")] * 50)
    pipeline.run(cfg, pipeline.Options(dry_run=True, skip_mutation=True), llm)
    result = pipeline.run(cfg, pipeline.Options(use_llm=False, skip_mutation=True), None)
    assert result["counts"]["untriaged"] > 0
    assert result["counts"]["report_bug_triage"] == 0
    assert "Unexpected?" not in (cfg.cache_dir / "runs" / result["run_id"] / "comment.md").read_text()


def test_failed_publication_keeps_accepted_tests(toy_config, fake_llm, monkeypatch):
    from mutation_agent import github

    cfg = toy_config
    def answer(prompt):
        return _answer("write_test" if "age > 18" in prompt else "ignore")

    llm = fake_llm(answers=[answer] * 50, steps=[("try_test", {"test_class": "TestToy", "test_code": GOOD_TEST})])
    monkeypatch.setattr(github, "open_test_prs", lambda *a: [{"error": "push failed", "url": None}])
    with pytest.raises(github.GitHubError):
        pipeline.run(cfg, pipeline.Options(pr="each", final_score=False), llm)
    assert "test_exactly_18" in cfg.test_path.read_text()
    history = json.loads((cfg.cache_dir / "history.jsonl").read_text())
    assert history["score_after"] is None


def test_changed_function_without_mutations(toy_config):
    path = toy_config.root / "toy.py"
    path.write_text(path.read_text() + "\ndef identity(item):\n    return item\n")
    result = pipeline.run(toy_config, pipeline.Options(diff_base="main", use_llm=False), None)
    report = toy_config.cache_dir / "runs" / result["run_id"] / "comment.md"
    assert "No mutants matched" in report.read_text()


def test_verify_subcommand_checks_existing_test_in_any_file(mutated, capsys):
    from mutation_agent import cli

    cfg = mutated
    m = _boundary_mutant(cfg)
    # Write a weak test in a second file — verify should reject at 'mutant'.
    other = cfg.root / "test_extra.py"
    other.write_text("from toy import is_adult\n\ndef test_weak():\n    assert is_adult(40)\n")
    rc = cli.main(["verify", m.name, "test_extra.py::test_weak", "--json"])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert not out["accepted"] and out["stage"] == "mutant"

    # Replace with a real boundary test and add test_extra.py to mutmut selection.
    other.write_text("from toy import is_adult\n\ndef test_boundary_18():\n    assert is_adult(18)\n")
    pyproject = cfg.root / "pyproject.toml"
    pyproject.write_text(pyproject.read_text().replace('["test_toy.py"]', '["test_toy.py", "test_extra.py"]'))
    rc = cli.main(["verify", m.name, "test_extra.py::test_boundary_18", "--json", "--flaky-runs", "1"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["accepted"] and out["stage"] == "accepted"


def test_install_skill_subcommand(tmp_path):
    from mutation_agent import cli

    dest = tmp_path / "custom-skill"
    assert cli.main(["install-skill", "--dest", str(dest)]) == 0
    skill = (dest / "SKILL.md").read_text()
    assert "name: mutation-hardening" in skill
    assert "mutation-agent verify" in skill


def test_check_candidate_restores_file_after_failed_attempt(mutated):
    cfg = mutated
    m = _boundary_mutant(cfg)
    before = cfg.test_path.read_text()
    with verify.FileGuard(cfg.test_path) as guard:
        v = verify.check_candidate(cfg, m, "TestToy", BROKEN_TEST, guard)
        assert not v.accepted and v.stage == "original"
        # File must be restored immediately, not left dirty while awaiting the next attempt.
        assert cfg.test_path.read_text() == before


def test_suite_gate_checks_all_configured_test_files(mutated):
    cfg = mutated
    m = _boundary_mutant(cfg)
    # Add a second test file that checks global state is not mutated.
    other = cfg.root / "test_state.py"
    other.write_text("import os\n\ndef test_no_leak():\n    assert os.environ.get('LEAKED_BY_TEST') is None\n")
    cfg.test_paths = ["test_toy.py", "test_state.py"]
    leaky_test = (
        "def test_leaks_env(self):\n"
        "    import os\n"
        "    os.environ['LEAKED_BY_TEST'] = '1'\n"
        "    assert is_adult(18)\n"
    )
    with verify.FileGuard(cfg.test_path) as guard:
        v = verify.check_candidate(cfg, m, "TestToy", leaky_test, guard)
        assert not v.accepted and v.stage == "suite"


def test_no_llm_runs_without_test_file_configured(toy_project):
    from mutation_agent import cli

    pyproject = toy_project / "pyproject.toml"
    pyproject.write_text(
        "[tool.mutmut]\n"
        'source_paths = ["toy.py"]\n'
        'pytest_add_cli_args_test_selection = ["test_toy.py"]\n'
        'on_dependency_change = "rerun"\n'
    )
    assert cli.main(["--no-llm"]) == 0
