"""Run a candidate test against the original code and the mutant.

The test file is the only file this module writes. Every change is undone by
``FileGuard`` unless the caller accepts it, including on Ctrl-C.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from . import lint, mutation, source_context as sc
from .config import Config, subprocess_env
from .mutation import Mutant
from .edit import EditError, insert_test

_MAX_OUTPUT = 4000


def _mutant_pythonpath(cfg: Config, mutants_root: Path, existing: str | None) -> str:
    """Give copied source roots inside ``mutants/`` priority over editable installs."""
    entries = [str(mutants_root / "src"), str(mutants_root / "source")]
    for sp in cfg.source_paths:
        sp_clean = sp.rstrip("/")
        if not sp_clean.endswith(".py") and "/" in sp_clean:
            parent = sp_clean.rsplit("/", 1)[0]
            candidate = str(mutants_root / parent)
            if candidate not in entries:
                entries.append(candidate)
    entries.append(str(mutants_root))
    if existing:
        entries.append(existing)
    return os.pathsep.join(entries)


def run_pytest(cfg: Config, *targets: str, root: Path | None = None,
               mutant: str | None = None, require_pass: bool = False) -> tuple[bool, str]:
    """For a candidate, require a real test result, excluding skips and setup errors."""
    root = root or cfg.root
    env = subprocess_env()
    if mutant:
        root = cfg.root / "mutants"
        env["MUTANT_UNDER_TEST"] = mutant
        env["PYTHONPATH"] = _mutant_pythonpath(cfg, root, env.get("PYTHONPATH"))
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "pytest.xml"
        args = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short"]
        if mutant or require_pass:
            args.append(f"--junitxml={report}")
        try:
            proc = subprocess.run(
                [*args, *targets], cwd=root, capture_output=True, text=True,
                timeout=cfg.pytest_timeout, env=env,
            )
        except subprocess.TimeoutExpired:
            return False, f"pytest timed out after {cfg.pytest_timeout}s"
        output = proc.stdout + proc.stderr
        if not (mutant or require_pass):
            return proc.returncode == 0, output
        if not report.exists():
            return False, output
        cases = ET.parse(report).findall(".//testcase")
        if not cases or any(c.find("error") is not None or c.find("skipped") is not None for c in cases):
            return False, output
        if mutant:
            return proc.returncode == 1 and any(c.find("failure") is not None for c in cases), output
        return proc.returncode == 0, output


def trim(output: str, limit: int = _MAX_OUTPUT) -> str:
    """Keep the end of pytest output, where the failure summary is."""
    return output if len(output) <= limit else "...\n" + output[-limit:]


class FileGuard:
    """Snapshot the test file and put it back on exit unless ``accept()`` was called."""

    def __init__(self, path: Path):
        self.path = path
        self.snapshot = path.read_bytes()
        self.original = self.snapshot.decode("utf-8")
        self.accepted = False

    def write(self, text: str) -> None:
        self.path.write_text(text)

    def accept(self) -> None:
        self.accepted = True

    def restore(self) -> None:
        self.path.write_bytes(self.snapshot)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_type is not None or not self.accepted:
            self.restore()
        return False


@dataclass
class Verdict:
    accepted: bool
    stage: str  # lint, insert, original, mutant, flaky, suite, accepted
    message: str
    node_id: str = ""
    checks: list[str] = field(default_factory=list)

    def feedback(self) -> str:
        """What the LLM sees after a try."""
        done = "".join(f"\n  PASSED: {c}" for c in self.checks)
        return f"RESULT: {'ACCEPTED' if self.accepted else 'REJECTED at ' + self.stage}{done}\n{self.message}"


def _run_execution_gates(
    cfg: Config,
    mutant: Mutant,
    node_id: str,
    *,
    flaky_runs: int,
    run_suite: bool,
    log_path: Path | None = None,
) -> Verdict:
    """Gates 3-6 shared by ``check_candidate`` and standalone ``mutation-agent verify``."""
    checks: list[str] = []
    try:
        ok, out = run_pytest(cfg, node_id, require_pass=True)
        if not ok:
            return Verdict(False, "original", "The test FAILS on the original code. It must pass there.\n" + trim(out), node_id)
        checks.append("passes on the original code")

        status = mutation.recheck(cfg, mutant.name, log_path=log_path)
        if status not in mutation.KILLED_STATUSES:
            return Verdict(
                False, "mutant",
                f"The test also PASSES on the mutant (mutmut status: {status}). Pick an input where the original "
                "and the mutant give different results, and assert the original's result.",
                node_id, checks,
            )
        failed, out = run_pytest(cfg, node_id, mutant=mutant.name)
        if not failed:
            return Verdict(False, "mutant", "The candidate alone did not fail on the mutant.\n" + trim(out),
                           node_id, checks)
        checks.append("the new test alone fails on the mutant")

        for i in range(flaky_runs):
            ok, out = run_pytest(cfg, node_id, require_pass=True)
            if not ok:
                return Verdict(False, "flaky", f"The test failed on run {i + 2} of the original code: it is flaky.\n" + trim(out), node_id, checks)
        if flaky_runs > 0:
            checks.append(f"passes {flaky_runs} more runs on the original (not flaky)")

        if run_suite:
            targets = cfg.suite_targets()
            ok, out = run_pytest(cfg, *targets)
            if not ok:
                return Verdict(False, "suite", "The test suite fails with this test added. It may leak state into other tests.\n" + trim(out), node_id, checks)
            checks.append("the test suite passes")
    except mutation.MutmutError as e:
        return Verdict(False, "mutant", f"mutmut could not run the mutant: {e}", node_id, checks)

    return Verdict(True, "accepted", "The test kills the mutant and passes every check.", node_id, checks)


def check_candidate(
    cfg: Config, mutant: Mutant, class_name: str | None, test_code: str, guard: FileGuard, log_path: Path | None = None
) -> Verdict:
    """Apply every gate to one candidate test. On success the test stays in the file.

    Gates, cheapest first:
      1. static lint (lint.py)
      2. inserts cleanly into the test file
      3. passes on the original code
      4. fails on the mutant (mutmut reports it killed)
      5. passes ``cfg.flaky_runs`` more times on the original
      6. the test suite still passes
    """
    problems = lint.lint_test(
        test_code,
        mutant.function,
        mutant.class_name,
        cfg.max_test_lines,
        module=mutant.module,
        allow_crash_errors=set(cfg.allow_crash_errors),
    )
    if problems:
        return Verdict(False, "lint", "Fix these problems:\n- " + "\n- ".join(problems))

    try:
        new_source, suffix = insert_test(guard.original, test_code, class_name or None)
    except EditError as e:
        return Verdict(False, "insert", str(e))
    node_id = f"{cfg.test_file}::{suffix}"
    guard.write(new_source)
    verdict = _run_execution_gates(
        cfg, mutant, node_id, flaky_runs=cfg.flaky_runs, run_suite=True, log_path=log_path
    )
    if not verdict.accepted:
        guard.restore()
    return verdict


def verify_existing(
    cfg: Config,
    mutant: Mutant,
    node_id: str,
    *,
    flaky_runs: int | None = None,
    run_lint: bool = True,
    run_suite: bool = True,
    log_path: Path | None = None,
) -> Verdict:
    """Run the deterministic gates on an already-written test in any test file."""
    if run_lint:
        try:
            test_code, _, _ = sc.extract_test_node(cfg.root, node_id)
        except (ValueError, FileNotFoundError, LookupError) as e:
            return Verdict(False, "lint", str(e), node_id)
        problems = lint.lint_test(
            test_code,
            mutant.function,
            mutant.class_name,
            cfg.max_test_lines,
            module=mutant.module,
            allow_crash_errors=set(cfg.allow_crash_errors),
        )
        if problems:
            return Verdict(False, "lint", "Fix these problems:\n- " + "\n- ".join(problems), node_id)

    runs = cfg.flaky_runs if flaky_runs is None else flaky_runs
    return _run_execution_gates(cfg, mutant, node_id, flaky_runs=runs, run_suite=run_suite, log_path=log_path)
