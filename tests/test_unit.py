"""Unit tests for the pieces that do not need mutmut or a model."""

from __future__ import annotations

import ast
import subprocess

import pytest

from mutation_agent import edit, lint, mutation, triage
from mutation_agent import source_context as sc
from .conftest import dedent

# --- mutant names ------------------------------------------------------------


@pytest.mark.parametrize(
    "name, module, cls, function, number",
    [
        ("cat_finder.x_get_label__mutmut_3", "cat_finder", None, "get_label", 3),
        ("cat_finder.xǁTimestampedStreamǁwrite__mutmut_12", "cat_finder", "TimestampedStream", "write", 12),
        ("cat_finder.xǁTimestampedStreamǁ__init____mutmut_2", "cat_finder", "TimestampedStream", "__init__", 2),
        ("pkg.x_tools.x_run__mutmut_1", "pkg.x_tools", None, "run", 1),
    ],
)
def test_parse_name(name, module, cls, function, number):
    m = mutation.parse_name(name, "survived")
    assert (m.module, m.class_name, m.function, m.number) == (module, cls, function, number)
    assert m.mutant_def_name == name[len(module) + 1:]
    assert m.mangled_function == name.rsplit("__mutmut_", 1)[0]


def test_parse_name_rejects_other_strings():
    with pytest.raises(ValueError):
        mutation.parse_name("not a mutant")


def test_function_pattern():
    assert mutation.function_pattern("m", "f") == "m.x_f__mutmut_*"
    assert mutation.function_pattern("m", "C.f") == "m.xǁCǁf__mutmut_*"


def test_parse_results():
    text = "    a.x_f__mutmut_1: survived\n    a.x_f__mutmut_2: no tests\n\nnoise line\n"
    assert mutation.parse_results(text) == {"a.x_f__mutmut_1": "survived", "a.x_f__mutmut_2": "no tests"}


def test_mutation_score():
    assert mutation.mutation_score({"total": 10, "killed": 6, "timeout": 1, "skipped": 0}) == pytest.approx(0.6)
    assert mutation.mutation_score({"total": 0}) is None


# --- cosmetic rule -----------------------------------------------------------


def _fn(src: str):
    return ast.parse(dedent(src)).body[0]


@pytest.mark.parametrize(
    "orig, mut, cosmetic",
    [
        ('def f():\n    print("a")', 'def f():\n    print("XXaXX")', True),
        ('def f(x):\n    sys.exit(f"bad {x}")', 'def f(x):\n    sys.exit(f"BAD {x}")', True),
        ('def f():\n    raise ValueError("no")', 'def f():\n    raise ValueError("XXnoXX")', True),
        ('def f():\n    logger.info("a")', 'def f():\n    logger.info("A")', True),
        ('def f():\n    """Doc."""\n    return 1', 'def f():\n    """XXDoc.XX"""\n    return 1', True),
        # Removing the message changes the exit code: not cosmetic.
        ('def f():\n    exit("no")', "def f():\n    exit()", False),
        ('def f(x):\n    return x >= 18', "def f(x):\n    return x > 18", False),
        ('def f():\n    return "a"', 'def f():\n    return "XXaXX"', False),
        ('def f():\n    d = {"k": 1}', 'def f():\n    d = {"XXkXX": 1}', False),
    ],
)
def test_cosmetic_reason(orig, mut, cosmetic):
    assert (sc.cosmetic_reason(_fn(orig), _fn(mut)) is not None) is cosmetic


def test_first_changed_line_points_into_the_original():
    orig = _fn("def f(x):\n    y = 1\n    return x >= 18")
    mut = _fn("def f(x):\n    y = 1\n    return x > 18")
    assert sc.first_changed_line(orig, mut) == 3


# --- test file helpers -------------------------------------------------------

