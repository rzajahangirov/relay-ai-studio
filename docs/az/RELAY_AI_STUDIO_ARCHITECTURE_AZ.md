# Relay AI Studio 1.5.0 arxitekturası

```mermaid
flowchart LR
  IDE["VS Code / Antigravity / IntelliJ"] --> UI["Ortaq studio_ui (1.5.0)"]
  UI --> RPC["Studio JSON-RPC"]
  ACP["ACP v1 client"] --> Engine["StudioEngine"]
  CLI["relay-ai / supervisor / resume --task-id"] --> CliBridge["relay_cli.py"]
  CliBridge --> Engine
  RPC --> Engine
  Engine --> Standard["Standard Scheduler"]
  Engine --> Sup["Relay Supervisor"]
  Sup --> WT["relay_worktree.py (Detached Git Worktrees)"]
  Sup --> State["relay_state.py (TaskJournal / Global+Project Memory / Analytics)"]
  WT --> Child["OwnedProcess"]
  Sup --> Child
  Standard --> Child
  Child --> Codex["Codex App Server (Account-aware + Native Read-Only Resume)"]
  Child --> Agy["Antigravity CLI (Portable Recovery)"]
```

1.5.0 buraxılışı 1.4.0 arxitekturasını qoruyaraq iki yeni nüvə modulu əlavə edir:
- **`relay_worktree.py`:** Detached Git worktree yaradılması, boş hook kataloqu izolyasiyası, `file_ownership` və symlink/hardlink yoxlaması, compare-before-write inteqrasiya, atomik rollback və təhlükəsiz cleanup.
- **`relay_cli.py`:** `relay-ai supervisor --session-id <id>` və `relay-ai resume --task-id <id>` CLI axınlarını eyni `StudioEngine` və approval mexanizmi ilə birləşdirir (`ai-work` köhnə alias kimi dəstəklənir).
- **`relay_state.py`:** Global və Project Memory ayrılığı, deduplication, conflict/outdated aşkarlanması, ölçülmüş Performance Analytics və operator feedback qeydləri.
- **`live_workers.py`:** Account-verified Codex `thread/resume`, mid-turn `account/updated` qoruması, Full Access və isolated worktree no-escalation siyasətləri.
