"""Reports for people: bug questions, the run summary, and score history."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime

from .config import Config
from .generator import Outcome
from .mutation import mutation_score
from .triage import TriageResult


def bug_reports(triaged: list[TriageResult], outcomes: list[Outcome]) -> list[dict]:
    """Every mutant that looks like the better behavior, from triage or from the generator."""
    by_name = {t.mutant.name: t for t in triaged}
    reports = []
    for t in triaged:
        if t.verdict == "report_bug":
            reports.append({"triage": t, "question": t.question, "evidence": t.reason, "found_by": "triage"})
    for o in outcomes:
        if o.status == "report_bug" and o.mutant in by_name:
            reports.append({"triage": by_name[o.mutant], "question": o.question, "evidence": o.evidence,
                            "found_by": "test generation"})
    return reports


def bug_report_markdown(report: dict) -> tuple[str, str]:
    """``(title, body)`` for one report, phrased as a question to answer."""
    t: TriageResult = report["triage"]
    m = t.mutant
    title = f"Is this intended? {m.qualname} ({m.source_file}:{m.line})"
    body = f"""**{report['question'] or 'Is the original behavior intended?'}**

Mutation testing found a small change to `{m.qualname}` that behaves as well as or better than \
the current code, so no test was written to rule it out. If the current behavior is a bug, fix \
the code; if it is intended, close this and add a test that documents it.

- **Where:** `{m.source_file}:{m.line}`, `{m.qualname}`
- **Mutant:** `{m.name}` ({m.status})
- **Input that separates them:** {t.distinguishing_input or '(not given)'}
- **Current code:** {t.original_behavior or '(not given)'}
- **Mutant:** {t.mutant_behavior or '(not given)'}
- **Found by:** {report['found_by']}

```diff
{m.diff}
```