TEST_FILE = dedent('''
    import unittest
    from unittest.mock import patch

    MOCKED = 1


    class TestA(unittest.TestCase):
        def setUp(self):
            self.x = 1

        def test_one(self):
            self.assertEqual(self.x, 1)


    class TestB(unittest.TestCase):
        def test_two(self):
            self.assertTrue(True)


    def test_module_level():
        assert True
''')


def test_header_classes_and_extract():
    assert sc.header_of_test_file(TEST_FILE).endswith("MOCKED = 1")
    classes = sc.describe_test_classes(TEST_FILE)
    assert [c.name for c in classes] == ["TestA", "TestB"]
    assert "self.x = 1" in classes[0].setup
    assert sc.module_level_tests(TEST_FILE) == ["test_module_level"]
    found = sc.extract_tests(TEST_FILE, ["t.py::TestB::test_two", "t.py::test_module_level", "t.py::Nope::x"])
    assert len(found) == 2 and any("test_two" in f for f in found)


def test_functions_touching():
    src = dedent('''
        def a():
            return 1

        class C:
            @staticmethod
            def m():
                return 2

        def b():
            return 3
    ''')
    assert sc.functions_touching(src, {2}) == {"a"}
    assert sc.functions_touching(src, {5}) == {"C.m"}  # the decorator line counts
    assert sc.functions_touching(src, {4, 10}) == {"b"}


def test_changed_functions_against_a_base(toy_config, toy_project):
    path = toy_project / "toy.py"
    path.write_text(path.read_text().replace("items[0]", "items[-1]"))
    assert sc.changed_functions(toy_config, "main") == {"toy.py": {"first_item"}}
    assert sc.guess_module("src/pkg/mod.py") == "pkg.mod"


# --- inserting tests ---------------------------------------------------------


def test_insert_into_class_keeps_the_file_valid():
    code = "def test_new(self):\n    self.assertEqual(2, 2)\n"
    new, node = edit.insert_test(TEST_FILE, code, "TestA")
    assert node == "TestA::test_new"
    tree = ast.parse(new)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "TestA")
    assert [n.name for n in cls.body][-1] == "test_new"
    assert "class TestB" in new


def test_insert_accepts_indented_code_and_module_level():
    new, node = edit.insert_test(TEST_FILE, "    def test_x():\n        assert 1\n", None)
    assert node == "test_x"
    assert new.rstrip().endswith("assert 1")
    ast.parse(new)


@pytest.mark.parametrize(
    "code, cls, message",
    [
        ("def test_one(self):\n    pass", "TestA", "already has"),
        ("def test_new():\n    pass", "TestA", "self"),
        ("import os\ndef test_new(self):\n    pass", "TestA", "exactly one"),
        ("def helper(self):\n    pass", "TestA", "start with 'test'"),
        ("def test_new(self):\n    if True\n", "TestA", "does not parse"),
        ("def test_new(self):\n    pass", "TestMissing", "Existing classes: TestA, TestB"),
    ],
)
def test_insert_rejects(code, cls, message):
    with pytest.raises(edit.EditError, match=message):
        edit.insert_test(TEST_FILE, code, cls)


# --- lint ---------------------------------------------------------------------


def _lint(code, function="get_label", cls=None, max_lines=60):
    return lint.lint_test(dedent(code), function, cls, max_lines)


def test_lint_accepts_a_good_test():
    assert _lint('''
        def test_len(self):
            self.assertEqual(get_label(["a"], 1), "unknown")
    ''') == []


