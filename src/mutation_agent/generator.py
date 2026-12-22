"""Write a test that kills one mutant, as a tool-using loop.

The model gets three tools. ``try_test`` runs the candidate against every gate
in ``verify.check_candidate`` and returns exactly what failed, so each new attempt is
made with the real test output in the conversation. ``report_bug`` and
``give_up`` let the model stop for a reason. The first version instead sent a
fresh prompt to a separate fixer model for each attempt, which lost context.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field

from . import source_context as sc
from . import verify
from .config import Config
from .llm import LLM, tool
from .mutation import Mutant
from .runlog import RunLog
from .triage import TriageResult

TOOLS = [
    tool(
        "try_test",
        "Add one candidate test to the test file and run every check: lint, passes on the original, "
        "fails on the mutant, not flaky, whole file passes. Returns ACCEPTED or the first failed check "
        "with test output. An accepted test ends the task.",
        {
            "test_class": {
                "type": "string",
                "description": "An existing test class to add the method to, or an empty string for a "
                "module-level pytest function.",
            },
            "test_code": {
                "type": "string",
                "description": "One complete test function, decorators included. Nothing else: no "
                "imports outside the function, no class statement.",
            },
            "explanation": {
                "type": "string",
                "description": "One sentence: the input that separates original from mutant, and what is asserted.",
            },
        },
    ),
    tool(
        "report_bug",
        "Stop: the original code looks wrong and the mutant looks right or better (for example the "
        "original crashes on an input the mutant handles). No test will be written; a person is asked.",
        {
            "question": {
                "type": "string",
                "description": "One yes/no question: 'When <input>, <function> does <X>. The mutant does <Y>. Is <X> intended?'",
            },
            "evidence": {"type": "string", "description": "What you saw, such as test output, that shows it."},
        },
    ),
    tool(
        "give_up",
        "Stop without a test: the mutant cannot be told apart from the original by a reasonable unit test.",
        {"reason": {"type": "string"}},
    ),
]

SYSTEM = """You write ONE unit test that kills a mutant: it must PASS on the original code and FAIL \
on the mutant. Assert what the ORIGINAL code does. Work by calling try_test; it runs the real checks \
and tells you what failed. Read the output and adjust until the test is accepted.

