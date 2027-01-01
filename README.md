# Relay AI Studio

**Relay AI Studio** is a local, privacy-focused, multi-provider AI development studio and orchestrator that brings **Codex** and **Antigravity** into **IntelliJ IDEA**, **Antigravity IDE**, **VS Code**, and **ACP-compatible IDEs** through a single shared backend.

> **Status & Verification Transparency:**
> - **Current `main` branch:** `1.5.0` (merged via PR #1 — includes isolated parallel Git worktrees, Global & Project Memory, Performance Analytics, account-aware native read-only Codex thread resume, Supervisor CLI, shared Settings UI, and Windows CI path validation fixes; latest published Git tag: `v1.4.0`).
> - Core orchestration, parallel worktrees, scoped memory, performance analytics, ACP protocol, Studio JSON-RPC, permissions, Git diff/revert, migration, Node UI, and Chromium responsive UI tests (320 / 346 / 400 / 720 px) are verified locally with deterministic mocks and temporary Git repositories. Native IDE runtime and live multi-provider end-to-end execution require local authenticated provider CLIs.

---

## Key Capabilities

- **Dual-Mode Execution & Supervisor CLI:**
  - **Standard Mode:** Tiered automatic routing, manual model/reasoning pins, quota-aware scheduling, and bounded checkpoint recovery.
  - **Supervisor Mode:** Model-driven DAG planning, bounded parallel read-only inspection, strict file ownership verification, acceptance criteria tracking, and CLI orchestration (`relay-ai supervisor --session-id <id>`, `relay-ai resume --task-id <id>` via `src/relay_ai_studio/relay_cli.py`).
- **Isolated Parallel Git Worktrees (`src/relay_ai_studio/relay_worktree.py`):**
  - Runs non-overlapping `file_ownership` write subtasks in detached Git worktrees, automatically serializes overlapping paths, verifies compare-before-write integration with atomic multi-file rollback on conflict, preserves unrelated user edits/staged/untracked files, and supports idempotent partial-patch recovery.
- **Global & Project Memory (`src/relay_ai_studio/relay_state.py`):**
  - Separates `global` and `project` memory scopes with deduplication, topic conflict detection, source-hash stale/outdated detection, secret-path/content blocking, edit/remove/clear controls, and bounded (≤4 entries) prompt context injection.
- **Performance Analytics & Adaptive Routing (`src/relay_ai_studio/relay_state.py`, `supervisor.py`):**
  - Tracks real measured outcome counters, execution duration, test exit-code attribution, and operator feedback (`helpful` / `needs-work`) with recency-weighted confidence tiers surfaced to Supervisor routing decisions.
- **Account-Aware Codex Native Resume (`src/relay_ai_studio/live_workers.py`):**
  - Supports verified same-account read-only Codex `thread/resume`, aborts/invalidates on mid-turn `account/updated` mismatches, and falls back to compact portable checkpoint recovery when native resume is unavailable (including Antigravity where the CLI does not expose a structured account ID).
- **IDE-Native Integrations (Single Shared Backend):**
  - **VS Code & Antigravity IDE extension** (`extensions/vscode/`) — Activity Bar sidebar view, editor panel, `@active-file` / `@selection` context, native side-by-side Git diff, file/folder attachment picker.
  - **IntelliJ IDEA plugin** (`extensions/intellij/`, ID `com.relayai.studio`) — JCEF Tool Window (with native Swing fallback), Look-and-Feel theme sync, native `DiffManager` & `FileChooser` integration.
  - **Agent Client Protocol (ACP v1) server** (`relay-ai acp`) — standards-compliant stdio JSON-RPC server for JetBrains AI Assistant and other ACP clients.
- **Rich Shared Graphical UI (`src/relay_ai_studio/studio_ui/`):**
  - Streaming Markdown & syntax-highlighted code blocks with copy buttons.
  - Clipboard image paste, drag-and-drop, PDF, source code, and project folder attachments with explicit unsupported-type reporting (never silently discarded).
  - Real-time approval cards (`Approve Once`, `Approve for Session`, `Deny`, `Cancel`), `Read-only`, `Workspace Access`, `Ask for Approval`, `Full Access` (Codex workspace sandbox only, explicit confirmation), `Plan`, and `Custom rules`.
  - Visual Git diff review with safe per-file and per-hunk revert preserving unrelated edits and staged snapshots.
  - Quota & usage dashboard with freshness indicators (`CURRENT` / `STALE` / `UNAVAILABLE`) and configurable weekly quota reserve.
  - Shared **Settings UI** with **Accounts**, **Global & Project Memory**, and **Performance Analytics** panels across VS Code, Antigravity IDE, and IntelliJ IDEA.
  - 19 searchable `/` slash commands and `@` workspace context mentions (zero AI tokens for local commands).
- **Security-First Local Architecture:**
  - Reuses existing subscription-backed local Codex and Antigravity CLIs — no third-party relay servers, no credential storage in repo or backups, no nested workers, strict secret-path filtering, and Windows Job Object / POSIX process-group cleanup.

---

## Repository Structure

```text
relay-ai-studio/
├── src/relay_ai_studio/     # Python backend, ACP server, Studio JSON-RPC server, shared Web UI
├── extensions/
│   ├── vscode/              # VS Code & Antigravity IDE TypeScript extension
│   └── intellij/            # IntelliJ IDEA Kotlin plugin (com.relayai.studio)
├── tests/                   # Python unit/integration tests + Node & Chromium UI tests
├── scripts/                 # Windows launcher, installer, and uninstaller scripts
├── config/                  # Sanitized config.example.json, acp.example.json, worker agent specs
├── docs/                    # Architecture, migration, recovery, and localized guides
└── .github/                 # CI workflow, issue templates, PR template
```

---

## Quick Start

### Prerequisites

- **Python 3.11+**
- **Git**
- At least one locally authenticated provider CLI (**Codex CLI** and/or **Antigravity CLI**)
- Optional for building IDE packages: **Node.js 20+** (VS Code/Antigravity extension) and **JDK 21 + IntelliJ IDEA** (IntelliJ plugin)

### Install from Source (Python Package)

```bash
pip install -e .
relay-ai --help
relay-ai status
relay-ai acp
relay-ai studio --cwd /path/to/your/project
relay-ai supervisor --session-id <session-id> "Inspect and implement the requested change"
relay-ai resume --task-id <task-id>
```

> Backward compatibility: `ai-work` is preserved as an alias for `relay-ai`. See [docs/MIGRATION.md](docs/MIGRATION.md) if upgrading from a legacy `RzaAI` installation.

### Windows Native Launcher & Local Installation

```powershell
.\scripts\Install-RelayAI.ps1 `
  -CodexExe "<PATH_TO_CODEX_EXE>" `
  -AntigravityExe "<PATH_TO_AGY_EXE>" `
  -PythonExe "<PATH_TO_PYTHON_EXE>" `
  -AddUserPath -InstallAgyAgents -MigrateLegacy -RegisterJetBrainsAcp
```

### Build IDE Packages

```bash
# VS Code / Antigravity IDE (.vsix)
cd extensions/vscode
node compile.js
python package_vsix.py

# IntelliJ IDEA (.zip) — requires IDEA_HOME and JAVA_HOME (JDK 21)
cd extensions/intellij
python build_plugin.py
```

---

## Running Tests

```bash
# Full Python test suite (uses mocks and temporary Git repos; consumes zero AI quota)
PYTHONPATH=src python -m unittest discover -s tests -v

# Shared UI logic test (Node.js)
node tests/ui/test_studio_ui.js

# Responsive UI verification in headless Chromium (320 / 346 / 400 / 720 px)
python tests/ui/test_studio_browser.py
```

---

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — System architecture, trust boundaries, and data flows
- [CHANGELOG.md](CHANGELOG.md) — Release history and development status
- [docs/MIGRATION.md](docs/MIGRATION.md) — Non-destructive migration from legacy `RzaAI` / `ai-work`
- [SECURITY.md](SECURITY.md) — Security model, secret protections, and vulnerability reporting
- [CONTRIBUTING.md](CONTRIBUTING.md) — Development workflow, commit conventions, and testing rules
- [docs/az/](docs/az/) — Azerbaijani user, supervisor, and session recovery guides

---

## License

This project is licensed under the [MIT License](LICENSE).
