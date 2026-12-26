# Contributing

1. Use Python 3.11 to 3.13. Install the project: `python -m pip install -e ".[dev]"`
2. Make a small change with a test. Write one test function for each goal.
3. Run all checks: `python .github/scripts/run_checks.py`
4. Add a line to `CHANGELOG.md`. Put an API break under "Changed" or "Removed".
5. Open a pull request. Say what you tested and what you did not test.

Code comments have one form: a sample with input, action and expected result. For example: `# Sample: Book lot-1 two times. The ledger has 1 row.`

The PostgreSQL tests need `AGENCOVERY_TEST_PG_DSN`. The adapter tests need the extras `langgraph` and `deepagents`.