Rules (try_test enforces them):
- Exercise the changed function directly with the smallest inputs that separate original from mutant. \
Aim for a boundary value or the exact case the mutant changes.
- Patch the function's dependencies, never the function under test.
- Assert on return values, stored values, raised errors that are part of the contract, or calls to \
mocked dependencies. Not on printed output alone, and never on source text.
- Do not expect IndexError, TypeError, KeyError, AttributeError or similar crashes. If the original \
crashes where the mutant does not, call report_bug.
- Reuse the existing test classes, their setUp fixtures and the module-level setup at the top of the \
test file. Imports placed inside the test function are fine.
- Keep it short. Follow the style of the existing tests.
- Give the test a new, descriptive name."""


@dataclass
class Outcome:
    status: str  # accepted | report_bug | gave_up | rejected | error
    mutant: str
    attempts: int = 0
    test_class: str = ""
    test_code: str = ""
    explanation: str = ""
    node_id: str = ""
    checks: list[str] = field(default_factory=list)
    question: str = ""
    evidence: str = ""
    reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


Approver = Callable[[TriageResult, str, str, verify.Verdict], bool]


def build_prompt(cfg: Config, triaged: TriageResult) -> str:
    mutant = triaged.mutant
    test_source = cfg.test_path.read_text()
    classes = sc.describe_test_classes(test_source)
    class_lines = []
    for c in classes:
        class_lines.append(f"- {c.name}: {', '.join(c.methods[:12])}{' ...' if len(c.methods) > 12 else ''}")
        if c.setup:
            class_lines.append("```python\n" + c.setup + "\n```")
    module_tests = sc.module_level_tests(test_source)
    if module_tests:
        class_lines.append(f"- (module-level functions): {', '.join(module_tests[:12])}")
    examples = sc.extract_tests(test_source, mutant.covering_tests, root=cfg.root)
    fixtures = sc.extract_fixtures(cfg, test_source)
    parts = [
        f"Mutant {mutant.name} ({mutant.status}) at {mutant.source_file}:{mutant.line} in {mutant.qualname}.",
        "",
        "Diff (line numbers count from the def line):",
        "```diff", mutant.diff, "```",
        "",
        f"Original {mutant.qualname} (real line numbers):",
        "```python", sc.function_context(cfg, mutant), "```",
        "",
        "Triage notes:",
        f"- distinguishing input: {triaged.distinguishing_input or '(none given)'}",
        f"- original behavior: {triaged.original_behavior or '?'}",
        f"- mutant behavior: {triaged.mutant_behavior or '?'}",
        f"- plan: {triaged.test_plan or '(none)'}",
        "",
        f"Test file {cfg.test_file}. Top of the file (imports and shared setup):",
        "```python", sc.header_of_test_file(test_source), "```",
        "",
        "Test classes and their fixtures:",
        *(class_lines or ["(none)"]),
    ]
    if fixtures:
        parts += ["", "Available pytest fixtures:", "```python", fixtures, "```"]
    parts += [
        "",
        "Existing tests that run this code (they pass on the mutant, so they miss it):",
    ]
    parts += [f"```python\n{e}\n```" for e in examples] or ["(none)"]
    hints = cfg.hints()
    if hints:
        parts += ["", "Notes about this repository:", hints]
    return "\n".join(parts)


def generate(
    cfg: Config, llm: LLM, triaged: TriageResult, log: RunLog, approve: Approver | None = None,
    related: list[Mutant] | None = None,
) -> Outcome:
    mutant = triaged.mutant
    prompt = build_prompt(cfg, triaged)
    if related:
        changes = []
        for other in related:
            change = " ".join(line for line in other.diff.splitlines()[2:] if line.startswith("+"))
            changes.append(f"{other.line}: {change.strip()}")
        prompt += (
            "\nOther surviving changes to this function (line: replacement):\n" + "\n".join(changes)
            + "\nPrioritize the target. Check related outcomes in the same concise scenario where natural."
        )
    prompt += (f"\nLimit: {cfg.max_test_lines} nonblank lines. Do not inspect mutation state. "
               "If only a contrived mock or an assertion about implementation details distinguishes "
               "the mutant, choose give_up. No commands, network or dependencies on the host environment.")
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
    log.event("generate_start", mutant=mutant.name, model=cfg.generate_model, prompt=prompt)
    attempts = 0
    last: verify.Verdict | None = None

    with verify.FileGuard(cfg.test_path) as guard:
        # Two turns per attempt leaves room for a stray non-tool reply.
        for _ in range(cfg.max_attempts * 2 + 2):
            step = llm.tool_step(model=cfg.generate_model, messages=messages, tools=TOOLS)
            messages.append(step.message)
            if not step.calls:
                messages.append({"role": "user", "content": "Call try_test, report_bug or give_up."})
                continue

            call = step.calls[0]
            # parallel_tool_calls is off, but answer any extra call so the conversation stays valid.
            ignored = [{"role": "tool", "tool_call_id": c.id, "content": "Ignored: one tool call at a time."}
                       for c in step.calls[1:]]
            args = call.arguments
            log.event("tool_call", mutant=mutant.name, tool=call.name, arguments=args)

            if call.name == "report_bug":
                return Outcome("report_bug", mutant.name, attempts, question=args.get("question", ""),
                               evidence=args.get("evidence", ""))
            if call.name == "give_up":
                return Outcome("gave_up", mutant.name, attempts, reason=args.get("reason", ""))
            if call.name != "try_test":
                messages += [{"role": "tool", "tool_call_id": call.id, "content": f"Unknown tool {call.name}."}, *ignored]
                continue

            attempts += 1
            test_class = args.get("test_class", "").strip()
            test_code = args.get("test_code", "")
            last = verify.check_candidate(cfg, mutant, test_class or None, test_code, guard, log_path=log.mutmut_log)
            log.event("verdict", mutant=mutant.name, attempt=attempts, accepted=last.accepted,
                      stage=last.stage, message=last.message[:4000])
            print(f"     attempt {attempts}: {'accepted' if last.accepted else 'rejected at ' + last.stage}")

            if last.accepted:
                outcome = Outcome("accepted", mutant.name, attempts, test_class, test_code,
                                  args.get("explanation", ""), last.node_id, last.checks)
                if approve and not approve(triaged, test_class, test_code, last):
                    outcome.status = "rejected"
                    outcome.reason = "rejected by reviewer"
                else:
                    guard.accept()
                return outcome

            left = cfg.max_attempts - attempts
            feedback = last.feedback() + (f"\n\nAttempts left: {left}." if left else "")
            messages += [{"role": "tool", "tool_call_id": call.id, "content": feedback}, *ignored]
            if left <= 0:
                break

    return Outcome("gave_up", mutant.name, attempts, reason=f"no accepted test after {attempts} attempt(s)",
                   evidence=last.feedback()[:2000] if last else "")
