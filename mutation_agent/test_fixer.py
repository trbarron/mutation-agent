#!/usr/bin/env python3
"""
Fix failed tests using LLM based on error messages.
"""

import json

from .llm_client import call_llm

LLM_MODEL = "gpt-4o-mini"
LLM_TEMPERATURE = 1


def fix_failed_test(
    failed_test_code: str,
    error_message: str,
    test_class: str,
    test_method_name: str,
    source_snippet: str,
    agent_prompt: str,
    api_key: str,
    source_module: str = "",
    mutation_diff: str = "",
) -> dict:
    """
    Fix a failed test using LLM based on the error message.

    Args:
        failed_test_code: The test code that failed
        error_message: The pytest error message
        test_class: Name of the test class
        test_method_name: Name of the test method
        source_snippet: Source code being tested
        agent_prompt: Original prompt for context
        api_key: OpenAI API key
        source_module: Name of the source module (e.g., "my_module")

    Returns:
        dict with:
            - success: bool
            - test_code: str (fixed test code)
            - explanation: str (what was fixed)
            - error: str (if success is False)
    """
    source_module_note = ""
    if source_module:
        source_module_note = f"""
8. **Import rules inside test methods:**
   - Stdlib imports (threading, uuid, datetime, etc.) ARE allowed inside test methods.
   - `import {source_module}` (bare import) is allowed.
   - `from {source_module} import ...` is STRICTLY FORBIDDEN inside test methods. This WILL be rejected by the test applier.
"""

    system_prompt = f"""You are an expert Python test engineer specializing in fixing broken tests.

**CRITICAL: What "killing a mutant" means:**
A test "kills" a mutant if it:
1. PASSES when run against the ORIGINAL (correct) code
2. FAILS when run against the MUTATED (incorrect) code

Your test should assert the CORRECT behavior (what the original code does), NOT what the mutant does.

Your job is to analyze a failed test and fix it based on the error message.

Common issues to fix:
1. **Incorrect UUID mocking**: Use proper UUID objects, not strings
   - WRONG: mock_uuid.uuid4.return_value = 'fixed-uuid'
   - RIGHT: from uuid import UUID; mock_uuid.uuid4.return_value = UUID('12345678-1234-5678-1234-567812345678')

2. **Incorrect datetime mocking**: Use proper datetime objects

3. **Wrong regex patterns**: Match actual output format

4. **Wrong dict keys**: Check actual function implementation

5. **Incorrect assertions**: Match actual behavior

6. **Accessing call_args incorrectly:**
   - `call_args[0]` = positional args (tuple), `call_args[1]` = keyword args (dict)

7. **Patching in wrong scope:**
   - Patching a function then calling it directly bypasses the mock
   - Call the function directly and mock its dependencies instead
{source_module_note}
9. **NEVER use source inspection as a fix strategy:**
   - Tests must verify BEHAVIOR, not source text

10. **Don't duplicate existing test coverage:**
    - Focus on the EXACT boundary the mutant changes

11. **Don't assert on print output or guess kwargs:**
    - Check the actual function signature before using call_args

Output JSON format:
{{
  "test_code": "    def test_method_name(self):\\n        ...",
  "explanation": "Fixed UUID mocking to use proper UUID object instead of string",
  "changes": "Changed mock_uuid.uuid4.return_value from 'fixed-uuid' to UUID object"
}}

IMPORTANT: Output ONLY the fixed test method code (with proper indentation), not the entire class.
"""

    # Format mutation diff as before/after if available
    diff_section = ""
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
            diff_section = f"""
**MUTATION the test must kill:**
- ORIGINAL (correct): `{' | '.join(before_lines)}`
- MUTANT (incorrect):  `{' | '.join(after_lines)}`
"""

    user_prompt = f"""{diff_section}
**Test that failed:**
```python
{failed_test_code}
```

**Error message:**
```
{error_message}
```

**Original requirement (for context):**
{agent_prompt}

**Source code being tested:**
```python
{source_snippet}
```

**Task**: Fix this test so it passes against the ORIGINAL code and fails against the MUTANT code. Analyze the error and make the necessary corrections.

Output JSON only with the fixed test code.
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
            "explanation": "",
            "changes": "",
        }
