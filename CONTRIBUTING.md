# Contributing to WebFossil

Thank you for your interest in contributing to **WebFossil**! To keep the project fast, trustworthy, and universally generalizable, please review our core engineering principles and workflow before opening a Pull Request.

---

## Core Architectural Invariants (Must Hold in Every PR)

1. **Zero Runtime Third-Party Dependencies (`dependencies = []`)**:
   * `src/webfossil/` MUST run strictly on the **Python 3.11+ standard library**.
   * Do not add runtime packages (`requests`, `httpx`, `beautifulsoup4`, `lxml`, `playwright`, `pydantic`, etc.) to `[project].dependencies` in [`pyproject.toml`](./pyproject.toml). Dev/test tools belong exclusively in `[dependency-groups].dev`.
2. **Site-Agnostic Generalizability (Zero Domain Hardcoding)**:
   * Never hardcode domain names (e.g. `if "github.com" in url:`) or site-specific CSS selectors inside `src/webfossil/`.
   * If a real-world website exposes an extraction edge case, generalize the underlying protocol/DOM/morphology rule and add a synthetic offline unit test reproducing that structural pattern.
3. **Verify-Before-Commit & Ambiguity Safety**:
   * Any change to [`healer.py`](./src/webfossil/healer.py) or [`learner.py`](./src/webfossil/learner.py) must preserve the `Ambiguity Margin Guard`—never silently guess when two distinct candidate fields tie within the safety margin.
4. **Credential Hygiene & Anti-Bot Compliance**:
   * Never commit unredacted `Cookie`, `Authorization`, or session tokens in `recipes/`, `tests/`, or issue comments.
   * Never introduce features designed to solve, click through, or bypass CAPTCHAs, Cloudflare Turnstile, or proof-of-work challenges.

---

## Local Development Setup

We use [`uv`](https://docs.astral.sh/uv/) for instant environment setup:

```bash
git clone https://github.com/qinghuanandejiangshi/webfossil.git
cd webfossil

# Sync dev dependencies (pytest + ruff) and install editable package
uv sync

# Run unit & integration test suite
uv run pytest -v

# Run linter & formatting checks (100-char line limit)
uv run ruff check src tests benchmarks examples scripts
uv run ruff format --check src tests benchmarks examples scripts

# Run full repository distribution & broken-link gate
uv run python scripts/verify_project.py
```

---

## Submitting a Pull Request

1. Open or reference an Issue describing the protocol pattern, bug, or enhancement.
2. Add or update deterministic offline tests under [`tests/`](./tests/) (tests in `tests/` must pass without internet access).
3. Update relevant documentation ([`README.md`](./README.md), [`README.zh-CN.md`](./README.zh-CN.md), or [`docs/`](./docs/)) if CLI flags or public SDK signatures change.
4. Ensure `uv run python scripts/verify_project.py` exits with `0` before requesting review.
