"""Mutation-guided test hardening with an LLM in the loop.

mutmut finds mutants the tests miss. Each open mutant is triaged into ignore,
write_test or report_bug. For write_test, a tool-using LLM loop writes a test
that must pass on the original code, fail on the mutant, pass lint, not be
flaky, and keep the suite green. report_bug becomes a question for a person.

See README.md for usage and docs/PLAYBOOK.md for bringing this to another repo.
"""

__version__ = "2.0.0"
