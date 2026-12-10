# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project state

`indusense` is a freshly scaffolded Python project (`uv init` template). There is no application code yet beyond the `main.py` entry point, and no tests, linter or formatter are configured. Update this file as the architecture takes shape.

## Tooling

The project is managed with [uv](https://docs.astral.sh/uv/). Dependencies are declared in `pyproject.toml` and locked in `uv.lock`. Use uv commands, not raw `pip`, so the lockfile stays in sync.

- Install/sync the environment (creates `.venv`): `uv sync`
- Run the app: `uv run main.py`
- Add a runtime dependency: `uv add <package>`
- Add a dev-only dependency: `uv add --dev <package>` (goes in the `dev` dependency group)

## Environment notes

- `.python-version` pins Python **3.15**, while `pyproject.toml` declares `requires-python = ">=3.11"`. uv uses the `.python-version` pin when it creates the venv.
- `ipykernel` is in the dev group, so Jupyter notebooks can use the project's `.venv` as their kernel.
- The project is set up for JetBrains IDEs (`.idea/`).