{('**Evidence:** ' + report['evidence']) if report['evidence'] else ''}
"""
    return title, body.strip() + "\n"


def bug_reports_file(reports: list[dict]) -> str:
    if not reports:
        return "# Possible bugs\n\nNone found in this run.\n"
    parts = ["# Possible bugs\n", "Each item is a question: is the current behavior intended?\n"]
    for r in reports:
        title, body = bug_report_markdown(r)
        parts.append(f"## {title}\n\n{body}")
    return "\n".join(parts)


def accepted_tests_file(outcomes: list[Outcome]) -> str:
    parts = ["# Tests accepted in this run. Each one is already in the test file.\n"]
    for o in outcomes:
        if o.status == "accepted":
            parts.append(f"# {o.mutant} -> {o.node_id}\n# {o.explanation}\n{o.test_code}\n")
    return "\n".join(parts)


def counts(triaged: list[TriageResult], outcomes: list[Outcome], already_killed: int) -> dict:
    c = {
        "open_mutants": len(triaged),
        "ignored_by_rule": sum(t.verdict == "ignore" and t.source == "rule" for t in triaged),
        "ignored_by_llm": sum(t.verdict == "ignore" and t.source != "rule" for t in triaged),
        "triage_errors": sum(t.verdict == "error" for t in triaged),
        "untriaged": sum(t.verdict == "untriaged" for t in triaged),
        "write_test": sum(t.verdict == "write_test" for t in triaged),
        "report_bug_triage": sum(t.verdict == "report_bug" for t in triaged),
        "already_killed": already_killed,
    }
    for status in ("accepted", "report_bug", "gave_up", "rejected", "error"):
        c[f"generate_{status}"] = sum(o.status == status for o in outcomes)
    return c


def summary_text(run_id: str, mode: str, before: dict | None, after: dict | None, c: dict, usage: dict) -> str:
    def score(stats):
        s = mutation_score(stats) if stats else None
        return "n/a" if s is None else f"{s:.1%} ({stats['killed']}/{stats['total']} killed, {stats['survived']} survived, {stats['no_tests']} no tests)"

    lines = [
        f"Run {run_id} ({mode})",
        f"  Mutation score before: {score(before)}",
        f"  Mutation score after:  {score(after)}",
        f"  Open mutants:          {c['open_mutants']}",
        f"    ignored by rule:     {c['ignored_by_rule']}",
        f"    ignored by LLM:      {c['ignored_by_llm']}",
        f"    needs a test:        {c['write_test']}",
        f"    possible bug:        {c['report_bug_triage']}",
        f"    triage errors:       {c['triage_errors']}",
        f"    not triaged (--no-llm): {c.get('untriaged', 0)}",
        f"  Killed by an earlier test in this run: {c['already_killed']}",
        f"  New tests accepted:    {c['generate_accepted']}",
        f"  Bugs found while writing tests: {c['generate_report_bug']}",
        f"  Gave up:               {c['generate_gave_up']}",
        f"  Rejected by you:       {c['generate_rejected']}",
        f"  Generation errors:     {c['generate_error']}",
    ]
    for model, u in usage.items():
        lines.append(f"  {model}: {u['calls']} calls, {u['input_tokens']:,} input / {u['output_tokens']:,} output tokens")
    return "\n".join(lines)


def append_history(cfg: Config, record: dict) -> None:
    path = cfg.cache_dir / "history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(record, default=str) + "\n")


def git_sha(cfg: Config) -> str:
    proc = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=cfg.root, capture_output=True, text=True)
    return proc.stdout.strip()


def history_record(cfg: Config, run_id: str, mode: str, before, after, c: dict, usage: dict, prs: list, issues: list) -> dict:
    return {
        "run_id": run_id,
        "time": datetime.now().isoformat(timespec="seconds"),
        "git_sha": git_sha(cfg),
        "mode": mode,
        "score_before": mutation_score(before) if before else None,
        "score_after": mutation_score(after) if after else None,
        "stats_before": before,
        "stats_after": after,
        "counts": c,
        "usage": usage,
        "prs": prs,
        "issues": issues,
    }


def stats_report(cfg: Config) -> str:
    """Score over time, and how many generated PRs were merged or closed."""
    path = cfg.cache_dir / "history.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    out = ["Run              Mode   Sha      Score before  after   Tests  Bugs"]
    for r in rows[-20:]:
        b = r.get("score_before")
        a = r.get("score_after")
        c = r.get("counts", {})
        out.append(
            f"{r['run_id']:<16} {r['mode']:<6} {r.get('git_sha', ''):<8} "
            f"{'' if b is None else f'{b:.1%}':>12}  {'' if a is None else f'{a:.1%}':>6}  "
            f"{c.get('generate_accepted', 0):>5}  {c.get('report_bug_triage', 0) + c.get('generate_report_bug', 0):>4}"
        )
    if not rows:
        out.append("(no runs yet)")

    if not shutil.which("gh"):
        return "\n".join(out + ["\n(gh not installed: showing local history only)"])
    proc = subprocess.run(
        ["gh", "pr", "list", "--label", cfg.pr_label, "--state", "all", "--limit", "500", "--json", "state"],
        cwd=cfg.root, capture_output=True, text=True,
    )
    if proc.returncode == 0:
        states = [p["state"] for p in json.loads(proc.stdout or "[]")]
        merged, closed, open_ = states.count("MERGED"), states.count("CLOSED"), states.count("OPEN")
        decided = merged + closed
        rate = f"{merged / decided:.0%}" if decided else "n/a"
        out.append(f"\nGenerated test PRs: {merged} merged, {closed} closed, {open_} open. Acceptance: {rate}")
    else:
        out.append("\n(gh not available: cannot count generated PRs)")
    return "\n".join(out)


def diff_comment(cfg: Config, base: str | None, triaged: list[TriageResult], outcomes: list[Outcome],
                 reports: list[dict], prs: list[dict], killed: set[str] | None = None) -> str:
    """A PR comment for diff mode: questions first, since they need a person."""
    functions = sorted({f"`{t.mutant.qualname}`" for t in triaged})
    accepted = [o for o in outcomes if o.status == "accepted"]
    lines = ["### Mutation testing of this change", ""]
    scope = f"Changed functions since `{base}`" if base else "Full mutation run"
    lines.append(
        scope
        + (f" ({', '.join(functions)})" if functions else "")
        + f": {len(triaged)} mutant(s) got past the existing tests."
    )
    if reports:
        lines += ["", f"**{len(reports)} question(s): is this behavior intended?**", ""]
        for r in reports:
            m = r["triage"].mutant
            lines.append(f"- `{m.source_file}:{m.line}` — {r['question'] or 'Is the current behavior intended?'}")
    if accepted:
        lines += ["", f"**{len(accepted)} new test(s)** kill mutants the suite missed:", ""]
        urls = {mm: p["url"] for p in prs if p.get("url") for mm in p["mutants"]}
        for o in accepted:
            where = f" ({urls[o.mutant]})" if o.mutant in urls else ""
            lines.append(f"- `{o.node_id}`{where}: {o.explanation}")
    untriaged = [t for t in triaged if t.verdict in {"untriaged", "write_test", "error"}]
    written = {o.mutant for o in accepted} | (killed or set())
    missed = [t for t in untriaged if t.mutant.name not in written]
    if missed:
        lines += ["", f"**{len(missed)} mutant(s) the tests still miss:**", ""]
        for t in missed[:25]:
            m = t.mutant
            change = next((ln[1:].strip() for ln in m.diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")), "")
            lines.append(f"- `{m.source_file}:{m.line}` `{m.qualname}` → `{change[:80]}`")
        if len(missed) > 25:
            lines.append(f"- ... and {len(missed) - 25} more")
    ignored = sum(t.verdict == "ignore" for t in triaged)
    gave_up = sum(o.status == "gave_up" for o in outcomes)
    lines += ["", f"{ignored} mutant(s) were judged harmless (equivalent or cosmetic); the loop gave up on {gave_up}."]
    lines += ["", "<sub>Generated by mutation_agent. Questions come from mutants that behave as well as the current code.</sub>"]
    return "\n".join(lines) + "\n"
