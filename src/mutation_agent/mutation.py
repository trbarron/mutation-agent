"""Thin wrapper around the mutmut 3 command line.

mutmut keeps every mutant inside ``mutants/`` and switches between them with a
trampoline, so nothing here ever writes to the real source files. To check one
mutant again (for example after adding a test), run ``mutmut run <name>``.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config, subprocess_env

# cat_finder.x_get_label__mutmut_3
# cat_finder.xǁTimestampedStreamǁwrite__mutmut_5
_NAME_RE = re.compile(
    r"^(?P<module>.+)\.x(?:ǁ(?P<cls>[^ǁ.]+)ǁ(?P<meth>[^.]+)|_(?P<func>[^.]+))__mutmut_(?P<n>\d+)$"
)

# Statuses that mean "the test suite noticed the mutant".
KILLED_STATUSES = {"killed"}
# Statuses the loop works on.
OPEN_STATUSES = {"survived", "no tests"}


class MutmutError(RuntimeError):
    pass


class NoMatchingMutants(MutmutError):
    pass


@dataclass
class Mutant:
    name: str
    status: str
    module: str
    function: str  # bare function or method name
    class_name: str | None
    number: int
    source_file: str = ""  # path relative to the repo root
    diff: str = ""
    line: int | None = None  # first changed line in the real source file
    covering_tests: list[str] = field(default_factory=list)

    @property
    def qualname(self) -> str:
        return f"{self.class_name}.{self.function}" if self.class_name else self.function

    @property
    def mangled_function(self) -> str:
        """The mutmut key without the mutant number, e.g. ``cat_finder.x_get_label``."""
        return self.name.rsplit("__mutmut_", 1)[0]

    @property
    def mutant_def_name(self) -> str:
        """Name of this mutant's function inside ``mutants/<file>``."""
        return self.name[len(self.module) + 1 :]

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "status": self.status,
            "qualname": self.qualname,
            "source_file": self.source_file,
            "line": self.line,
            "diff": self.diff,
            "covering_tests": self.covering_tests,
        }


def parse_name(name: str, status: str = "") -> Mutant:
    m = _NAME_RE.match(name)
    if not m:
        raise ValueError(f"Not a mutmut 3 mutant name: {name!r}")
    return Mutant(
        name=name,
        status=status,
        module=m["module"],
        function=m["meth"] or m["func"],
        class_name=m["cls"],
        number=int(m["n"]),
    )


def function_pattern(module: str, qualname: str) -> str:
    """A ``mutmut run`` pattern that selects every mutant of one function."""
    if "." in qualname:
        cls, meth = qualname.split(".", 1)
        return f"{module}.xǁ{cls}ǁ{meth}__mutmut_*"
    return f"{module}.x_{qualname}__mutmut_*"


def module_to_path(cfg: Config, module: str) -> str:
    """Find the source file mutmut means by ``module``."""
    rel = module.replace(".", "/")
    candidates = [f"{rel}.py", f"{rel}/__init__.py", f"src/{rel}.py", f"src/{rel}/__init__.py"]
    for source in cfg.source_paths:
        source = source.rstrip("/")
        if source.endswith(".py"):
            stem = source[:-3]
            if stem == rel or stem.endswith("/" + rel) or stem.removeprefix("src/") == rel:
                return source
        else:
            candidates += [f"{source}/{rel}.py", f"{source}/{rel}/__init__.py"]
    for candidate in candidates:
        if (cfg.root / candidate).exists():
            return candidate
    raise FileNotFoundError(f"Cannot find the source file for module {module!r}")


def _mutmut(cfg: Config, *args: str, timeout: int = 1800) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "mutmut", *args],
        cwd=cfg.root,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=subprocess_env(),
    )


