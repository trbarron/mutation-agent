"""
mutation-agent: Automated mutation testing with LLM-powered test generation.

Closed-loop pipeline:
1. Run mutation engine to generate mutants
2. LLM triages survived mutants (filters noise)
3. LLM generates test code to kill critical mutations
4. Apply tests, verify they kill mutants
5. Self-correct failures up to N iterations
6. Human approval or auto-commit
"""

__version__ = "0.1.0"
