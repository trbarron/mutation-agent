"""Open pull requests and issues with git and the gh CLI.

Each PR is built in a temporary ``git worktree`` checked out at the remote base
branch, so your own checkout is never stashed, switched or committed to.
"""

from __future__ import annotations

import contextlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import verify
from .config import Config
from .generator import Outcome
from .edit import EditError, insert_test
from .triage import TriageResult


class GitHubError(RuntimeError):
    pass


def _run(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise GitHubError(f"{' '.join(args[:3])} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc


def ensure_label(cfg: Config, name: str, color: str, description: str) -> None:
    _run(["gh", "label", "create", name, "--color", color, "--description", description, "--force"], cfg.root, check=False)


@contextlib.contextmanager
def base_worktree(cfg: Config, base: str):
    """A throwaway checkout of ``origin/<base>``."""
    _run(["git", "fetch", "origin", base], cfg.root)
    path = Path(tempfile.mkdtemp(prefix="agentic-pr-"))
    shutil.rmtree(path)  # git worktree add wants to create it
    _run(["git", "worktree", "add", "--detach", str(path), f"origin/{base}"], cfg.root)
    try:
        yield path
    finally:
        _run(["git", "worktree", "remove", "--force", str(path)], cfg.root, check=False)
        shutil.rmtree(path, ignore_errors=True)


def _slug(text: str, limit: int = 40) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()[:limit]


def pr_body(outcomes: list[Outcome], triaged: dict[str, TriageResult]) -> str:
    parts = ["## Summary", ""]
    parts.append(
        f"Adds {len(outcomes)} test(s) written by the agentic mutation-testing loop. Each test passes on the "
        "current code and fails on a mutant that the existing suite let through."
    )
    for o in outcomes:
        t = triaged.get(o.mutant)
        m = t.mutant if t else None
        parts += ["", f"### `{o.node_id.split('::', 1)[-1]}`", ""]
        if m:
            parts.append(f"- **Mutant:** `{m.name}` at `{m.source_file}:{m.line}` in `{m.qualname}`")
        parts.append(f"- **What it checks:** {o.explanation or '(no explanation)'}")
        if t and t.distinguishing_input:
            parts.append(f"- **Input that separates code and mutant:** {t.distinguishing_input}")
        parts.append(f"- **Attempts:** {o.attempts}")
        parts.append("- **Checks passed:** " + "; ".join(o.checks))
        if m:
            parts += ["", "```diff", m.diff, "```"]
    parts += ["", "Review the test as you would any other. Close the PR if it pins down behavior you do not want to keep."]
    return "\n".join(parts) + "\n"


def open_test_prs(
    cfg: Config, outcomes: list[Outcome], triaged: dict[str, TriageResult], mode: str, run_id: str, base: str | None = None
) -> list[dict]:
    """One PR per accepted test (``mode='each'``) or one PR for all (``mode='batch'``)."""
    base = base or cfg.base_branch
    accepted = [o for o in outcomes if o.status == "accepted"]
    if not accepted:
        return []
    ensure_label(cfg, cfg.pr_label, "0e8a16", "Test written by the agentic mutation-testing loop")
    groups = [[o] for o in accepted] if mode == "each" else [accepted]
    results = []
    for group in groups:
        first = triaged.get(group[0].mutant)
        name = first.mutant.qualname if first and len(group) == 1 else "batch"
        branch = f"agentic-test/{_slug(name)}-{group[0].mutant.rsplit('_', 1)[-1] if len(group) == 1 else len(group)}-{run_id}"
        try:
            with base_worktree(cfg, base) as wt:
                test_path = wt / cfg.test_file
                nodes = []
                for o in group:
                    source, suffix = insert_test(test_path.read_text(), o.test_code, o.test_class or None)
                    test_path.write_text(source)
                    nodes.append(f"{cfg.test_file}::{suffix}")
                ok, out = verify.run_pytest(cfg, *nodes, root=wt)
                if not ok:
                    raise GitHubError(f"the test(s) fail on origin/{base}:\n{verify.trim(out, 1500)}")
                _run(["git", "add", cfg.test_file], wt)
                if len(group) == 1:
                    msg = f"test: kill mutant in {name}\n\nMutant {group[0].mutant}. {group[0].explanation}"
                else:
                    msg = f"test: add {len(group)} tests from mutation testing\n\n" + "\n".join(f"- {o.mutant}" for o in group)
                _run(["git", "commit", "-q", "-m", msg], wt)
                _run(["git", "push", "-q", "origin", f"HEAD:refs/heads/{branch}"], wt)
                title = f"test: kill mutant in {name}" if len(group) == 1 else f"test: {len(group)} tests from mutation testing"
                proc = _run(["gh", "pr", "create", "--base", base, "--head", branch, "--title", title[:72],
                             "--body", pr_body(group, triaged), "--label", cfg.pr_label], wt)
                url = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
                if not url:
                    raise GitHubError("gh returned no PR URL")
                results.append({"mutants": [o.mutant for o in group], "branch": branch, "url": url, "error": None})
                print(f"  PR: {url}")
        except (GitHubError, EditError) as e:
            results.append({"mutants": [o.mutant for o in group], "branch": branch, "url": None, "error": str(e)})
            print(f"  PR failed for {name}: {e}")
    return results


def file_issues(cfg: Config, reports: list[dict]) -> list[dict]:
    from .reporting import bug_report_markdown

    if not reports:
        return []
    ensure_label(cfg, cfg.issue_label, "d93f0b", "Possible bug found by mutation testing")
    out = []
    for report in reports:
        title, body = bug_report_markdown(report)
        proc = _run(["gh", "issue", "create", "--title", title[:120], "--body", body, "--label", cfg.issue_label],
                    cfg.root, check=False)
        url = proc.stdout.strip().splitlines()[-1] if proc.returncode == 0 and proc.stdout.strip() else None
        out.append({"mutant": report["triage"].mutant.name, "url": url, "error": None if url else proc.stderr.strip()})
        print(f"  Issue: {url or 'failed: ' + proc.stderr.strip()}")
    return out


def comment_on_pr(cfg: Config, pr: str, body: str) -> str | None:
    """Post a new comment without editing unrelated comments by the same user."""
    proc = _run(["gh", "pr", "comment", pr, "--body", body], cfg.root, check=False)
    if proc.returncode:
        raise GitHubError(f"Could not post on PR {pr}: {proc.stderr.strip()}")
    return proc.stdout.strip()