def run(cfg: Config, names: list[str] | None = None, max_children: int | None = None, log_path: Path | None = None) -> None:
    """``mutmut run`` for everything, or only for the given names or patterns."""
    args = ["run"]
    if max_children:
        args += ["--max-children", str(max_children)]
    args += list(names or [])
    proc = _mutmut(cfg, *args)
    output = proc.stdout + proc.stderr
    if log_path:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a") as f:
            f.write(f"$ mutmut {' '.join(args)}\n{output}\n")
    if proc.returncode != 0:
        if names and "AssertionError: Filtered for specific mutants, but nothing matches" in output:
            raise NoMatchingMutants("No matching mutants for the selected functions.")
        tail = "\n".join(output.replace("\r", "\n").splitlines()[-30:])
        raise MutmutError(f"mutmut {' '.join(args[:2])} failed (exit {proc.returncode}):\n{tail}")


def parse_results(text: str) -> dict[str, str]:
    results = {}
    for line in text.splitlines():
        line = line.strip()
        if "__mutmut_" not in line or ": " not in line:
            continue
        name, _, status = line.rpartition(": ")
        results[name.strip()] = status.strip()
    return results


def results(cfg: Config) -> dict[str, str]:
    """Every mutant's status, keyed by mutant name."""
    proc = _mutmut(cfg, "results", "--all", "true", timeout=300)
    if proc.returncode != 0:
        raise MutmutError(f"mutmut results failed:\n{proc.stderr[-2000:]}")
    return parse_results(proc.stdout)


def show(cfg: Config, name: str) -> str:
    """The mutant's diff. Line numbers in it count from the function's ``def``."""
    # mutmut 3.10's own indexed reader avoids starting Python for each survivor.
    # It resolves paths against cwd, so keep the CLI for calls from subfolders.
    if Path.cwd().resolve() == cfg.root.resolve():
        from mutmut.mutation.diff_apply import get_diff_for_mutant

        source = module_to_path(cfg, parse_name(name).module)
        return get_diff_for_mutant(name, path=source).strip()
    proc = _mutmut(cfg, "show", name, timeout=120)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise MutmutError(f"mutmut show {name} failed: {proc.stderr[-1000:]}")
    lines = [line for line in proc.stdout.splitlines() if not line.startswith("# ")]
    return "\n".join(lines).strip()


def tests_for(cfg: Config, name: str) -> list[str]:
    proc = _mutmut(cfg, "tests-for-mutant", name, timeout=120)
    return [line.strip() for line in proc.stdout.splitlines() if "::" in line]


def covering_tests(cfg: Config) -> dict[str, list[str]]:
    """Tests that call each mutated function, keyed by the mutant name without its number.

    Read from mutmut's stats file, which is much faster than one
    ``mutmut tests-for-mutant`` call per mutant. It is per function, not per line.
    """
    path = cfg.root / "mutants" / "mutmut-stats.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    return {k: sorted(v) for k, v in (data.get("tests_by_mangled_function_name") or {}).items()}


def cicd_stats(cfg: Config) -> dict:
    """Counts by status for the last run (killed, survived, no_tests, total, ...)."""
    proc = _mutmut(cfg, "export-cicd-stats", timeout=300)
    if proc.returncode != 0:
        raise MutmutError(f"mutmut export-cicd-stats failed:\n{proc.stderr[-2000:]}")
    path = cfg.root / "mutants" / "mutmut-cicd-stats.json"
    return json.loads(path.read_text())


def mutation_score(stats: dict) -> float | None:
    """Share of mutants the suite notices, out of all mutants that were not skipped."""
    total = stats.get("total", 0) - stats.get("skipped", 0)
    if total <= 0:
        return None
    return stats.get("killed", 0) / total


def status_of(cfg: Config, name: str) -> str:
    return results(cfg).get(name, "unknown")


def recheck(cfg: Config, name: str, log_path: Path | None = None) -> str:
    """Run one mutant against the current tests and return its new status."""
    run(cfg, [name], log_path=log_path)
    return status_of(cfg, name)


def mutants_file(cfg: Config, source_file: str) -> Path:
    return cfg.root / "mutants" / source_file