def test_lint_rules():
    assert "no assertion" in _lint("def test_a(self):\n    get_label([], 0)\n")[0]
    assert "never refers" in _lint("def test_a(self):\n    self.assertTrue(other())\n")[0]
    patched = _lint('''
        @patch("cat_finder.get_label")
        def test_a(self, m):
            self.assertEqual(get_label([], 0), 1)
    ''')
    assert any("patches cat_finder.get_label" in p for p in patched)
    crash = _lint('''
        def test_a(self):
            with self.assertRaises(IndexError):
                get_label([], 0)
    ''')
    assert any("lock in a crash" in p for p in crash)
    printed = _lint('''
        @patch("builtins.print")
        def test_a(self, mock_print):
            get_label([], 0)
            mock_print.assert_called_once()
    ''')
    assert any("printed output" in p for p in printed)
    source = _lint('''
        def test_a(self):
            import inspect
            self.assertIn("x", inspect.getsource(get_label))
    ''')
    assert any("inspect source" in p for p in source)
    long_test = "def test_a(self):\n" + "    x = get_label([], 0)\n" * 70 + "    self.assertTrue(x)\n"
    assert any("limit is 60" in p for p in lint.lint_test(long_test, "get_label", None, 60))


def test_lint_methods_accept_the_class_name():
    code = "def test_a(self):\n    s = Stream(1)\n    self.assertTrue(s)\n"
    assert lint.lint_test(code, "__init__", "Stream") == []


def test_lint_allows_value_errors_that_are_contracts():
    code = "def test_a(self):\n    with self.assertRaises(ValueError):\n        parse('x')\n"
    assert lint.lint_test(code, "parse", None) == []


def test_lint_does_not_falsely_reject_fingerprint_or_dependency_patch():
    # Word containing 'print' as substring must not be flagged as print-only assertion.
    fp = "def test_fp():\n    assert fingerprint('abc') == 'xyz'\n"
    assert lint.lint_test(fp, "fingerprint", None) == []
    # capsys.readouterr IS print/stdout-only.
    cap = "def test_cap(capsys):\n    greet('a')\n    assert 'a' in capsys.readouterr().out\n"
    assert any("printed output" in p for p in lint.lint_test(cap, "greet", None))
    # Patching requests.get when testing Client.get must not be flagged as self-patch.
    method_code = dedent('''
        @patch("requests.get")
        def test_client_get(mock_get):
            mock_get.return_value = 200
            assert Client().get("/") == 200
    ''')
    assert lint.lint_test(method_code, "get", "Client", module="pkg.client") == []
    # Patching Client.get itself IS flagged.
    self_patch = dedent('''
        @patch("pkg.client.Client.get")
        def test_client_get(mock_get):
            assert Client().get("/") == 200
    ''')
    assert any("patches pkg.client.Client.get" in p for p in lint.lint_test(self_patch, "get", "Client", module="pkg.client"))
    # Patching subprocess.run when testing module function pkg.runner.run is allowed.
    fn_code = dedent('''
        @patch("subprocess.run")
        def test_run(mock_run):
            mock_run.return_value = 0
            assert run() == 0
    ''')
    assert lint.lint_test(fn_code, "run", None, module="pkg.runner") == []
    # allow_crash_errors lets repos opt in to TypeError contracts.
    type_err = "def test_bad_type():\n    with pytest.raises(TypeError):\n        parse(123)\n"
    assert any("lock in a crash" in p for p in lint.lint_test(type_err, "parse", None))
    assert lint.lint_test(type_err, "parse", None, allow_crash_errors={"TypeError"}) == []


def test_find_function_disambiguates_property_setter():
    src = dedent('''
        class Box:
            @property
            def value(self):
                return self._v

            @value.setter
            def value(self, v):
                self._v = v + 1
    ''')
    mut_src = "def value(self, v):\n    self._v = v - 1\n"
    tree = ast.parse(src)
    mut_fn = ast.parse(mut_src).body[0]
    found = sc.find_function(tree, "value", "Box", mut_fn=mut_fn)
    assert found is not None and found.lineno == 7


