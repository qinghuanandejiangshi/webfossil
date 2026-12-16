.PHONY: check lint test demo verify build live-bench

check: lint test verify

lint:
	uv run ruff check src tests benchmarks examples scripts
	uv run ruff format --check src tests benchmarks examples scripts

test:
	uv run pytest -v

demo:
	uv run webfossil demo

verify:
	uv run python scripts/verify_project.py

build:
	uv build

live-bench:
	uv run python benchmarks/live_matrix.py
