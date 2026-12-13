.PHONY: setup fmt lint types check test coverage-strict run ui live-test clean

setup:
	pip install -r requirements.txt
	pre-commit install

fmt:
	ruff check --fix .
	black .

lint:
	ruff check .
	black --check .

types:
	mypy

check: lint types test coverage-strict

test:
	pytest -m "not live"

coverage-strict:
	coverage report --include='*/nodes/*,*/tools/*,*/graph.py' --fail-under=90 --show-missing

run:
	python -m talent_scout.cli

ui:
	uvicorn app.main:app --host 127.0.0.1 --port 8000

live-test:
	pytest -m live

clean:
	rm -rf .pytest_cache .ruff_cache .coverage htmlcov .mypy_cache
