"""Add a generated test to a test file, using ``ast`` to find where it goes."""

from __future__ import annotations

import ast
import textwrap


class EditError(ValueError):
    pass


def parse_test_function(code: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    """The generated code must be exactly one ``def test_...`` (decorators allowed)."""
    try:
        tree = ast.parse(textwrap.dedent(code))
    except SyntaxError as e:
        raise EditError(f"The test does not parse: {e.msg} (line {e.lineno})") from None
    defs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if len(tree.body) != 1 or len(defs) != 1:
        raise EditError("Send exactly one test function: no imports, classes or other code around it.")
    fn = defs[0]
    if not fn.name.startswith("test"):
        raise EditError(f"The function name must start with 'test', got {fn.name!r}.")
    return fn


def _class_node(tree: ast.Module, class_name: str) -> ast.ClassDef:
    cls = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name), None)
    if cls is None:
        names = [n.name for n in tree.body if isinstance(n, ast.ClassDef)]
        raise EditError(f"No class {class_name!r} in the test file. Existing classes: {', '.join(names) or 'none'}.")
    return cls


def _body_indent(cls: ast.ClassDef) -> int:
    return cls.body[0].col_offset if cls.body else cls.col_offset + 4


def insert_test(source: str, test_code: str, class_name: str | None) -> tuple[str, str]:
    """Return ``(new_source, pytest_node_suffix)``.

    With ``class_name`` the test becomes a method at the end of that class;
    without one it becomes a module-level function at the end of the file.
    """
    fn = parse_test_function(test_code)
    tree = ast.parse(source)
    lines = source.splitlines()
    code = textwrap.dedent(test_code).strip("\n")

    if class_name:
        cls = _class_node(tree, class_name)
        existing = {n.name for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        if fn.name in existing:
            raise EditError(f"{class_name} already has a method named {fn.name}; pick a new name.")
        args = fn.args.posonlyargs + fn.args.args
        if not args or args[0].arg != "self":
            raise EditError("A test method inside a class must take self as its first argument.")
        block = textwrap.indent(code, " " * _body_indent(cls))
        at = cls.end_lineno
        new_lines = lines[:at] + ["", block] + lines[at:]
        node = f"{class_name}::{fn.name}"
    else:
        existing = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        if fn.name in existing:
            raise EditError(f"The test file already has a function named {fn.name}; pick a new name.")
        while lines and not lines[-1].strip():
            lines.pop()
        new_lines = lines + ["", "", code]
        node = fn.name

    new_source = "\n".join(new_lines) + "\n"
    try:
        ast.parse(new_source)
    except SyntaxError as e:  # pragma: no cover - defensive, the parts parsed on their own
        raise EditError(f"The test file does not parse after inserting the test: {e}") from None
    return new_source, node
