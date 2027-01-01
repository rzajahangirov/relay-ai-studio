# Architecture — Relay AI Studio

Relay AI Studio uses a **single local Python backend** (`relay_ai_studio`) shared across all interfaces so routing, permissions, quota tracking, session persistence, and Git safety guards are never duplicated.

```mermaid
flowchart TB
  subgraph Clients
    VS["VS Code / Antigravity Extension"]
    IJ["IntelliJ IDEA Plugin (JCEF + Swing)"]
    ACPClient["JetBrains AI Chat / ACP Clients"]
    CLI["relay-ai / ai-work CLI & Terminal UI"]
  end

  subgraph Backend["relay_ai_studio (Single Local Backend)"]
    StudioRPC["StudioServer (JSON-RPC 2.0 stdio)"]
    ACPServer["ACPServer (ACP v1 stdio)"]
    Engine["StudioEngine"]
    Standard["Standard Scheduler"]
    Supervisor["Supervisor (DAG + Bounded Repair)"]
    State["TaskJournal / Memory / Performance"]
    Mig["Legacy Migration (RzaAI -> RelayAIStudio)"]
  end

  subgraph Isolation["Process & Provider Layer"]
    Owned["OwnedProcess (Windows Job Object / POSIX PGID)"]
    Codex["Codex App Server / Exec"]
    Agy["Antigravity CLI"]
  end

  VS --> StudioRPC
  IJ --> StudioRPC
  ACPClient --> ACPServer
  StudioRPC --> Engine
  ACPServer --> Engine
  CLI --> Standard
  Engine --> Standard
  Engine --> Supervisor
  Supervisor --> State
  Standard --> Owned
  Supervisor --> Owned
  Owned --> Codex
  Owned --> Agy
```

## Core Modules (`src/relay_ai_studio/`)

| Module | Responsibility |
| --- | --- |
| `orchestrator.py` | CLI entry point (`relay-ai`), Standard Scheduler, tier classification, Git baseline & workspace fingerprinting, task locking, secret filtering. |
| `providers.py` | Provider executable validation, sanitized subprocess environment (`safe_env`), Codex App Server & Antigravity CLI adapters, quota-aware routing table. |
| `live_workers.py` | Bidirectional Codex App Server turn control (`CodexTurn`), approval transport, escalation denial, Antigravity stream-json turn reader (`agy_turn`). |
| `processes.py` | Kernel-held `ProjectLock` and `OwnedProcess` (Windows Job Object `KILL_ON_JOB_CLOSE` / POSIX process group) ensuring zero orphaned worker trees. |
| `studio_core.py` | Unified `StudioEngine`, `StudioServer`, `SessionStore`, `AttachmentManager`, `ContextManager`, `GitDiffManager`, `SettingsManager`, and 19 slash commands. |
| `acp_server.py` | Standards-compliant ACP v1 JSON-RPC server (`initialize`, `session/new`, `session/load`, `session/prompt`, `session/request_permission`, `session/cancel`). |
| `supervisor.py` | Model-driven Supervisor orchestration: strict JSON decision schema validation, DAG dependency checks, parallel read-only batches, isolated parallel writes, and evidence verification. |
| `relay_worktree.py` | Detached Git worktrees for non-overlapping parallel write subtasks, automatic overlap serialization, compare-before-write integration, atomic multi-file rollback, and safe cleanup. |
| `relay_state.py` | Per-project canonical `TaskJournal`, separated `Global` & `Project` memory scopes (deduplication, conflict & source-hash stale detection), and opt-in `Performance` analytics. |
| `relay_cli.py` | Terminal bridge connecting `relay-ai supervisor --session-id` and `relay-ai resume --task-id` directly to `StudioEngine` and interactive approvals. |
| `usage_cache.py` | Freshness-aware quota windows (`CURRENT`, `STALE`, `UNAVAILABLE`), account-scoped snapshots, and backoff tracking. |
| `migration.py` | Non-destructive migration from legacy `%LOCALAPPDATA%\RzaAI` to `%LOCALAPPDATA%\RelayAIStudio` and JetBrains `acp.json` registration. |
| `relay_release.py` | Atomic source deployment with pre-deploy backup, active task-lock checks, and SHA-256 verified rollback. |

## Trust & Security Boundaries

1. **No credential leakage:** `safe_env()` strips API keys, tokens, secrets, and base-URL overrides before spawning provider subprocesses. `SECRET_PATH` and `PRIVATE` regexes guard prompts, attachments, context reads, diffs, and memory entries.
2. **Explicit permission enforcement:** Workers run in read-only or workspace-sandboxed profiles (`relay-orchestrator`). `Full Access` is session-only, requires explicit user confirmation, applies only to Codex workspace sandboxes, and immediately denies any escalation outside the sandbox.
3. **Git state integrity:** Non-read-only runs verify `HEAD` and staged index consistency before and after execution; `GitDiffManager` requires explicit confirmation and revision matching before reverting files or hunks.
4. **Zero idle background AI activity:** No model process runs while idle; local UI navigation, settings, quota inspection, diff review, and local slash commands consume zero AI tokens.
