"""Read source and test files with ``ast`` to build context for the LLM.

Everything the prompts say about the code is taken from the code itself, so
nothing goes stale when the code changes, and nothing is specific to one repo.
"""

from __future__ import annotations

import ast
import functools
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import mutation
from .config import Config
from .mutation import Mutant

FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef

# Calls whose string arguments only change what a human reads.
_COSMETIC_CALLS = {"print", "exit", "quit", "warn"}
_COSMETIC_OWNERS = {"logging", "logger", "log", "warnings", "sys"}


@functools.lru_cache(maxsize=32)
def _parse(path: str, mtime_ns: int) -> tuple[ast.Module, tuple[str, ...]]:
    text = Path(path).read_text()
    return ast.parse(text), tuple(text.splitlines())


def parse_file(path: Path) -> tuple[ast.Module, list[str]]:
    """Parse a file once per modification; the mutants file can be megabytes."""
    tree, lines = _parse(str(path), path.stat().st_mtime_ns)
    return tree, list(lines)


def _find_functions(tree: ast.Module, name: str, class_name: str | None = None) -> list[FunctionNode]:
    """All matching defs (handles @property + @x.setter and nested defs/classes)."""
    if class_name:
        parts = class_name.split(".")
        body = tree.body
        for part in parts:
            cls = next((n for n in body if isinstance(n, ast.ClassDef) and n.name == part), None)
            if cls is None:
                return []
            body = cls.body
        return [n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]

    direct = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    if direct:
        return direct
    # Fallback for nested helper functions.
    nested: list[FunctionNode] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            nested.append(node)
    return nested


def find_function(
    tree: ast.Module, name: str, class_name: str | None = None, *, mut_fn: FunctionNode | None = None
) -> FunctionNode | None:
    matches = _find_functions(tree, name, class_name)
    if not matches:
        return None
    if len(matches) == 1 or mut_fn is None:
        return matches[0]
    # Disambiguate duplicate names (e.g. @property getter vs setter) by smallest AST diff.
    return min(matches, key=lambda candidate: len(list(changed_nodes(candidate, mut_fn))))


def node_start(node: ast.AST) -> int:
    """First line of a def, counting its decorators."""
    lines = [node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])]
    return min(lines)


def numbered(lines: list[str], start: int, end: int) -> str:
    """Lines ``start``..``end`` (1-based, inclusive) with line numbers."""
    return "\n".join(f"{i:4d}| {lines[i - 1]}" for i in range(start, min(end, len(lines)) + 1))


def original_function(cfg: Config, mutant: Mutant, *, mut_fn: FunctionNode | None = None) -> tuple[FunctionNode, list[str]]:
    tree, lines = parse_file(cfg.root / mutant.source_file)
    if mut_fn is None:
        mut_fn = mutant_function(cfg, mutant)
    node = find_function(tree, mutant.function, mutant.class_name, mut_fn=mut_fn)
    if node is None:
        raise LookupError(f"{mutant.qualname} not found in {mutant.source_file}")
    return node, lines


def mutant_function(cfg: Config, mutant: Mutant) -> FunctionNode | None:
    path = mutation.mutants_file(cfg, mutant.source_file)
    if not path.exists():
        return None
    tree, _ = parse_file(path)
    return find_function(tree, mutant.mutant_def_name, mutant.class_name)


def _field_items(node: ast.AST):
    for name in node._fields:
        if name in {"ctx", "type_comment", "decorator_list", "name"}:
            continue
        yield name, getattr(node, name, None)


def changed_nodes(orig: ast.AST, mut: ast.AST, parents: tuple = ()):
    """Yield ``(orig_node, mutant_node, orig_parents)`` for each smallest difference."""
    if type(orig) is not type(mut):
        yield orig, mut, parents
        return
    if not isinstance(orig, ast.AST):
        if orig != mut:
            yield orig, mut, parents
        return
    for _, a in _field_items(orig):
        b = getattr(mut, _, None)
        if isinstance(a, list) and isinstance(b, list):
            if len(a) != len(b):
                yield orig, mut, parents
                continue
            for x, y in zip(a, b):
                yield from changed_nodes(x, y, parents + (orig,))
        elif isinstance(a, ast.AST) or isinstance(b, ast.AST):
            yield from changed_nodes(a, b, parents + (orig,))
        elif a != b:
            yield orig, mut, parents


