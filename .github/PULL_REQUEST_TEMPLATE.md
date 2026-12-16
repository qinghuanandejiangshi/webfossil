## Summary

<!-- Briefly describe the bug fix or generalizable structural improvement -->

Closes #

## Architectural & Safety Checklist

- [ ] **Zero Runtime Dependencies**: `[project].dependencies` in `pyproject.toml` remains `[]` (stdlib only).
- [ ] **Site-Agnostic Generalization**: No hardcoded domain names or site-specific hacks added to `src/webfossil/`.
- [ ] **Secret Hygiene**: No unredacted `Cookie` / `Authorization` tokens in tests, recipes, or fixtures.
- [ ] **Offline Tests Added**: Added/updated deterministic unit tests under `tests/`.
- [ ] **Full Gate Passed**: `uv run python scripts/verify_project.py` passes locally (`ruff`, `pytest`, link check, wheel build).
