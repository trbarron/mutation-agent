"""Static quality checks for a generated test, run before the test is executed.

Each rule targets a failure pattern seen in earlier runs: tests that lock in a
crash, mock away the code under test, check source text, assert on log output,
or grow into 80-line integration harnesses. Rule messages are written for the
LLM, which gets them back as feedback.
"""

from __future__ import annotations

import ast

from .edit import EditError, parse_test_function

# Builtin exceptions that mean "the code crashed". A test that expects one of
# these is usually pinning a bug, not a contract.
CRASH_ERRORS = {
    "IndexError", "KeyError", "TypeError", "AttributeError", "ZeroDivisionError",
    "UnboundLocalError", "NameError", "RecursionError", "AssertionError",
}

_ASSERT_PREFIXES = ("assert", "fail")


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    return ""


def _is_assertion(node: ast.AST) -> bool:
    if isinstance(node, ast.Assert):
        return True
    if isinstance(node, ast.Call):
        name = _dotted(node.func)
        last = name.rsplit(".", 1)[-1]
        if last.startswith(_ASSERT_PREFIXES) or name in {"pytest.raises", "pytest.fail"}:
            return True
    return False


def _patch_targets(fn: ast.AST) -> list[str]:
    """Strings that name what a test patches: patch("a.b"), patch.object(a, "b")."""
    targets = []
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        name = _dotted(node.func)
        if name.endswith("patch") and node.args and isinstance(node.args[0], ast.Constant):
            targets.append(str(node.args[0].value))
        elif name.endswith("patch.object") and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
            targets.append(f"{_dotted(node.args[0])}.{node.args[1].value}")
    return targets


def _names_used(fn: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return names


def _expected_exceptions(fn: ast.AST) -> set[str]:
    out = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name.rsplit(".", 1)[-1] in {"assertRaises", "assertRaisesRegex", "raises"} and node.args:
                exc = node.args[0]
                elts = exc.elts if isinstance(exc, ast.Tuple) else [exc]
                out.update(_dotted(e).rsplit(".", 1)[-1] for e in elts)
    return out


def _is_print_name(name: str) -> bool:
    """True for identifiers that refer to print/stdout capture, not words like fingerprint."""
    lower = name.lower()
    if lower in {"print", "capsys", "capfd", "capsysbinary", "capfdbinary", "readouterr"}:
        return True
    parts = [p for p in lower.split("_") if p]
    return "print" in parts


def _assertion_checks_print(node: ast.AST) -> bool:
    return any(_is_print_name(name) for name in _names_used(node))


def _patches_target(target: str, function: str, class_name: str | None, module: str | None) -> bool:
    """True when ``target`` patches the mutated function/method itself, not an unrelated dependency."""
    if class_name:
        return target == f"{class_name}.{function}" or target.endswith(f".{class_name}.{function}")
    if module:
        short_mod = module.rsplit(".", 1)[-1]
        return (
            target == function
            or target == f"{module}.{function}"
            or target.endswith(f".{short_mod}.{function}")
            or target == f"{short_mod}.{function}"
        )
    return target.rsplit(".", 1)[-1] == function


def lint_test(
    code: str,
    function: str,
    class_name: str | None,
    max_lines: int = 60,
    *,
    module: str | None = None,
    allow_crash_errors: set[str] | None = None,
) -> list[str]:
    """Problems with a generated test, or an empty list if it may be run.

    ``function`` and ``class_name`` name the code the mutant changed.
    """
    try:
        fn = parse_test_function(code)
    except EditError as e:
        return [str(e)]

    problems = []
    body_lines = [line for line in code.splitlines() if line.strip()]
    if len(body_lines) > max_lines:
        problems.append(
            f"The test is {len(body_lines)} lines; the limit is {max_lines}. Test the changed function "
            "directly with small inputs instead of setting up the whole program."
        )

    if not any(_is_assertion(node) for node in ast.walk(fn)):
        problems.append("The test has no assertion. Assert on a return value, a stored value or a mock call.")

    used = _names_used(fn)
    targets = {function}
    if class_name:
        targets.add(class_name)
    if not used & targets:
        what = f"{class_name}.{function}" if class_name else function
        problems.append(f"The test never refers to {what}, the code the mutant changed. Call it directly.")

    for target in _patch_targets(fn):
        if _patches_target(target, function, class_name, module):
            problems.append(
                f"The test patches {target}, the code under test. Patch its dependencies, not the function itself."
            )

    if "inspect" in used and {"getsource", "getsourcelines"} & used:
        problems.append("Do not inspect source code. Test behavior by calling the code.")

    disallowed = CRASH_ERRORS - set(allow_crash_errors or ())
    crashes = _expected_exceptions(fn) & disallowed
    if crashes:
        problems.append(
            f"The test expects {', '.join(sorted(crashes))}, which means the original code crashes on this input. "
            "Do not lock in a crash. If the original really crashes here, call report_bug instead."
        )

    assertions = [node for node in ast.walk(fn) if _is_assertion(node)]
    if assertions and all(_assertion_checks_print(node) for node in assertions):
        problems.append("Every assertion checks printed output. Assert on return values or side effects instead.")

    return problems