def _line_of(node, parents) -> int | None:
    for candidate in (node, *reversed(parents)):
        if isinstance(candidate, ast.AST) and hasattr(candidate, "lineno"):
            return candidate.lineno
    return None


def _call_name(call: ast.Call) -> tuple[str | None, str | None]:
    func = call.func
    if isinstance(func, ast.Name):
        return None, func.id
    if isinstance(func, ast.Attribute):
        owner = func.value.id if isinstance(func.value, ast.Name) else None
        return owner, func.attr
    return None, None


def _is_cosmetic_context(node: ast.AST, parents: tuple) -> bool:
    # Only direct message text qualifies. A nested call or a key inside an
    # f-string can change which code runs or raise an exception.
    if parents and isinstance(parents[-1], ast.JoinedStr):
        node, parents = parents[-1], parents[:-1]
    if not parents:
        return False
    parent = parents[-1]
    if isinstance(parent, ast.Expr) and len(parents) >= 2:
        fn = parents[-2]
        return (isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                and fn.body[0] is parent and isinstance(node, ast.Constant))
    if not isinstance(parent, ast.Call) or not parent.args or parent.args[0] is not node:
        return False
    owner, name = _call_name(parent)
    if isinstance(parent.func, ast.Name) and name in _COSMETIC_CALLS:
        return True
    if owner in _COSMETIC_OWNERS and name in {"debug", "info", "warning", "warn", "error", "exception", "critical", "exit"}:
        return True
    return len(parents) >= 2 and isinstance(parents[-2], ast.Raise) and parents[-2].exc is parent


def cosmetic_reason(orig_fn: FunctionNode, mut_fn: FunctionNode) -> str | None:
    """Why a mutant cannot change behavior, if a simple rule can tell.

    Only string-for-string changes inside messages (print, exit, logging,
    warnings, raise) and docstrings count. Removing such an argument is not
    cosmetic: ``sys.exit()`` and ``sys.exit("msg")`` exit with different codes.
    """
    diffs = list(changed_nodes(orig_fn, mut_fn))
    if not diffs:
        return "identical to the original"
    for orig, mut, parents in diffs:
        both_str = (
            isinstance(orig, ast.Constant) and isinstance(mut, ast.Constant)
            and isinstance(orig.value, str) and isinstance(mut.value, str)
        )
        if not both_str or not _is_cosmetic_context(orig, parents):
            return None
    return "only changes the text of a message or docstring"


def first_changed_line(orig_fn: FunctionNode, mut_fn: FunctionNode | None) -> int:
    if mut_fn is None:
        return orig_fn.lineno
    for orig, _, parents in changed_nodes(orig_fn, mut_fn):
        line = _line_of(orig, parents)
        if line:
            return line
    return orig_fn.lineno


def enrich(cfg: Config, mutant: Mutant, with_tests: bool = True) -> Mutant:
    """Fill in source file, diff, absolute line and covering tests."""
    mutant.source_file = mutation.module_to_path(cfg, mutant.module)
    mutant.diff = mutation.show(cfg, mutant.name)
    orig_fn, _ = original_function(cfg, mutant)
    mutant.line = first_changed_line(orig_fn, mutant_function(cfg, mutant))
    if with_tests:
        mutant.covering_tests = mutation.tests_for(cfg, mutant.name)
    return mutant


def function_context(cfg: Config, mutant: Mutant) -> str:
    """The original function with real line numbers."""
    node, lines = original_function(cfg, mutant)
    return numbered(lines, node_start(node), node.end_lineno)


# --- test files -----------------------------------------------------------


@dataclass
class ClassInfo:
    name: str
    methods: list[str]
    setup: str  # setUp / fixture source, may be empty


