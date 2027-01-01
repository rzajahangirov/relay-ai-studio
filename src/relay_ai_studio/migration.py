"""Non-destructive migration from legacy RzaAI installations to RelayAIStudio."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil


APP_DIR_NAME = "RelayAIStudio"
LEGACY_DIR_NAME = "RzaAI"
MIGRATION_MARKER = ".migrated-from-rzaai.json"
SKIP_SUFFIXES = (".lock", ".tmp", ".stop")
SKIP_NAMES = {"catalog.json", "discovery.lock", "launcher-previous.exe", "launcher-source.sha256",
              "user-path-added", "user-path-before.txt"}


def default_app_home() -> Path:
    override = os.environ.get("RELAY_AI_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return (base / APP_DIR_NAME).resolve()
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
    return (base / APP_DIR_NAME).resolve()


def legacy_app_home() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return (base / LEGACY_DIR_NAME).resolve()
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
    return (base / LEGACY_DIR_NAME).resolve()


def _copy_tree_missing(src: Path, dst: Path, copied: list[str], rel_base: Path) -> None:
    if not src.is_dir():
        return
    for item in sorted(src.rglob("*")):
        if item.is_symlink() or not item.is_file():
            continue
        if item.name in SKIP_NAMES or item.name.endswith(SKIP_SUFFIXES):
            continue
        rel = item.relative_to(src)
        target = dst / rel
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        copied.append(str(item.relative_to(rel_base).as_posix()))


def migrate_legacy_data(target_home: Path | None = None, legacy_home: Path | None = None) -> dict:
    """Copy user config, sessions, memory, attachments, and checkpoints from legacy RzaAI without deleting originals."""
    target = (target_home or default_app_home()).resolve()
    legacy = (legacy_home or legacy_app_home()).resolve()
    marker = target / "runtime" / MIGRATION_MARKER

    if target == legacy or not legacy.is_dir():
        return {"migrated": False, "reason": "no_legacy_installation", "copied": []}
    if marker.is_file():
        return {"migrated": False, "reason": "already_migrated", "copied": []}

    target.mkdir(parents=True, exist_ok=True)
    (target / "runtime").mkdir(parents=True, exist_ok=True)
    copied: list[str] = []

    # 1. Preserve config.json if target does not have one yet
    legacy_cfg = legacy / "config.json"
    target_cfg = target / "config.json"
    if legacy_cfg.is_file() and not target_cfg.exists():
        shutil.copy2(legacy_cfg, target_cfg)
        copied.append("config.json")

    # 2. Preserve sessions, global memory, attachments, exports, and per-project journals/memory/analytics
    legacy_runtime = legacy / "runtime"
    target_runtime = target / "runtime"
    for sub in ("studio/sessions", "studio/global", "studio/attachments", "studio/exports", "projects"):
        _copy_tree_missing(legacy_runtime / sub, target_runtime / sub, copied, legacy)

    record = {
        "migrated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": str(legacy),
        "target": str(target),
        "copied_count": len(copied),
        "copied": copied[:200],
    }
    marker.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"migrated": True, "reason": "completed", "copied": copied, "marker": str(marker)}


def migrate_jetbrains_acp_config(acp_path: Path, relay_exe: str) -> dict:
    """Register 'Relay AI Studio' in JetBrains acp.json while preserving existing custom agents."""
    acp_path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if acp_path.is_file():
        data = json.loads(acp_path.read_text(encoding="utf-8-sig"))
    servers = data.setdefault("agent_servers", {})
    servers["Relay AI Studio"] = {
        "type": "custom",
        "command": relay_exe,
        "args": ["acp"],
    }
    acp_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"updated": True, "agents": sorted(servers.keys())}