def test_extract_tests_and_fixtures_across_files(tmp_path):
    (tmp_path / "conftest.py").write_text(dedent('''
        import pytest

        @pytest.fixture
        def shared_client():
            return "client"
    '''))
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_a.py").write_text("def test_a():\n    assert True\n")
    (tests_dir / "test_b.py").write_text(dedent('''
        import pytest

        @pytest.fixture
        def local_data():
            return [1, 2]

        def test_in_other_file():
            assert 1 == 1
    '''))
    from mutation_agent.config import Config
    cfg = Config(root=tmp_path, source_paths=["pkg.py"], test_file="tests/test_a.py")
    fixtures = sc.extract_fixtures(cfg, (tests_dir / "test_a.py").read_text())
    assert "def shared_client" in fixtures
    extracted = sc.extract_tests(
        (tests_dir / "test_a.py").read_text(),
        ["tests/test_b.py::test_in_other_file"],
        root=tmp_path,
    )
    assert len(extracted) == 1 and "test_in_other_file" in extracted[0]


def test_guess_module_handles_source_and_custom_roots():
    assert sc.guess_module("src/pkg/mod.py") == "pkg.mod"
    assert sc.guess_module("source/pkg/mod.py") == "pkg.mod"
    assert sc.guess_module("lib/pkg/mod.py", ["lib/pkg"]) == "pkg.mod"


def test_triage_cache_survives_unrelated_test_header_edit(toy_config, fake_llm):
    from mutation_agent.runlog import RunLog

    cfg = toy_config
    m = mutation.parse_name("toy.x_is_adult__mutmut_1", "survived")
    m.source_file = "toy.py"
    m.diff = "-    if age >= 18:\n+    if age > 18:"
    answer = dict.fromkeys(triage.SCHEMA["properties"], "")
    answer.update(better="original", verdict="write_test", ignore_kind="n/a", reason="boundary")
    llm = fake_llm(answers=[answer])
    log = RunLog(cfg.cache_dir)
    first = triage.triage_all(cfg, llm, [m], log)
    assert first[0].source == "llm"
    # Add an unrelated import at the top of the test file; cache should still hit.
    cfg.test_path.write_text("import json\n" + cfg.test_path.read_text())
    second = triage.triage_all(cfg, llm, [m], log)
    assert second[0].source == "cache" and len(llm.structured_calls) == 1


def test_diff_base_with_pr_fails_fast(toy_config):
    from mutation_agent import pipeline

    with pytest.raises(SystemExit, match="--diff-base"):
        pipeline.run(toy_config, pipeline.Options(diff_base="main", pr="each"), None)


def test_workspace_and_packaged_skill_match():
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    workspace = repo / ".agents" / "skills" / "mutation-hardening" / "SKILL.md"
    packaged = repo / "src" / "mutation_agent" / "skills" / "mutation-hardening" / "SKILL.md"
    assert workspace.read_text() == packaged.read_text()


def test_git_available():
    assert subprocess.run(["git", "--version"], capture_output=True).returncode == 0


# --- triage verdict consistency ----------------------------------------------


@pytest.mark.parametrize(
    "verdict, better, kind, expected",
    [
        # The model says the mutant breaks things but files a bug question: it needs a test.
        ("report_bug", "original", "n/a", ("write_test", "n/a")),
        # The model says the mutant is safer but wants a test: that test would lock in the bug.
        ("write_test", "mutant", "n/a", ("report_bug", "n/a")),
        ("write_test", "same", "n/a", ("ignore", "equivalent")),
        ("ignore", "same", "n/a", ("ignore", "equivalent")),
        ("ignore", "original", "not_worth_testing", ("ignore", "not_worth_testing")),
        ("report_bug", "mutant", "n/a", ("report_bug", "n/a")),
        ("write_test", "original", "n/a", ("write_test", "n/a")),
    ],
)
def test_consistent_verdict(verdict, better, kind, expected):
    assert triage.consistent_verdict({"verdict": verdict, "better": better, "ignore_kind": kind}) == expected


def test_from_answer_records_the_model_verdict_when_overridden():
    m = mutation.parse_name("a.x_f__mutmut_1", "survived")
    r = triage._from_answer(m, {"verdict": "report_bug", "better": "original", "ignore_kind": "n/a",
                                "reason": "x"}, "llm")
    assert r.verdict == "write_test" and r.extra["model_verdict"] == "report_bug"


