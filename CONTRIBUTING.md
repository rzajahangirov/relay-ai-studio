# Contributing to Relay AI Studio

Thank you for your interest in contributing to **Relay AI Studio**.

## Development Setup

1. Clone the repository:
   ```bash
   git clone https://github.com/rzajahangirov/relay-ai-studio.git
   cd relay-ai-studio
   ```
2. Install in editable mode (Python 3.11+):
   ```bash
   pip install -e .
   ```
3. Run the deterministic test suite (no AI quota consumed):
   ```bash
   PYTHONPATH=src python -m unittest discover -s tests -v
   node tests/ui/test_studio_ui.js
   ```

## Commit Conventions

Use [Conventional Commits](https://www.conventionalcommits.org/) with clear scopes:

- `feat(orchestrator): ...`
- `feat(workers): ...`
- `feat(memory): ...`
- `feat(ide): ...`
- `fix(security): ...`
- `test(core): ...`
- `docs: ...`
- `chore(release): ...`

## Security & Privacy Rules for Pull Requests

- Never commit credentials, OAuth tokens, API keys, `.env` files, personal email addresses, local sessions, AI memory databases, attachments, or machine-specific absolute paths.
- Never weaken sandbox profiles, approval policies, secret path blocks, or cross-provider consent checks to make tests pass.
- All behavioral changes must include mock-based unit/integration tests that pass offline without consuming live model quota.
- Keep `src/relay_ai_studio/studio_ui/` as the single source of truth for the shared UI across VS Code, Antigravity IDE, and IntelliJ IDEA.

## Verification Checklist Before Opening a PR

- [ ] `PYTHONPATH=src python -m unittest discover -s tests -v` passes
- [ ] `node tests/ui/test_studio_ui.js` passes
- [ ] `git diff --check` reports no whitespace or conflict issues
- [ ] No binaries (`.vsix`, `.jar`, `.zip`, `.exe`) or `runtime/` data are staged
