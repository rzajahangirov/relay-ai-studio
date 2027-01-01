# Security Policy

## Security Architecture

Relay AI Studio is designed as a **strictly local** developer tool:

- **Authentication isolation:** Relay AI Studio never stores provider OAuth tokens or API keys in repository files or release backups; it delegates authentication to the user's locally installed Codex and Antigravity CLIs.
- **Environment sanitization:** `safe_env()` strips sensitive environment variables (`*_API_KEY`, `*_TOKEN`, `*_SECRET`, `*_PASSWORD`, `OPENAI_BASE_URL`, `CODEX_MODEL_PROVIDER`, `ANTIGRAVITY_MODEL_PROVIDER`, etc.) before launching worker processes.
- **Secret & sensitive data blocking:** Prompts, file attachments, context reads, Git diff inspection, and local memory entries are checked against secret path patterns (`.env`, `.git`, `.ssh`, private keys, credential files) and sensitive-content detectors.
- **Fail-closed permissions:**
  - Read-only mode prohibits file modifications and write commands.
  - Workspace mode enforces sandbox boundaries and Git HEAD/index checks.
  - Full Access mode is session-only, requires explicit confirmation, is restricted to Codex workspace sandboxes, and immediately denies any escalation request outside the sandbox.
  - Destructive and remote actions (e.g. `git push`, `reset --hard`, `deploy`, `drop table`) are blocked behind explicit human review.
- **Process ownership:** Worker subprocess trees are bound to Windows Job Objects (`KILL_ON_JOB_CLOSE`) or POSIX process groups so cancellation or exit leaves no orphaned processes.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report security issues privately using GitHub Security Advisories for this repository (`Security -> Advisories -> Report a vulnerability`), including:

- Affected component and version (`relay-ai --version` or commit hash)
- Minimal reproduction steps
- Potential security impact

We will acknowledge reports promptly and coordinate a fix before public disclosure.
