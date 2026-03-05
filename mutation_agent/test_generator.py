#!/usr/bin/env python3
"""
Generate test code using LLM based on agent_prompt from triage analysis.
"""

import json
import os
from pathlib import Path

from .llm_client import call_llm

LLM_MODEL = "gpt-5-mini"
LLM_TEMPERATURE = 1  # gpt-5-mini only supports temperature=1


def generate_test_code(
    agent_prompt: str,
    test_file_path: Path,
    existing_test_content: str,
    api_key: str,
    source_module: str,
    source_snippet: str = "",
    full_source: str = "",
    mutation_diff: str = "",
) -> dict:
    """
    Generate test code using LLM based on the agent_prompt from triage.

    Args:
        agent_prompt: Detailed prompt from triage analysis
        test_file_path: Path to the test file to modify
        existing_test_content: Current content of the test file
        api_key: OpenAI API key
        source_module: Name of the source module (e.g., "my_module")

    Returns:
        dict with:
            - success: bool
            - test_code: str (the generated test method code)
            - test_class: str (which test class to add it to)
            - test_method_name: str (name of the new test method)
            - explanation: str
            - error: str (if success is False)
    """
    system_prompt = f"""You are an expert Python test engineer. Your job is to write unit tests that kill specific mutants.

**CRITICAL: What "killing a mutant" means:**
A test "kills" a mutant if it:
1. PASSES when run against the ORIGINAL (correct) code
2. FAILS when run against the MUTATED (incorrect) code

Your test should assert the CORRECT behavior (what the original code does), NOT what the mutant does.

**Example:**
- Original code: `return x < 10`
- Mutant code: `return x <= 10`
- To kill this mutant, test with x=10:
  - Assert False (because 10 < 10 is False in original)
  - This passes with original (10 < 10 = False -- PASS)
  - This fails with mutant (10 <= 10 = True -- FAIL) => MUTANT KILLED

Given:
1. A description of what mutation survived
2. The existing test file content
3. Instructions on what test to write

Generate ONLY the new test method code (not the entire class or file).

Output JSON format:
{{
  "test_class": "TestClassName",
  "test_method_name": "test_specific_edge_case",
  "test_code": "    def test_specific_edge_case(self):\\n        ...",
  "explanation": "Brief explanation of what this test verifies"
}}

Requirements:
- Use proper indentation (4 spaces for method body, 8 spaces for method contents)
- Include docstring explaining what the test does
- Use appropriate assertions from unittest (assertEqual, assertTrue, assertFalse, etc.)
- Follow the style of existing tests
- Make the test as minimal as possible - only test the specific mutation
- **DO NOT include:**
  - Class definitions
  - Import statements (all imports are already at the top of the test file)
  - Only the method definition with decorators (if needed)
- **ALWAYS assert the ORIGINAL code's behavior, not the mutant's behavior**
- **ALWAYS use an EXISTING test class from the test file - NEVER create a new class**
- If the agent_prompt suggests a new class, choose the most appropriate existing class instead

**COMMON MOCK PATTERNS - follow these exactly:**

1. **Accessing call_args from mock:**
   - `call_args[1]` gives keyword arguments, `call_args[0]` gives positional arguments
   - NEVER do `call_args[0]` then index with string keys - that's positional args, not kwargs

2. **Patching functions correctly:**
   - When patching, patch where the function is USED, not where it's defined
   - If you patch '{source_module}.some_func', calling some_func() directly still calls the REAL function (you imported it). The mock only intercepts calls made through the module namespace.
   - To test a function's behavior, call it directly with mocked dependencies - don't patch the function itself

3. **Import rules inside test methods:**
   - Stdlib imports (threading, uuid, datetime, etc.) ARE allowed inside test methods.
   - `import {source_module}` (bare import) is allowed inside test methods.
   - `from {source_module} import ...` is STRICTLY FORBIDDEN inside test methods. This will cause an immediate rejection.

4. **NEVER use source inspection as a test strategy:**
   - NEVER use `inspect.getsource()` to check source code text
   - Tests must verify BEHAVIOR (call the function, check the result/side effects), not source text

5. **Don't duplicate existing test coverage:**
   - Before writing a new test, carefully review the existing tests provided below
   - If an existing test already exercises the SAME code branch / condition that the mutant changes, your new test must use a DIFFERENT input or assertion strategy
   - Focus on the EXACT boundary the mutant changes (e.g., `<` vs `<=`, `>=` vs `>`) and pick an input that sits exactly on that boundary

6. **Don't assert on print/log output to verify behavior:**
   - NEVER use `mock_print.assert_any_call("some message")` as your primary assertion
   - Print messages are cosmetic -- assert on return values, mock call counts, or side effects instead

7. **Know the function signatures -- don't guess kwargs:**
   - Check the ACTUAL function signature in the source code before writing assertions on call_args
"""

    # Format mutation diff as clear before/after
    diff_context = ""
    if mutation_diff:
        before_lines = []
        after_lines = []
        for line in mutation_diff.splitlines():
            if line.startswith("---") or line.startswith("+++") or line.startswith("@@"):
                continue
            if line.startswith("-") and not line.startswith("---"):
                before_lines.append(line[1:].strip())
            elif line.startswith("+") and not line.startswith("+++"):
                after_lines.append(line[1:].strip())

        if before_lines or after_lines:
            diff_context = f"""
**EXACT MUTATION (this is what your test must distinguish):**
- ORIGINAL code (correct): `{' | '.join(before_lines)}`
- MUTANT code (incorrect):  `{' | '.join(after_lines)}`

Your test MUST pick an input where the original code produces a DIFFERENT result than the mutant code.

**Full diff:**
```diff
{mutation_diff}
```
"""

    source_context = ""
    if full_source:
        source_context = f"""
**Full source file ({source_module}.py):**
```python
{full_source}
```
"""
    elif source_snippet:
        source_context = f"""
**Source code around the mutation:**
```python
{source_snippet}
```
"""

    # Extract imports section from test file to highlight what's available
    import_lines = []
    for line in existing_test_content.split("\n"):
        stripped = line.strip()
        if stripped.startswith("import ") or stripped.startswith("from "):
            import_lines.append(stripped)
        elif stripped.startswith("class ") and import_lines:
            break  # stop at first class definition

    imports_note = "\n".join(f"  - {imp}" for imp in import_lines)

    user_prompt = f"""{diff_context}
**Agent prompt (what to test):**
{agent_prompt}

**Test file to modify:** {test_file_path}
{source_context}
**Already imported in the test file (DO NOT re-import these):**
{imports_note}

`import {source_module}` is allowed inside test methods if you need to access module-level attributes. `from {source_module} import ...` is NOT allowed inside test methods.

**Existing test file content:**
```python
{existing_test_content}
```

Generate a new test method that kills this mutant. Output JSON only.
"""

    try:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        result = call_llm(messages, api_key, model=LLM_MODEL, temperature=LLM_TEMPERATURE)
        result["success"] = True
        return result

    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "test_code": "",
            "test_class": "",
            "test_method_name": "",
            "explanation": "",
        }
