"""The whole loop: mutate, triage, write tests, report.

    mutmut run  ->  open mutants  ->  rule + LLM triage  ->  for each write_test:
        re-check (an earlier test may already kill it)  ->  tool loop  ->  gates
    ->  bug questions, PRs, issues, score history
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass

from . import github, mutation, reporting, verify
from . import source_context as sc
from .config import Config
from .generator import Approver, Outcome, generate
from .llm import LLM, ProviderError
from .mutation import Mutant
from .runlog import RunLog
from .triage import TriageResult, rule_triage, triage_all


@dataclass
class Options:
    diff_base: str | None = None  # only mutate functions changed since this ref
    skip_mutation: bool = False
    dry_run: bool = False  # triage only: no test generation, no file changes
    limit: int | None = None
    only: str | None = None  # glob on mutant names
    fresh_triage: bool = False
    pr: str = "none"  # none | each | batch
    keep_tests: bool = False  # with --pr, also keep accepted tests in this checkout
    file_issues: bool = False
    comment_pr: str | None = None
    final_score: bool = True
    max_children: int | None = None
    use_llm: bool = True  # False: rules only, report the rest as untriaged


def _section(title: str) -> None:
    print(f"\n== {title} " + "=" * max(0, 70 - len(title)))


def collect_open_mutants(cfg: Config, opts: Options, changed: dict[str, set[str]] | None) -> list[Mutant]:
    statuses = mutation.results(cfg)
    covering = mutation.covering_tests(cfg)
    mutants = []
    for name, status in statuses.items():
        if status not in mutation.OPEN_STATUSES:
            continue
        if opts.only and not fnmatch.fnmatchcase(name, opts.only):
            continue
        m = mutation.parse_name(name, status)
        m.source_file = mutation.module_to_path(cfg, m.module)
        if changed is not None and m.qualname not in changed.get(m.source_file, set()):
            continue
        m.covering_tests = covering.get(m.mangled_function, [])
        mutants.append(m)
    mutants.sort(key=lambda m: (m.mangled_function, m.number))
    if opts.limit:
        if opts.use_llm:
            # Don't let rule-ignored cosmetic mutants consume the LLM --limit budget.
            selected: list[Mutant] = []
            non_rule = 0
            for m in mutants:
                if rule_triage(cfg, m) is not None:
                    selected.append(m)
                elif non_rule < opts.limit:
                    selected.append(m)
                    non_rule += 1
                if non_rule >= opts.limit:
                    break
            mutants = selected
        else:
            mutants = mutants[: opts.limit]
    for m in mutants:
        sc.enrich(cfg, m, with_tests=False)
    return mutants


def run(cfg: Config, opts: Options, llm: LLM | None, approve: Approver | None = None) -> dict:
    if opts.diff_base and opts.pr != "none":
        raise SystemExit(
            "--pr builds branches from origin/<base>, which does not contain your --diff-base changes. "
            "Omit --pr to keep tests on your current branch, or run without --diff-base."
        )
    if cfg.on_dependency_change != "rerun":
        print(
            "Warning: [tool.mutmut] on_dependency_change is not set to 'rerun'. "
            "mutmut may reuse stale results after tests are edited."
        )
    log = RunLog(cfg.cache_dir)
    log.event("provider", name=cfg.provider if opts.use_llm else "offline")
    mode = "diff" if opts.diff_base else "full"
    print(f"Run {log.run_id} ({mode}). Logs: {log.dir}")

    _section("Check: the test suite passes on the current code")
    ok, out = verify.run_pytest(cfg, *cfg.suite_targets())
    if not ok:
        print(verify.trim(out, 2000))
        raise SystemExit("The test suite fails before any change. Fix it first.")
    print("OK")

    def empty_diff(message: str) -> dict:
        print(message)
        body = f"### Mutation testing of this change\n\n{message}\n"
        log.write("comment.md", body)
        if opts.comment_pr:
            github.comment_on_pr(cfg, opts.comment_pr, body)
        return {"run_id": log.run_id, "counts": {}, "dir": str(log.dir)}

    changed = None
    patterns: list[str] = []
    if opts.diff_base:
        changed = sc.changed_functions(cfg, opts.diff_base)
        patterns = [
            mutation.function_pattern(sc.guess_module(f, cfg.source_paths), q)
            for f, qs in changed.items()
            for q in sorted(qs)
        ]
        print(f"Changed since {opts.diff_base}: " + (", ".join(f"{f}:{q}" for f, qs in changed.items() for q in sorted(qs)) or "nothing"))
        if not patterns:
            return empty_diff("No configured functions changed.")

    before = None
    if not opts.skip_mutation:
        _section("Mutation: mutmut run" + (f" ({len(patterns)} function(s))" if patterns else ""))
        try:
            mutation.run(cfg, patterns or None, max_children=opts.max_children, log_path=log.mutmut_log)
        except mutation.NoMatchingMutants:
            return empty_diff("No mutants matched the changed functions. Check exclusions and module paths.")
    if mode == "full":
        before = mutation.cicd_stats(cfg)
        score = reporting.mutation_score(before)
        label = "n/a" if score is None else f"{score:.1%}"
        print(f"Score: {label} — {before['killed']} killed, "
              f"{before['survived']} survived, {before['no_tests']} with no tests, of {before['total']}")

    mutants = collect_open_mutants(cfg, opts, changed)
    _section(f"Triage: {len(mutants)} open mutant(s)")
    triaged = triage_all(cfg, llm, mutants, log, fresh=opts.fresh_triage, use_llm=opts.use_llm)
    for t in triaged:
        print(f"  {t.verdict:<10} [{t.source}] {t.mutant.name}: {t.reason[:110]}")
    log.write_json("triage.json", [t.to_dict() for t in triaged])

    outcomes: list[Outcome] = []
    killed = set()
    already_killed = 0
    snapshot = cfg.test_path.read_bytes() if cfg.test_file and cfg.test_path.exists() else b""
    queue = [t for t in triaged if t.verdict == "write_test"]
    if any(t.verdict == "error" for t in triaged):
        raise SystemExit(f"Triage incomplete. Re-run to reuse cached answers. Details in {log.dir / 'triage.json'}.")

    if not opts.dry_run and opts.use_llm and queue:
        if llm is None:
            raise SystemExit("Test generation requires a configured provider.")
        _section(f"Generate: {len(queue)} test(s) to write")
        last_error = None
        checked = set()
        tests_changed = False
        queue.sort(key=lambda t: (t.mutant.mangled_function, t.mutant.number))
        for i, t in enumerate(queue, 1):
            print(f"\n[{i}/{len(queue)}] {t.mutant.name} ({t.mutant.source_file}:{t.mutant.line})")
            # One mutmut run can recheck a whole function. Reuse only confirmed kills
            # after accepting another test, since the rest may now be caught as well.
            group = []
            if t.mutant.name not in killed:
                for candidate in queue[i - 1:]:
                    if candidate.mutant.mangled_function != t.mutant.mangled_function:
                        break
                    if candidate.mutant.name not in killed:
                        group.append(candidate.mutant)
            if tests_changed and group and t.mutant.name not in checked:
                names = [m.name for m in group]
                mutation.run(cfg, names, max_children=opts.max_children, log_path=log.mutmut_log)
                statuses = mutation.results(cfg)
                killed.update(n for n in names if statuses.get(n) in mutation.KILLED_STATUSES)
                checked.update(names)
            if t.mutant.name in killed:
                already_killed += 1
                log.event("already_killed", mutant=t.mutant.name)
                continue
            related = [m for m in group[1:] if m.name not in killed][:32]
            try:
                outcome = generate(cfg, llm, t, log, approve=approve, related=related)
                if outcome.status == "accepted":
                    tests_changed = True
                    checked.clear()
            except ProviderError as e:
                outcome = Outcome("error", t.mutant.name, reason=str(e))
                outcomes.append(outcome)
                log.event("outcome", **outcome.to_dict())
                print(f"Stopping generation: {e}")
                break
            except Exception as e:  # keep going; the guard has restored the test file
                outcome = Outcome("error", t.mutant.name, reason=f"{type(e).__name__}: {e}")
                print(f"     error: {outcome.reason}")
            outcomes.append(outcome)
            if outcome.status == "error" and outcome.reason == last_error:
                # The same error twice in a row (no credit, bad key, model gone) will not fix itself.
                print("     The same error twice in a row: stopping test generation.")
                log.event("outcome", **outcome.to_dict())
                break
            last_error = outcome.reason if outcome.status == "error" else None
            log.event("outcome", **outcome.to_dict())
            print(f"     -> {outcome.status}" + (f": {outcome.reason}" if outcome.reason else ""))

    reports = reporting.bug_reports(triaged, outcomes)
    log.write("bug_reports.md", reporting.bug_reports_file(reports))
    log.write("accepted_tests.py", reporting.accepted_tests_file(outcomes))
    log.write_json("outcomes.json", [o.to_dict() for o in outcomes])

    accepted = [o for o in outcomes if o.status == "accepted"]
    after = None if accepted else before
    if mode == "full" and opts.final_score and accepted:
        # Measured before any PR step puts the test file back.
        _section("Final score")
        mutation.run(cfg, max_children=opts.max_children, log_path=log.mutmut_log)
        after = mutation.cicd_stats(cfg)

    by_name = {t.mutant.name: t for t in triaged}
    prs, issues = [], []
    failed = any(o.status == "error" for o in outcomes)
    if opts.pr != "none" and accepted and not failed:
        _section(f"Pull requests ({opts.pr})")
        prs = github.open_test_prs(cfg, outcomes, by_name, opts.pr, log.run_id)
        published = {m for pr in prs if pr.get("url") for m in pr["mutants"]}
        if not opts.keep_tests and all(o.mutant in published for o in accepted):
            cfg.test_path.write_bytes(snapshot)
        elif any(o.mutant not in published for o in accepted):
            print(f"Some PRs failed. All accepted tests remain in {cfg.test_file}.")
    if opts.file_issues and reports and not failed:
        _section("Issues")
        issues = github.file_issues(cfg, reports)
    if accepted:
        if mode == "diff" and not after:
            # Refresh remaining diff-scoped mutants so comment.md includes collateral kills.
            remaining = [t.mutant.name for t in triaged if t.mutant.name not in killed]
            if remaining:
                mutation.run(cfg, remaining, max_children=opts.max_children, log_path=log.mutmut_log)
        if after or mode == "diff":
            statuses = mutation.results(cfg)
            killed.update(t.mutant.name for t in triaged if statuses.get(t.mutant.name) in mutation.KILLED_STATUSES)
    body = reporting.diff_comment(cfg, opts.diff_base, triaged, outcomes, reports, prs, killed)
    log.write("comment.md", body)

    usage = llm.usage.to_dict() if llm is not None and hasattr(llm, "usage") else {}
    c = reporting.counts(triaged, outcomes, already_killed)
    summary = reporting.summary_text(log.run_id, mode, before, after, c, usage)
    log.write("summary.txt", summary + "\n")
    record = reporting.history_record(cfg, log.run_id, mode, before, after, c, usage, prs, issues)
    record["provider"] = cfg.provider if opts.use_llm else "offline"
    reporting.append_history(cfg, record)
    _section("Summary")
    print(summary)
    print(f"\nPossible bugs: {log.dir / 'bug_reports.md'}")
    if accepted and (failed or opts.pr == "none"):
        print(f"{len(accepted)} new test(s) are in {cfg.test_file}. Review them with git diff.")
    if c["generate_error"]:
        raise SystemExit(f"Generation incomplete. See {log.dir / 'outcomes.json'}.")
    if opts.comment_pr:
        url = github.comment_on_pr(cfg, opts.comment_pr, body)
        print(f"Commented on PR {opts.comment_pr}: {url}")
    if any(r.get("error") for r in prs + issues):
        raise github.GitHubError(f"Some GitHub requests failed. See {log.dir} and the run history.")
    return {"run_id": log.run_id, "counts": c, "prs": prs, "issues": issues, "dir": str(log.dir)}