def test_schema_asks_for_behaviors_before_the_verdict():
    order = list(triage.SCHEMA["properties"])
    assert order.index("better") < order.index("verdict")
    assert order.index("original_behavior") < order.index("better")


def test_rule_keeps_first_call_arguments_and_nested_expressions():
    for expression in ['save("bucket")', 'logger.info(load("key"))', 'raise ValueError(data["key"])']:
        src = "def f():\n    " + expression
        changed = src.replace("bucket", "other").replace("key", "other")
        assert sc.cosmetic_reason(_fn(src), _fn(changed)) is None


def test_better_mutant_is_never_ignored():
    assert triage.consistent_verdict({"verdict": "ignore", "better": "mutant"}) == ("report_bug", "n/a")


def test_stats_without_gh(toy_config, monkeypatch):
    from mutation_agent import reporting
    monkeypatch.setattr(reporting.shutil, "which", lambda _: None)
    assert "local history" in reporting.stats_report(toy_config)


def test_test_process_environment(monkeypatch):
    from mutation_agent.config import subprocess_env
    for name in (
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "MUTANT_UNDER_TEST",
    ):
        monkeypatch.setenv(name, "private")
        assert name not in subprocess_env()


def test_openai_adapter_sends_strict_schema_and_preserves_tool_calls(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    import openai

    from mutation_agent import generator
    from mutation_agent.llm import OpenAILLM

    sdk = MagicMock()
    monkeypatch.setattr(openai, "OpenAI", lambda **kwargs: sdk)
    client = OpenAILLM()
    client.check_models("example", "example")
    sdk.models.retrieve.assert_called_once_with("example")

    def response(**message):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(**message))],
            usage=SimpleNamespace(prompt_tokens=8, completion_tokens=3),
        )

    create = sdk.chat.completions.create
    function = SimpleNamespace(name="give_up", arguments='{"reason":"equivalent"}')
    create.side_effect = [
        response(content='{"verdict":"ignore"}'),
        response(content=None, tool_calls=[SimpleNamespace(id="one", function=function)]),
        response(content="retry", tool_calls=[]),
    ]
    answer = client.structured(model="example", system="review", user="diff", name="triage", schema=triage.SCHEMA)
    assert answer["verdict"] == "ignore"
    assert create.call_args.kwargs["response_format"]["json_schema"]["strict"] is True
    step = client.tool_step(model="example", messages=[], tools=generator.TOOLS)
    assert create.call_args.kwargs["parallel_tool_calls"] is False
    assert step.calls[0].arguments == {"reason": "equivalent"}
    assert step.message["tool_calls"][0]["id"] == "one"
    retry = client.tool_step(model="example", messages=[], tools=generator.TOOLS)
    assert "tool_calls" not in retry.message
    assert client.usage.to_dict()["example"] == {"calls": 3, "input_tokens": 24, "output_tokens": 9}


def test_quota_failure_stops_pending_requests(toy_config, fake_llm, monkeypatch):
    from mutation_agent.runlog import RunLog

    class QuotaError(Exception):
        status_code = 429

    def no_credit(prompt):
        raise QuotaError("no credits remaining")

    cfg = toy_config
    cfg.triage_workers = 1
    mutants = [mutation.parse_name(f"toy.x_is_adult__mutmut_{i}") for i in range(10)]
    monkeypatch.setattr(triage, "rule_triage", lambda *a: None)
    monkeypatch.setattr(triage, "build_prompt", lambda *a: "prompt")
    llm = fake_llm(answers=[no_credit] * len(mutants))
    with pytest.raises(SystemExit, match="no credits remaining"):
        triage.triage_all(cfg, llm, mutants, RunLog(cfg.cache_dir))
    assert len(llm.structured_calls) == 1
