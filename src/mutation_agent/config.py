"""Settings for one repository, read from ``[tool.mutation_agent]`` in pyproject.toml.

Every repo-specific fact the loop needs lives here or in the hints file, so the
package itself can be copied into another repository unchanged.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

OPENAI_MODEL = "gpt-5.4-mini"


@dataclass
class Config:
    root: Path
    source_paths: list[str]
    test_file: str = ""
    test_paths: list[str] = field(default_factory=list)
    base_branch: str = "main"
    hints_file: str | None = None
    provider: str = "codex"
    triage_model: str = "default"
    generate_model: str = "default"
    agy_effort: str | None = None
    # How many times the generator may call try_test for one mutant.
    max_attempts: int = 5
    # Additional passes required after the first pass on the original code.
    flaky_runs: int = 3
    # Longer generated tests are rejected: they are usually mocking the world.
    max_test_lines: int = 60
    # Builtin crash exceptions allowed as explicit contracts in generated tests.
    allow_crash_errors: list[str] = field(default_factory=list)
    # Parallel LLM calls during triage.
    triage_workers: int = 5
    pytest_timeout: int = 300
    pr_label: str = "agentic-test"
    issue_label: str = "agentic-bug-report"
    on_dependency_change: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def cache_dir(self) -> Path:
        return self.root / ".mutation_agent_cache"

    @property
    def test_path(self) -> Path:
        return self.root / self.test_file

    def suite_targets(self) -> list[str]:
        """Pytest targets for full-suite checks (startup and post-candidate)."""
        if self.test_paths:
            return list(self.test_paths)
        return [self.test_file] if self.test_file else []

    def hints(self) -> str:
        if not self.hints_file:
            return ""
        path = self.root / self.hints_file
        return path.read_text() if path.exists() else ""


def find_root(start: Path | None = None) -> Path:
    """The nearest directory at or above ``start`` that holds a pyproject.toml."""
    here = (start or Path.cwd()).resolve()
    for candidate in [here, *here.parents]:
        if (candidate / "pyproject.toml").exists():
            return candidate
    raise SystemExit("No pyproject.toml found. Run from inside the repository you want to harden.")


def load_config(
    root: Path | None = None, *, provider: str | None = None, require_test_file: bool = True
) -> Config:
    root = find_root(root)
    data = tomllib.loads((root / "pyproject.toml").read_text())
    tool = data.get("tool", {})
    section = dict(tool.get("mutation_agent", tool.get("agentic_testing", {})))
    mutmut = tool.get("mutmut", {})

    source_paths = section.pop("source_paths", None) or mutmut.get("source_paths") or mutmut.get("paths_to_mutate")
    if not source_paths:
        raise SystemExit("Set source_paths in [tool.mutation_agent] or [tool.mutmut] in pyproject.toml.")
    if isinstance(source_paths, str):
        source_paths = [source_paths]

    test_file = section.pop("test_file", None) or ""
    if require_test_file and not test_file:
        raise SystemExit("Set test_file in [tool.mutation_agent]: the file new tests are added to.")

    test_paths = section.pop("test_paths", None) or mutmut.get("pytest_add_cli_args_test_selection") or []
    if isinstance(test_paths, str):
        test_paths = [test_paths]
    # Keep only path-like entries (not pytest flags like -m or -k).
    test_paths = [p for p in test_paths if isinstance(p, str) and not p.startswith("-")]

    known = {
        f for f in Config.__dataclass_fields__
        if f not in {"root", "source_paths", "test_file", "test_paths", "on_dependency_change", "extra"}
    }
    kwargs = {k: section.pop(k) for k in list(section) if k in known}

    provider = provider or os.getenv("AGENTIC_PROVIDER") or kwargs.get("provider", "codex")
    if provider not in {"codex", "agy", "openai"}:
        raise SystemExit(f"Unknown provider: {provider}")
    kwargs["provider"] = provider
    default_model = OPENAI_MODEL if provider == "openai" else "default"
    # Environment variables win, so a run can switch models without editing the repo.
    kwargs["triage_model"] = os.getenv("AGENTIC_TRIAGE_MODEL") or kwargs.get("triage_model", default_model)
    kwargs["generate_model"] = os.getenv("AGENTIC_GENERATE_MODEL") or kwargs.get("generate_model", default_model)
    kwargs["agy_effort"] = os.getenv("AGENTIC_AGY_EFFORT") or kwargs.get("agy_effort")

    return Config(
        root=root,
        source_paths=list(source_paths),
        test_file=test_file,
        test_paths=list(test_paths),
        on_dependency_change=mutmut.get("on_dependency_change"),
        extra=section,
        **kwargs,
    )


def subprocess_env() -> dict[str, str]:
    """Do not forward credentials used by the loop or cloud CLIs to pytest or mutmut."""
    env = os.environ.copy()
    for name in (
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "CODEX_ACCESS_TOKEN",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "ANTIGRAVITY_API_KEY",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "MUTANT_UNDER_TEST",
    ):
        env.pop(name, None)
    return env
