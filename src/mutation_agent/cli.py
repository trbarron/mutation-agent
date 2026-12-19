"""Command line: ``python -m mutation_agent [run|stats] [options]``.

Examples:
    python -m mutation_agent --dry-run                 # mutate and triage only
    python -m mutation_agent --limit 5                 # write tests, approve each one
    python -m mutation_agent --auto --pr each          # no prompts, one PR per test
    python -m mutation_agent --diff-base origin/dev    # only what this branch changed
    python -m mutation_agent stats                     # score history, PR acceptance
"""

from __future__ import annotations

import argparse
import os
import sys

from . import github, mutation, pipeline, reporting
from .config import load_config


def _load_env() -> None:
    try:
        from dotenv import find_dotenv, load_dotenv
    except ImportError:
        return
    load_dotenv(find_dotenv(usecwd=True))


def _approver(triaged, test_class, test_code, verdict) -> bool:
    print("\n" + "-" * 72)
    print(f"Proposed test for {triaged.mutant.name} -> {verdict.node_id}")
    for check in verdict.checks:
        print(f"  passed: {check}")
    print("-" * 72)
    print(test_code.rstrip())
    print("-" * 72)
    while True:
        answer = input("Keep this test? [y/n]: ").strip().lower()
        if answer in {"y", "yes"}:
            return True
        if answer in {"n", "no"}:
            return False


def positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return n


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mutation-agent", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="mutate, triage and write tests (the default)")
    run.add_argument("--provider", choices=["codex", "openai"],
                     help="Codex with ChatGPT sign-in (default) or the metered OpenAI API")
    run.add_argument("--auto", action="store_true", help="keep every test that passes the checks, without asking")
    run.add_argument("--dry-run", action="store_true", help="mutate and triage only; change no files")
    run.add_argument("--limit", type=positive_int, help="work on at most N open mutants")
    run.add_argument("--only", metavar="GLOB", help="only mutants whose name matches, e.g. 'cat_finder.x_get_label*'")
    run.add_argument("--diff-base", metavar="REF", help="only mutate functions changed since REF (e.g. origin/dev)")
    run.add_argument("--skip-mutation", action="store_true", help="reuse the last mutmut results")
    run.add_argument("--no-llm", action="store_true",
                     help="rules only: list surviving mutants without triage or tests (for CI without an API key)")
    run.add_argument("--fresh-triage", action="store_true", help="ignore cached triage answers")
    run.add_argument("--pr", choices=["none", "each", "batch"], default="none",
                     help="open pull requests for accepted tests (default: leave them in the test file)")
    run.add_argument("--keep-tests", action="store_true", help="with --pr, also keep the tests in this checkout")
    run.add_argument("--file-issues", action="store_true", help="open a GitHub issue for each possible bug")
    run.add_argument("--comment-pr", metavar="NUMBER", help="post a summary with the bug questions on this PR")
    run.add_argument("--model", help="model for test generation (or AGENTIC_GENERATE_MODEL)")
    run.add_argument("--triage-model", help="model for triage (or AGENTIC_TRIAGE_MODEL)")
    run.add_argument("--max-attempts", type=positive_int, help="try_test calls allowed per mutant")
    run.add_argument("--max-children", type=int, help="parallel mutmut workers")
    run.add_argument("--no-final-score", action="store_true", help="skip the last full mutmut run")

    sub.add_parser("stats", help="mutation score over time and how many generated PRs were merged")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] not in {"run", "stats", "-h", "--help"}:
        argv.insert(0, "run")
    args = build_parser().parse_args(argv)
    cfg = load_config(provider=getattr(args, "provider", None))

    if args.command == "stats":
        print(reporting.stats_report(cfg))
        return 0

    if args.model:
        cfg.generate_model = args.model
    if args.triage_model:
        cfg.triage_model = args.triage_model
    if args.max_attempts:
        cfg.max_attempts = args.max_attempts
    if args.diff_base and args.comment_pr is None and os.getenv("AGENTIC_COMMENT_PR"):
        args.comment_pr = os.getenv("AGENTIC_COMMENT_PR")

    if args.no_llm:
        args.dry_run = True
    interactive = not args.auto and not args.dry_run
    if interactive and not sys.stdin.isatty():
        print("Not running in a terminal, so tests cannot be approved one by one. Pass --auto or --dry-run.",
              file=sys.stderr)
        return 2

    llm = None
    if not args.no_llm:
        print(f"Provider: {cfg.provider}")
        if cfg.provider == "codex":
            from .codex import CodexError, CodexLLM

            try:
                llm = CodexLLM()
            except CodexError as e:
                raise SystemExit(str(e)) from None
        else:
            from .llm import OpenAILLM

            _load_env()
            if not os.getenv("OPENAI_API_KEY"):
                raise SystemExit("--provider openai requires OPENAI_API_KEY.")
            llm = OpenAILLM()
            llm.check_models(cfg.triage_model, *([] if args.dry_run else [cfg.generate_model]))

    opts = pipeline.Options(
        diff_base=args.diff_base,
        skip_mutation=args.skip_mutation,
        dry_run=args.dry_run,
        limit=args.limit,
        only=args.only,
        fresh_triage=args.fresh_triage,
        pr=args.pr,
        keep_tests=args.keep_tests,
        file_issues=args.file_issues,
        comment_pr=args.comment_pr,
        final_score=not args.no_final_score,
        max_children=args.max_children,
        use_llm=not args.no_llm,
    )
    try:
        pipeline.run(cfg, opts, llm, approve=_approver if interactive else None)
    except (github.GitHubError, mutation.MutmutError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. The test file is back to its last accepted state.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
