# Thin wrappers; every target is a plain uv command you can run without make (e.g. on Windows).
.PHONY: install demo up down reset test redteam flow flow-real compose

install:
	uv sync

demo: up flow          ## start everything, seed, and run scenes A-D headless

up:
	uv run python -m scripts.dev up

down:
	uv run python -m scripts.dev down

reset:
	uv run python -m scripts.dev reset

test:
	uv run pytest

redteam:
	uv run python -m scripts.redteam_report

flow:
	uv run python -m scripts.demo_flow

flow-real:
	uv run python -m scripts.demo_flow --llm real

compose:
	docker compose up --build