def header_of_test_file(test_source: str) -> str:
    """Imports and module-level setup that come before the first test."""
    tree = ast.parse(test_source)
    lines = test_source.splitlines()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            return "\n".join(lines[: node_start(node) - 1]).rstrip()
    return test_source.rstrip()


def describe_test_classes(test_source: str, setup_lines: int = 25) -> list[ClassInfo]:
    tree = ast.parse(test_source)
    lines = test_source.splitlines()
    out = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        setup = ""
        for n in node.body:
            if isinstance(n, ast.FunctionDef) and n.name in {"setUp", "setup_method", "setUpClass"}:
                body = lines[node_start(n) - 1 : n.end_lineno]
                if len(body) > setup_lines:
                    body = body[:setup_lines] + ["        # ... (truncated)"]
                setup = "\n".join(body)
        out.append(ClassInfo(node.name, methods, setup))
    return out


def module_level_tests(test_source: str) -> list[str]:
    tree = ast.parse(test_source)
    return [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")]


def _is_fixture(node: ast.AST) -> bool:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Name) and target.id == "fixture":
            return True
        if isinstance(target, ast.Attribute) and target.attr == "fixture":
            return True
    return False


def extract_fixtures(cfg: Config, test_source: str, max_lines: int = 45) -> str:
    """Pytest fixtures from the target test file and nearby conftest.py files."""
    sources: list[tuple[str, str]] = []
    if cfg.test_file:
        test_path = cfg.test_path.resolve()
        root = cfg.root.resolve()
        # Walk from test_file's directory up to repo root for conftest.py files.
        cur = test_path.parent
        conftests: list[Path] = []
        while True:
            cand = cur / "conftest.py"
            if cand.exists() and cand.resolve() != test_path:
                conftests.append(cand)
            if cur == root or root not in cur.parents:
                break
            cur = cur.parent
        for cand in reversed(conftests):
            sources.append((str(cand.relative_to(root)), cand.read_text()))
        sources.append((cfg.test_file, test_source))

    blocks: list[str] = []
    used_lines = 0
    for label, src in sources:
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        lines = src.splitlines()
        file_blocks = []
        for node in tree.body:
            if _is_fixture(node):
                body = lines[node_start(node) - 1 : node.end_lineno]
                if len(body) > 15:
                    body = body[:15] + ["    # ... (truncated)"]
                if used_lines + len(body) > max_lines:
                    break
                file_blocks.append("\n".join(body))
                used_lines += len(body)
        if file_blocks:
            blocks.append(f"# From {label}\n" + "\n\n".join(file_blocks))
    return "\n\n".join(blocks)


def extract_tests(
    test_source: str,
    node_ids: list[str],
    limit: int = 3,
    max_lines: int = 40,
    *,
    root: Path | None = None,
) -> list[str]:
    """Source of up to ``limit`` tests named by pytest node ids, shortest first.

    When ``root`` is given, reads each node ID's actual test file so covering tests
    from other test modules are included too.
    """
    default_tree = ast.parse(test_source) if test_source else None
    default_lines = test_source.splitlines() if test_source else []
    found = []
    for node_id in node_ids:
        raw_parts = node_id.split("::")
        file_part = raw_parts[0]
        parts = [re.sub(r"\[.*\]$", "", p) for p in raw_parts[1:]]
        if not parts:
            continue
        cls_name, fn_name = (parts[0], parts[-1]) if len(parts) > 1 else (None, parts[0])
        tree, lines = default_tree, default_lines
        if root is not None and file_part:
            cand = root / file_part
            if cand.exists() and cand.is_file():
                try:
                    tree, lines = parse_file(cand)
                except SyntaxError:
                    continue
        if tree is None:
            continue
        fn = find_function(tree, fn_name, cls_name)
        if fn is None:
            continue
        body = lines[node_start(fn) - 1 : fn.end_lineno]
        if len(body) <= max_lines:
            found.append((len(body), node_id, "\n".join(body)))
    found.sort()
    seen, out = set(), []
    for _, node_id, body in found:
        if body not in seen:
            seen.add(body)
            out.append(f"# {node_id}\n{body}")
        if len(out) >= limit:
            break
    return out


