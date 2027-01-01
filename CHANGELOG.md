# Changelog

All notable changes to **Relay AI Studio** are documented in this file.
Versioning follows [Semantic Versioning](https://semver.org/).

## [Unreleased] — `1.5.0-dev` (on `main`)

Merged onto `main` via PR #1 (`0525b8f`). Verified locally across Python unit/integration, Node UI, and Chromium responsive suites; kept untagged (`1.5.0-dev`) until live local installation and optional native IDE smoke verification are approved:

- **Isolated Parallel Writes (`relay_worktree.py`):** Detached Git worktrees for non-overlapping `file_ownership` write subtasks, automatic overlap serialization, compare-before-write integration, atomic multi-file rollback on conflict, protection of user edits/staged/untracked files, and idempotent partial-patch recovery.
- **Global & Project Memory (`relay_state.py`):** Separate `global` and `project` scopes, deduplication, topic conflict detection, source-hash stale/outdated detection, secret blocking, edit/remove/clear controls, and bounded (≤4 entries) prompt injection.
- **Performance Analytics & Adaptive Hints:** Real measured outcome counters, test exit-code attribution, operator feedback (`helpful`/`needs-work`), recency-weighted confidence tiers, and validated observations passed into Supervisor decisions.
- **Account-Aware Codex Recovery:** Verified account fingerprint checks, native read-only Codex `thread/resume` under the same verified account, mid-turn `account/updated` abort/invalidation, and safe portable fallback (including Antigravity where the CLI does not expose a structured account ID).
- **Supervisor CLI & Task-ID Resume (`relay_cli.py`):** Direct `relay-ai supervisor --session-id <id>` and `relay-ai resume --task-id <id>` support.
- **Settings UI:** Accounts, Global/Project Memory, and Performance Analytics panels across VS Code, Antigravity IDE, and IntelliJ IDEA.
- **Windows Path Validation (`5c67c3a`):** Normalized project roots before path containment checks and project state keying on Windows, with regression test coverage.
- **Licensing (`5560d73`):** Added `MIT License` (`LICENSE`).

---

## [1.4.0] — Stable Release (Tag `v1.4.0` + Open-Source Publication on `main`)

### Added
- **Dual-Mode Orchestration:** Added model-driven **Supervisor** mode alongside legacy **Standard** mode (`supervisor.py`, `relay_state.py`).
- **Task Journal & Checkpoints:** Task-scoped persistence under `runtime/projects/<key>/sessions/<session>/tasks/<id>.json`, session revision guards, pause/stop/cancel/resume, and draft/follow-up persistence.
- **Opt-In Project Memory & Model Observations:** Local project memory notes, manifest observation, and bounded daily performance counters.
- **Account-Aware Codex Isolation:** Opaque local account fingerprints separating Codex quota snapshots and cooldowns across accounts.
- **Review & Destructive Safeguards:** Git diff revision verification before revert/accept, explicit confirmation dialogs, and local Trash for deleted sessions.
- **Open-Source Rebranding & Packaging (post-tag on `main`):**
  - Standardized identifiers to **Relay AI Studio**, `relay-ai`, `relay_ai_studio`, `com.relayai.studio`, and `RelayAIStudio`.
  - Added non-destructive legacy migration (`migration.py`) from `%LOCALAPPDATA%\RzaAI` and preserved `ai-work` CLI alias.
  - Removed all local user-specific paths, added sanitized example configs, public English docs, GitHub templates, and GitHub Actions CI.

---

## [1.3.0] — Recovered Historical Baseline (Tag `v1.3.0`)

- Hardened Full Access consent (session-local, Codex workspace sandbox only, explicit escalation denial) and Antigravity Full Access guardrails.
- Freshness-aware quota cache (`usage_cache.py`) with `CURRENT`, `STALE`, and `UNAVAILABLE` windows, non-blocking usage refresh, and rate-limit backoff.
- Model family auto-effort selection and verified native effort arguments.
- Responsive sidebar UI improvements tested across 320 / 346 / 400 / 720 px in light and dark themes.

---

## Historical Pre-Git Milestones (`1.0.0` – `1.2.0`)

Full standalone backend source snapshots for `1.0.0`, `1.1.0`, and `1.2.0` were superseded in place prior to Git repository initialization and are **not fabricated** as source tags:

- **1.2.0 (Historical):** Expanded Studio UI controls, visual diff refinement, and cross-IDE packaging improvements.
- **1.1.0 (Historical):** Initial usage cache hardening, responsive layout audit, and Studio UI bridge fixes.
- **1.0.0 (Historical):** Initial upgrade from terminal-only orchestrator (`ai-work`) to graphical Studio UI, ACP v1 server (`acp_server.py`), VS Code/Antigravity `.vsix` extension, and IntelliJ IDEA Tool Window plugin.
