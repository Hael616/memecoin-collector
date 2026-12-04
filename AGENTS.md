# AGENTS.md

This repository is a Python-based Solana and Pump.fun data collector. Keep changes aligned with the existing app structure and favor small, testable parsing and data-collection utilities.

## Project conventions

- Work within the existing package layout: `app/`, `tests/`, and `data/`.
- Prefer adding logic in the relevant domain module (`app/detection/`, `app/sources/`, `app/observation/`, `app/database/`, `app/models/`).
- Keep transaction parsing and market-state logic deterministic and easy to test. Many behaviors are validated with focused unit tests.
- Use the project virtual environment for Python commands when available; the repo already expects a local `.venv` setup.
- Do not add `.env` or any environment secrets to chat context, prompts, or generated summaries. Treat `.env` as local-only configuration and avoid reading or exposing it unless the user explicitly asks for a secret-management workflow.
- If a new setting is needed, prefer extending `app/config.py` and loading it through the existing `python-dotenv` pattern rather than hardcoding secrets.

## Validation

- Run the smallest relevant test target before considering a change complete.
- Most parser work should be validated with pytest, for example:
  - `pytest tests/test_sol_parser.py -q`
- Only run broader app-level startup commands such as `python -m app.main` when the task specifically requires end-to-end execution.

## Repo-specific notes

- `app/config.py` centralizes RPC URLs, database path, and observation intervals.
- `app/sources/` contains provider integrations and network layers; `app/detection/` contains transaction decoding logic.
- `tests/` contains contract-style parser tests describing expected Solana trade behavior.
- Keep changes narrow and evidence-based: confirm the root cause and validate the changed behavior with an appropriate test before finishing.

## Security and context hygiene

- Never include `.env` contents in tool output, code comments, commit messages, or assistant responses.
- If a user requests environment details, ask them to provide the specific secret value manually instead of reading the file from the workspace context.
- Prefer generic guidance like "use the configured environment variable" instead of exposing raw configuration values.