def extract_test_node(root: Path, node_id: str) -> tuple[str, str, str | None]:
    """Extract ``(test_code, file_rel, class_name)`` for an existing pytest node ID."""
    raw_parts = node_id.split("::")
    if len(raw_parts) < 2:
        raise ValueError(f"Expected pytest node ID like tests/test_x.py::test_fn, got {node_id!r}")
    file_rel = raw_parts[0]
    parts = [re.sub(r"\[.*\]$", "", p) for p in raw_parts[1:]]
    cls_name, fn_name = (parts[0], parts[-1]) if len(parts) > 1 else (None, parts[0])
    path = root / file_rel
    if not path.exists():
        raise FileNotFoundError(f"Test file not found: {file_rel}")
    tree, lines = parse_file(path)
    fn = find_function(tree, fn_name, cls_name)
    if fn is None:
        raise LookupError(f"Test {node_id!r} not found in {file_rel}")
    code = "\n".join(lines[node_start(fn) - 1 : fn.end_lineno]) + "\n"
    return code, file_rel, cls_name


# --- diff mode -------------------------------------------------------------

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def changed_lines(cfg: Config, base_ref: str) -> dict[str, set[int]]:
    """Lines of each source file that differ from the merge base with ``base_ref``.

    Compares against the working tree, so uncommitted edits count too.
    """
    merge_base = subprocess.run(
        ["git", "merge-base", base_ref, "HEAD"], cwd=cfg.root, capture_output=True, text=True, check=True
    ).stdout.strip()
    diff = subprocess.run(
        ["git", "diff", "-U0", merge_base, "--", *cfg.source_paths],
        cwd=cfg.root, capture_output=True, text=True, check=True,
    ).stdout
    out: dict[str, set[int]] = {}
    current = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip()
            current = None if path == "/dev/null" else path.removeprefix("b/")
            if current:
                out.setdefault(current, set())
        elif current and (m := _HUNK_RE.match(line)):
            start, count = int(m[1]), int(m[2]) if m[2] is not None else 1
            # A pure deletion (count 0) still changes the code around ``start``.
            out[current].update(range(start, start + max(count, 1)))
    return out


def functions_touching(source: str, lines: set[int]) -> set[str]:
    """Qualified names (``func`` or ``Class.method``) of defs that contain any of ``lines``."""
    tree = ast.parse(source)
    hits = set()

    def check(node, qualname):
        if any(node_start(node) <= ln <= node.end_lineno for ln in lines):
            hits.add(qualname)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            check(node, node.name)
        elif isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    check(child, f"{node.name}.{child.name}")
    return hits


def changed_functions(cfg: Config, base_ref: str) -> dict[str, set[str]]:
    """``{source_file: {qualname, ...}}`` for every def the branch changed."""
    out = {}
    for path, lines in changed_lines(cfg, base_ref).items():
        full = cfg.root / path
        if full.exists() and path.endswith(".py"):
            names = functions_touching(full.read_text(), lines)
            if names:
                out[path] = names
    return out


def guess_module(source_file: str, source_paths: list[str] | None = None) -> str:
    """The module name mutmut gives a source file (strips ``src/``, ``source/``, or parent layout roots)."""
    rel = source_file.removesuffix(".py").removesuffix("/__init__")
    for prefix in ("src/", "source/"):
        if rel.startswith(prefix):
            rel = rel.removeprefix(prefix)
            return rel.replace("/", ".")
    for sp in source_paths or ():
        sp_clean = sp.rstrip("/")
        if not sp_clean.endswith(".py") and "/" in sp_clean:
            parent = sp_clean.rsplit("/", 1)[0] + "/"
            if rel.startswith(parent):
                rel = rel.removeprefix(parent)
                break
    return rel.replace("/", ".")


def read(path: Path) -> str:
    return path.read_text() if path.exists() else ""
