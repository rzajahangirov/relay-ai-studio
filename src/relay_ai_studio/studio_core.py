"""Shared Relay AI Studio backend: sessions, attachments, diffs, context, slash commands, and Studio JSON-RPC server."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import fnmatch
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zlib

from relay_ai_studio.live_workers import LiveControl
from relay_ai_studio import orchestrator as orch
from relay_ai_studio.processes import ProjectLock, WorkerError
from relay_ai_studio.providers import AGY_FULL_ACCESS_LIMIT, FULL_ACCESS_MODE, Clients, EFFORT_ORDER, Model, PROVIDERS, percent, route, safe_env
from relay_ai_studio.usage_cache import GROUPS, display_time, quota_view, routing_quotas
from relay_ai_studio.relay_state import Performance, ProjectMemory, TaskJournal, safe_id
from relay_ai_studio.supervisor import PROFILES, Supervisor, limits as supervisor_limits


STUDIO_VERSION = "1.5.0-dev"

IMAGE_MIMES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
IMAGE_EXTS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
              ".webp": "image/webp", ".gif": "image/gif"}

TEXT_EXTS = {
    ".py", ".java", ".kt", ".kts", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".json", ".md", ".markdown", ".txt", ".xml", ".yml", ".yaml", ".toml", ".html",
    ".htm", ".css", ".scss", ".less", ".sql", ".sh", ".bash", ".zsh", ".ps1", ".psm1",
    ".bat", ".cmd", ".gradle", ".properties", ".ini", ".cfg", ".conf", ".c", ".cpp",
    ".cc", ".cxx", ".h", ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".scala",
    ".r", ".csv", ".tsv", ".log", ".svg", ".vue", ".svelte", ".graphql", ".gql", ".proto",
    ".tf", ".hcl", ".dockerfile", ".gitignore", ".editorconfig", ".env.example",
}
TEXT_NAMES = {"dockerfile", "makefile", "cmakelists.txt", "readme", "license", "gemfile",
              "rakefile", "procfile", "jenkinsfile", "vagrantfile"}
SKIP_DIRS = {".git", "node_modules", "dist", "build", "target", "vendor", ".venv",
             "venv", "__pycache__", ".idea", ".gradle", ".mvn", ".next", ".nuxt", "out"}

PERMISSION_MODES = [
    {"id": "read-only", "name": "Read-only", "description": "Inspect files and answer questions without modifying workspace files."},
    {"id": "workspace", "name": "Workspace Access", "description": "Edit within the project sandbox. Provider approval rules still apply."},
    {"id": "ask", "name": "Ask for Approval", "description": "Relay asks before the workspace editing stage. Provider approval rules still apply."},
    {"id": FULL_ACCESS_MODE, "name": "Full Access", "requires_confirmation": True, "session_only": True,
     "description": "Codex can work inside the workspace sandbox without extra prompts. Escalation is denied.",
     "unavailable_agy": AGY_FULL_ACCESS_LIMIT},
    {"id": "plan", "name": "Plan", "advanced": True, "description": "Run read-only planning and stop before making edits."},
    {"id": "custom", "name": "Custom rules", "advanced": True, "description": "Apply project-relative deny rules on top of mandatory protections."},
]
VALID_PERMISSION_MODES = {m["id"] for m in PERMISSION_MODES if m.get("available", True)}
DEFAULT_PERMISSION_MODES = {m["id"] for m in PERMISSION_MODES if not m.get("session_only")}


def full_access_unavailable(session):
    if session.get("execution_mode") == "supervisor":
        pin = (session.get("supervisor") or {}).get("model") or ""
        return AGY_FULL_ACCESS_LIMIT if pin.startswith("agy:") else None
    scope = session.get("provider_scope", "auto")
    model = session.get("model") or ""
    return AGY_FULL_ACCESS_LIMIT if scope.startswith("agy") or model.startswith("agy:") else None


def session_model_route(session):
    pin = session.get("model")
    family = None
    if pin and session.get("effort_auto"):
        provider, slug, effort = pin.split(":")
        family = f"{provider}:{Model(provider, slug, effort).family}"
        pin = None
    return {"pin": pin, "model_family": family, "reasoning": session.get("reasoning")}


def session_models(raw_models, session):
    scope = session.get("provider_scope", "auto")
    models = [Model(**entry) for entry in raw_models]
    models = [model for model in models if model.supports_scope(scope)]
    if session.get("model"):
        provider, slug, effort = session["model"].split(":")
        family = Model(provider, slug, effort).family
        models = [model for model in models if model.provider == provider and model.family == family]
    return models


def available_efforts(raw_models, session):
    discovered = {model.effort for model in session_models(raw_models, session)}
    return [effort for effort in EFFORT_ORDER if effort in discovered]


def supervisor_config(previous, patch):
    if not isinstance(patch, dict) or set(patch) - {"model", "profile", "providers", "limits", "native_resume"}:
        raise WorkerError("Invalid Supervisor configuration.")
    config = {**(previous or {}), **patch}
    if config.get("model"):
        orch.validate_pin(config["model"])
    elif "model" in config and config["model"] is not None:
        raise WorkerError("Select a valid Supervisor model pin.")
    if config.get("profile", "balanced") not in PROFILES:
        raise WorkerError("Unknown Supervisor optimization profile.")
    providers = config.get("providers", [])
    if not isinstance(providers, list) or len(providers) > len(PROVIDERS) or any(p not in PROVIDERS for p in providers):
        raise WorkerError("Unknown or invalid Supervisor provider consent.")
    if "limits" in config:
        config["limits"] = supervisor_limits(config["limits"])
    if "native_resume" in config and type(config["native_resume"]) is not bool:
        raise WorkerError("Native Codex continuation requires an explicit boolean setting.")
    return config

SLASH_COMMANDS = [
    {"name": "help", "description": "Show all available Relay AI Studio commands", "usage": "/help", "category": "General", "local": True},
    {"name": "model", "description": "Show or switch model/provider (auto, codex, agy-gemini, agy-claude, or provider:slug:effort)", "usage": "/model [auto|codex|agy-gemini|agy-claude|ID]", "category": "Model", "local": True},
    {"name": "reasoning", "description": "Set reasoning effort for the active model (low, medium, high, xhigh, max)", "usage": "/reasoning [effort]", "category": "Model", "local": True},
    {"name": "permissions", "description": "Show or switch permission mode (read-only, plan, ask, workspace, custom)", "usage": "/permissions [mode]", "category": "Safety", "local": True},
    {"name": "agents", "description": "Show active and recent workers with status, model, and task", "usage": "/agents", "category": "Workers", "local": True},
    {"name": "status", "description": "Show current session, provider health, quota snapshot, and worker status", "usage": "/status", "category": "General", "local": True},
    {"name": "usage", "description": "Display provider quota windows and reset times", "usage": "/usage [refresh]", "category": "Quota", "local": True},
    {"name": "plan", "description": "Preview local model routing and execution stages for a task (zero tokens)", "usage": "/plan <task>", "category": "Workflow", "local": True},
    {"name": "diff", "description": "Inspect current Git changes with added and removed line counts", "usage": "/diff", "category": "Code Review", "local": True},
    {"name": "review", "description": "Run a read-only code review of current Git changes or a specified target", "usage": "/review [focus]", "category": "Code Review", "local": False},
    {"name": "test", "description": "Run focused tests or verify test coverage for a target", "usage": "/test [target]", "category": "Workflow", "local": False},
    {"name": "context", "description": "Inspect project structure, markers, and active context items", "usage": "/context [query]", "category": "Context", "local": True},
    {"name": "attach", "description": "Attach a project file, folder, image, or PDF to the next prompt", "usage": "/attach [path]", "category": "Context", "local": True},
    {"name": "new", "description": "Start a new conversation session", "usage": "/new [title]", "category": "Session", "local": True},
    {"name": "history", "description": "List or search conversation history for this project", "usage": "/history [query]", "category": "Session", "local": True},
    {"name": "export", "description": "Export the current conversation as Markdown or JSON", "usage": "/export [markdown|json]", "category": "Session", "local": True},
    {"name": "resume", "description": "Resume this session's checkpoint by its optional task ID", "usage": "/resume [task-id]", "category": "Workflow", "local": False},
    {"name": "cancel", "description": "Cancel the active task and terminate owned worker processes", "usage": "/cancel", "category": "Workers", "local": True},
    {"name": "settings", "description": "Open or inspect Relay AI Studio settings", "usage": "/settings", "category": "General", "local": True},
]

DEFAULT_STUDIO_PREFS = {
    "default_provider": "auto",
    "default_model": None,
    "default_reasoning": None,
    "default_permission_mode": "ask",
    "context_max_files": 12,
    "context_max_chars": 32000,
    "custom_rules": {"allow_paths": [], "deny_paths": []},
    "theme": "auto",
    "default_execution_mode": "standard",
    "default_supervisor": {},
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def project_key(root: Path) -> str:
    return hashlib.sha256(os.path.normcase(str(root.resolve())).encode("utf-8")).hexdigest()[:24]


def studio_root() -> Path:
    path = orch.RUNTIME / "studio"
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_git_configured(config: dict | None = None) -> None:
    if orch.GIT_EXE is None:
        cfg = config or orch.load(orch.HOME / "config.json", {}) or {}
        gp = cfg.get("git_path")
        if gp and Path(gp).is_file():
            orch.GIT_EXE = gp
        else:
            found = shutil.which("git")
            if found:
                orch.GIT_EXE = found


def is_safe_project_path(root: Path, candidate: Path) -> bool:
    try:
        resolved = candidate.resolve()
        root_res = root.resolve()
        if not resolved.is_relative_to(root_res):
            return False
        rel = resolved.relative_to(root_res).as_posix()
        if orch.SECRET_PATH.search(rel):
            return False
        return True
    except (OSError, ValueError):
        return False


def format_reset_time(reset) -> str | None:
    return display_time(reset)


def extract_pdf_info(raw: bytes) -> tuple[int | None, str]:
    """Lightweight pure-Python PDF page count and visible text excerpt extractor."""
    pages = len(re.findall(rb"/Type\s*/Page\b", raw))
    chunks: list[str] = []

    def harvest_text(data: bytes) -> None:
        for match in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", data):
            token = match.group(1).replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
            text = token.decode("latin-1", errors="ignore").strip()
            if text:
                chunks.append(text)
        for arr in re.finditer(rb"\[(.*?)\]\s*TJ", data, re.S):
            parts = []
            for m in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", arr.group(1)):
                t = m.group(1).replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
                parts.append(t.decode("latin-1", errors="ignore"))
            joined = "".join(parts).strip()
            if joined:
                chunks.append(joined)

    harvest_text(raw)
    for stream in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.S):
        if sum(len(c) for c in chunks) > 6000:
            break
        body = stream.group(1)
        try:
            inflated = zlib.decompress(body)
            harvest_text(inflated)
        except Exception:
            pass
    excerpt = " ".join(chunks)
    excerpt = re.sub(r"\s+", " ", excerpt).strip()[:4000]
    return (pages or None), excerpt


class AttachmentManager:
    """Handles images, screenshots, PDFs, source files, and project folders with MIME preservation."""

    MAX_BYTES = 15 * 1024 * 1024  # 15 MB per attachment

    def __init__(self, base_dir: Path | None = None):
        self.base_dir = base_dir or (studio_root() / "attachments")
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _session_dir(self, session_id: str) -> Path:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", session_id) or "default"
        d = self.base_dir / safe_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _detect_image_mime(self, raw: bytes, declared_mime: str | None, ext: str) -> str | None:
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if raw.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if raw.startswith((b"GIF87a", b"GIF89a")):
            return "image/gif"
        if raw.startswith(b"RIFF") and len(raw) >= 12 and raw[8:12] == b"WEBP":
            return "image/webp"
        if declared_mime in IMAGE_MIMES:
            return "image/jpeg" if declared_mime == "image/jpg" else declared_mime
        if ext in IMAGE_EXTS:
            return IMAGE_EXTS[ext]
        return None

    def ingest(self, session_id: str, project_root: Path, item: dict) -> dict:
        """Ingest a file path, folder path, or base64/data_url payload. Raises WorkerError on unsupported/unsafe types."""
        att_id = uuid.uuid4().hex[:12]
        name = str(item.get("name") or "").strip()
        declared_mime = str(item.get("mime_type") or item.get("mimeType") or "").strip().lower()
        path_str = item.get("path")
        data_b64 = item.get("data_base64") or item.get("data")
        data_url = item.get("data_url")

        if data_url and isinstance(data_url, str) and data_url.startswith("data:"):
            header, _, payload = data_url.partition(",")
            m = re.match(r"data:([^;]+)(;base64)?", header, re.I)
            if m:
                declared_mime = declared_mime or m.group(1).lower()
                if m.group(2):
                    data_b64 = payload
                else:
                    data_b64 = base64.b64encode(payload.encode("utf-8")).decode("ascii")

        # Case 1: Path-based attachment (file or project folder)
        if path_str and not data_b64:
            original = Path(str(path_str))
            if not original.is_absolute():
                original = project_root / original
            if original.is_symlink():
                raise WorkerError(f"Symlink attachments are blocked for security: {original.name}")
            p = original.resolve()
            if not p.exists():
                raise WorkerError(f"Attachment path does not exist: {path_str}")
            rel_check = p.relative_to(project_root.resolve()).as_posix() if p.is_relative_to(project_root.resolve()) else p.name
            if orch.SECRET_PATH.search(rel_check):
                raise WorkerError(f"Blocked secret or restricted path attachment: {p.name}")

            if p.is_dir():
                if not p.is_relative_to(project_root.resolve()):
                    raise WorkerError("Folder attachments must reside inside the active project workspace.")
                entries = ContextManager.list_tree(p, project_root, max_entries=120, max_depth=4)
                rel_dir = p.relative_to(project_root.resolve()).as_posix() or "."
                return {
                    "id": att_id,
                    "name": name or p.name,
                    "kind": "folder",
                    "mime_type": "inode/directory",
                    "size": len(entries),
                    "project_path": rel_dir,
                    "stored_path": str(p),
                    "listing": entries,
                    "supported": True,
                }

            size = p.stat().st_size
            if size > self.MAX_BYTES:
                raise WorkerError(f"Attachment '{p.name}' exceeds the {self.MAX_BYTES // (1024 * 1024)} MB size limit.")
            raw = p.read_bytes()
            name = name or p.name
            ext = p.suffix.lower()
            guessed_mime, _ = mimetypes.guess_type(p.name)
            declared_mime = declared_mime or (guessed_mime or "").lower()
            project_rel = p.relative_to(project_root.resolve()).as_posix() if p.is_relative_to(project_root.resolve()) else None
            return self._store_bytes(session_id, att_id, name, ext, declared_mime, raw, project_rel, str(p))

        # Case 2: Base64 / clipboard / drag-and-drop payload
        if data_b64 is not None:
            if not isinstance(data_b64, str):
                raise WorkerError("Invalid attachment data payload.")
            if len(data_b64) > ((self.MAX_BYTES + 2) // 3) * 4:
                raise WorkerError(f"Attachment exceeds the {self.MAX_BYTES // (1024 * 1024)} MB size limit.")
            try:
                raw = base64.b64decode(data_b64, validate=True)
            except Exception:
                raise WorkerError("Invalid base64 attachment payload.") from None
            if len(raw) > self.MAX_BYTES:
                raise WorkerError(f"Attachment exceeds the {self.MAX_BYTES // (1024 * 1024)} MB size limit.")
            ext = Path(name).suffix.lower() if name else ""
            if not ext and declared_mime in IMAGE_MIMES:
                ext = IMAGE_MIMES[declared_mime]
            elif not ext and declared_mime == "application/pdf":
                ext = ".pdf"
            elif not ext and declared_mime.startswith("text/"):
                ext = ".txt"
            name = name or f"attachment-{att_id}{ext}"
            if orch.SECRET_PATH.search(name):
                raise WorkerError(f"Blocked secret or restricted attachment name: {name}")
            return self._store_bytes(session_id, att_id, name, ext, declared_mime, raw, None, None)

        raise WorkerError("Attachment must include either a path or base64 content.")

    def resolve(self, session_id: str, project_root: Path, item: dict) -> dict:
        if not isinstance(item, dict):
            raise WorkerError("Invalid attachment.")
        if not item.get("stored_path"):
            return self.ingest(session_id, project_root, item)
        raw = Path(str(item["stored_path"]))
        if raw.is_symlink():
            raise WorkerError("Symlink attachments are blocked.")
        path = raw.resolve()
        if item.get("kind") == "folder":
            if not is_safe_project_path(project_root, path) or not path.is_dir():
                raise WorkerError("Folder attachment is outside the active project.")
            return self.ingest(session_id, project_root, {"path": str(path)})
        att_id = item.get("id")
        if (not isinstance(att_id, str) or not re.fullmatch(r"[0-9a-f]{12}", att_id) or
                path.parent != self._session_dir(session_id).resolve() or path.stem != att_id or not path.is_file()):
            raise WorkerError("Attachment does not belong to this session.")
        if path.stat().st_size > self.MAX_BYTES:
            raise WorkerError("Attachment exceeds the size limit.")
        name = Path(str(item.get("name") or path.name)).name
        if orch.SECRET_PATH.search(name):
            raise WorkerError("Restricted attachment name.")
        mime, _ = mimetypes.guess_type(path.name)
        relative = item.get("project_path")
        if not isinstance(relative, str) or not is_safe_project_path(project_root, project_root / relative):
            relative = None
        return self._store_bytes(session_id, att_id, name, path.suffix.lower(), mime or "",
                                 path.read_bytes(), relative, None)

    def _store_bytes(
        self,
        session_id: str,
        att_id: str,
        name: str,
        ext: str,
        declared_mime: str,
        raw: bytes,
        project_rel: str | None,
        original_path: str | None,
    ) -> dict:
        sdir = self._session_dir(session_id)

        # 1. Image / screenshot
        img_mime = self._detect_image_mime(raw, declared_mime, ext)
        if img_mime:
            file_ext = IMAGE_MIMES.get(img_mime, ext or ".png")
            dest = sdir / f"{att_id}{file_ext}"
            dest.write_bytes(raw)
            preview = None
            if len(raw) <= 2 * 1024 * 1024:
                preview = f"data:{img_mime};base64,{base64.b64encode(raw).decode('ascii')}"
            return {
                "id": att_id,
                "name": name,
                "kind": "image",
                "mime_type": img_mime,
                "size": len(raw),
                "stored_path": str(dest),
                "project_path": project_rel,
                "preview_data_url": preview,
                "supported": True,
            }

        # 2. PDF document
        if declared_mime == "application/pdf" or ext == ".pdf" or raw.startswith(b"%PDF-"):
            dest = sdir / f"{att_id}.pdf"
            dest.write_bytes(raw)
            pages, excerpt = extract_pdf_info(raw)
            if excerpt and orch.private(excerpt):
                dest.unlink(missing_ok=True)
                raise WorkerError(f"PDF '{name}' appears to contain credentials or sensitive clinical data and was blocked.")
            return {
                "id": att_id,
                "name": name,
                "kind": "pdf",
                "mime_type": "application/pdf",
                "size": len(raw),
                "stored_path": str(dest),
                "project_path": project_rel,
                "text_excerpt": excerpt,
                "metadata": {
                    "pages_estimate": pages,
                    "text_extracted": bool(excerpt),
                    "note": "Text extracted locally." if excerpt else "PDF preserved; embedded text streams were compressed/scanned.",
                },
                "supported": True,
            }

        # 3. Source code / text document
        is_text_ext = ext in TEXT_EXTS or name.lower() in TEXT_NAMES
        is_text_mime = declared_mime.startswith("text/") or declared_mime in {
            "application/json", "application/xml", "application/javascript",
            "application/typescript", "application/x-yaml", "application/toml",
            "application/sql", "application/x-sh", "image/svg+xml",
        }
        if is_text_ext or is_text_mime:
            if b"\x00" in raw[:8192]:
                raise WorkerError(f"Unsupported binary file attachment: {name} ({declared_mime or ext or 'binary'}).")
            text = raw.decode("utf-8", errors="replace")
            if orch.private(text):
                raise WorkerError(f"Attachment '{name}' contains credentials or sensitive data and was blocked.")
            safe_ext = ext if re.fullmatch(r"\.[a-z0-9_-]{1,12}", ext) else ".txt"
            dest = sdir / f"{att_id}{safe_ext}"
            dest.write_bytes(raw)
            mime_out = declared_mime or mimetypes.guess_type(name)[0] or "text/plain"
            return {
                "id": att_id,
                "name": name,
                "kind": "code" if ext in TEXT_EXTS - {".txt", ".md", ".csv", ".tsv", ".log"} else "document",
                "mime_type": mime_out,
                "size": len(raw),
                "stored_path": str(dest),
                "project_path": project_rel,
                "text_excerpt": text[:12000],
                "metadata": {"lines": text.count("\n") + 1, "truncated": len(text) > 12000},
                "supported": True,
            }

        # 4. Unsupported attachment type — NEVER silently discard!
        label = declared_mime or ext or "unknown type"
        raise WorkerError(
            f"Unsupported attachment type '{label}' for '{name}'. "
            "Supported types: images (PNG, JPEG, WebP, GIF), PDF documents, source code/text files, and project folders."
        )

    def remove(self, session_id: str, stored_path: str | None) -> None:
        if not stored_path:
            return
        try:
            p = Path(stored_path).resolve()
            sdir = self._session_dir(session_id).resolve()
            if p.is_relative_to(sdir) and p.is_file():
                p.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


class ContextManager:
    """Fast local @mention search, project tree, and safe file reading (zero AI tokens)."""

    @staticmethod
    def list_tree(base: Path, root: Path, max_entries: int = 120, max_depth: int = 4) -> list[str]:
        results: list[str] = []
        base_res = base.resolve()
        root_res = root.resolve()

        def walk(current: Path, depth: int) -> None:
            if depth > max_depth or len(results) >= max_entries:
                return
            try:
                children = sorted(current.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
            except OSError:
                return
            for child in children:
                if len(results) >= max_entries:
                    return
                if child.is_symlink():
                    continue
                if child.is_dir() and child.name in SKIP_DIRS:
                    continue
                try:
                    rel = child.resolve().relative_to(root_res).as_posix()
                except (OSError, ValueError):
                    continue
                if orch.SECRET_PATH.search(rel):
                    continue
                if child.is_dir():
                    results.append(rel + "/")
                    walk(child, depth + 1)
                else:
                    results.append(rel)

        walk(base_res, 0)
        return results

    @staticmethod
    def search_mentions(root: Path, query: str = "", limit: int = 30) -> list[dict]:
        q = query.strip().lower()
        root_res = root.resolve()
        specials = [
            {"id": "@active-file", "label": "Active File", "kind": "special", "description": "Current open editor file"},
            {"id": "@selection", "label": "Selected Code", "kind": "special", "description": "Highlighted code in the editor"},
            {"id": "@git-diff", "label": "Git Changes", "kind": "special", "description": "Current uncommitted Git diff"},
            {"id": "@project-tree", "label": "Project Structure", "kind": "special", "description": "Workspace directory overview"},
            {"id": "@terminal", "label": "Terminal Output", "kind": "special", "description": "Recent terminal output (permission-gated)"},
        ]
        matches = [s for s in specials if not q or q in s["id"].lower() or q in s["label"].lower()]
        entries = ContextManager.list_tree(root_res, root_res, max_entries=500, max_depth=5)
        for entry in entries:
            if len(matches) >= limit:
                break
            if not q or q in entry.lower():
                is_dir = entry.endswith("/")
                matches.append({
                    "id": entry.rstrip("/"),
                    "label": entry,
                    "kind": "folder" if is_dir else "file",
                    "description": "Project folder" if is_dir else "Project file",
                })
        return matches[:limit]

    @staticmethod
    def read_safe_file(root: Path, rel_path: str, max_chars: int = 16000) -> str:
        target = (root / rel_path).resolve()
        if not is_safe_project_path(root, target) or not target.is_file():
            raise WorkerError(f"Cannot read restricted or missing file: {rel_path}")
        raw = target.read_bytes()[: max_chars * 2]
        if b"\x00" in raw[:4096]:
            raise WorkerError(f"Binary file cannot be read as text: {rel_path}")
        text = raw.decode("utf-8", errors="replace")[:max_chars]
        if orch.private(text):
            raise WorkerError(f"File '{rel_path}' contains credentials or sensitive data and was omitted.")
        return text


class GitDiffManager:
    """Visual Git diff inspection and safe per-file / per-hunk revert preserving other edits."""

    HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")

    @staticmethod
    def parse_hunks(diff_text: str) -> list[dict]:
        hunks: list[dict] = []
        lines = diff_text.splitlines()
        i = 0
        while i < len(lines):
            m = GitDiffManager.HUNK_RE.match(lines[i])
            if not m:
                i += 1
                continue
            header = lines[i]
            old_start = int(m.group(1))
            old_count = int(m.group(2)) if m.group(2) is not None else 1
            new_start = int(m.group(3))
            new_count = int(m.group(4)) if m.group(4) is not None else 1
            body = []
            i += 1
            while i < len(lines) and not lines[i].startswith(("@@ ", "diff --git ")):
                body.append(lines[i])
                i += 1
            hunks.append({
                "index": len(hunks),
                "header": header,
                "old_start": old_start,
                "old_count": old_count,
                "new_start": new_start,
                "new_count": new_count,
                "lines": body,
            })
        return hunks

    @staticmethod
    def get_changes(root: Path) -> dict:
        ensure_git_configured()
        if not (root / ".git").exists():
            return {"is_git": False, "files": [], "total_added": 0, "total_removed": 0, "summary": "Not a Git repository."}
        code, raw_status = orch.git(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all"], seconds=8)
        if code != 0:
            return {"is_git": True, "files": [], "total_added": 0, "total_removed": 0, "summary": "Git status unavailable."}

        # Check if HEAD exists
        head_code, _ = orch.git(root, ["rev-parse", "--verify", "HEAD"], seconds=5)
        has_head = head_code == 0

        entries = [e for e in raw_status.split(b"\0") if e]
        files = []
        total_added = 0
        total_removed = 0
        i = 0
        while i < len(entries):
            item = entries[i]
            i += 1
            if len(item) < 4:
                continue
            xy = item[:2].decode("ascii", errors="replace")
            rel = os.fsdecode(item[3:])
            if "R" in xy or "C" in xy:
                i += 1  # skip original path in -z output
            if orch.SECRET_PATH.search(rel):
                continue
            abs_path = (root / rel).resolve()
            if not abs_path.is_relative_to(root.resolve()):
                continue
            status = "untracked" if xy == "??" else ("deleted" if "D" in xy else ("added" if "A" in xy else "modified"))
            diff_text = ""
            added = 0
            removed = 0
            if status == "untracked":
                if abs_path.is_file() and abs_path.stat().st_size <= 512_000:
                    raw_bytes = abs_path.read_bytes()
                    if b"\x00" not in raw_bytes[:4096]:
                        content_lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
                        added = len(content_lines)
                        body = "\n".join("+" + ln for ln in content_lines)
                        diff_text = f"--- /dev/null\n+++ b/{rel}\n@@ -0,0 +1,{added} @@\n{body}\n"
            else:
                diff_args = ["diff", "--no-ext-diff", "--no-textconv"]
                if has_head:
                    diff_args.append("HEAD")
                diff_args.extend(["--", rel])
                dcode, draw = orch.git(root, diff_args, seconds=8)
                if dcode == 0:
                    diff_text = draw.decode("utf-8", errors="replace")
                    for ln in diff_text.splitlines():
                        if ln.startswith("+") and not ln.startswith("+++"):
                            added += 1
                        elif ln.startswith("-") and not ln.startswith("---"):
                            removed += 1
            total_added += added
            total_removed += removed
            files.append({
                "path": rel,
                "abs_path": str(abs_path),
                "status": status,
                "xy": xy,
                "added": added,
                "removed": removed,
                "diff": diff_text[:60000],
                "hunks": GitDiffManager.parse_hunks(diff_text),
                "revision": hashlib.sha256((xy + "\0" + rel + "\0" + diff_text + "\0" + (
                    str(abs_path.stat().st_mtime_ns) if abs_path.is_file() else "")).encode(
                        "utf-8", errors="surrogatepass")).hexdigest(),
            })

        summary = f"{len(files)} file(s) changed, +{total_added} -{total_removed}" if files else "Working tree clean."
        return {
            "is_git": True,
            "files": files,
            "total_added": total_added,
            "total_removed": total_removed,
            "summary": summary,
        }

    @staticmethod
    def revert_file(root: Path, rel_path: str) -> dict:
        ensure_git_configured()
        if not (root / ".git").exists():
            raise WorkerError("Revert is only supported inside a Git repository.")
        raw = Path(rel_path)
        candidate = root / raw
        if not raw.parts or raw.is_absolute() or ".." in raw.parts or candidate.is_symlink() or candidate.is_dir():
            raise WorkerError("File revert requires a single project-relative regular file.")
        target = candidate.resolve()
        if not is_safe_project_path(root, target):
            raise WorkerError("Cannot revert restricted or external path.")
        code, raw = orch.git(root, ["--literal-pathspecs", "status", "--porcelain=v1", "--", rel_path], seconds=6)
        if code != 0:
            raise WorkerError("Git status check failed.")
        status_line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not status_line:
            return {"reverted": False, "message": "No uncommitted changes for this file."}
        if status_line.startswith("??"):
            if target.is_file():
                target.unlink()
                return {"reverted": True, "path": rel_path, "action": "removed_untracked"}
            raise WorkerError("Cannot remove non-file untracked entry.")
        if len(status_line) >= 2 and status_line[1] == " ":
            return {"reverted": False, "message": "The file has no unstaged changes."}
        rc, _ = orch.git(root, ["--literal-pathspecs", "restore", "--worktree", "--", rel_path], seconds=8)
        if rc != 0:
            raise WorkerError(f"Git failed to revert {rel_path}.")
        return {"reverted": True, "path": rel_path, "action": "checked_out"}

    @staticmethod
    def revert_hunk(root: Path, rel_path: str, hunk_index: int) -> dict:
        """Safely revert a single diff hunk in a tracked file while preserving all other edits."""
        ensure_git_configured()
        if not (root / ".git").exists():
            raise WorkerError("Hunk revert is only supported inside a Git repository.")
        target = (root / rel_path).resolve()
        if not is_safe_project_path(root, target) or not target.is_file():
            raise WorkerError("Cannot revert hunk on restricted or missing file.")
        changes = GitDiffManager.get_changes(root)
        entry = next((f for f in changes["files"] if f["path"] == rel_path), None)
        if not entry or entry["status"] == "untracked":
            raise WorkerError("Hunk revert requires a tracked modified file.")
        if entry["xy"][0] != " " or any(c in rel_path for c in "\r\n\t"):
            raise WorkerError("Hunk revert is available only for unstaged changes with a supported file path.")
        hunks = entry.get("hunks", [])
        if not (0 <= hunk_index < len(hunks)):
            raise WorkerError("Invalid hunk index.")
        hunk = hunks[hunk_index]
        # Construct minimal single-hunk unified patch and reverse-apply via git apply -R
        patch_lines = [
            f"--- a/{rel_path}",
            f"+++ b/{rel_path}",
            hunk["header"],
            *hunk["lines"],
        ]
        patch_bytes = ("\n".join(patch_lines) + "\n").encode("utf-8")
        if orch.GIT_EXE:
            env = safe_env()
            env["GIT_OPTIONAL_LOCKS"] = "0"
            proc = subprocess.run(
                [orch.GIT_EXE, "apply", "-R", "--unidiff-zero", "-"],
                input=patch_bytes,
                cwd=root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0:
                return {"reverted": True, "path": rel_path, "hunk_index": hunk_index}
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise WorkerError(f"Could not safely revert hunk {hunk_index}: {err or 'patch conflict'}")
        raise WorkerError("Git executable unavailable for hunk revert.")


class SessionStore:
    """Persistent per-project conversation sessions with search, archive, rename, export, and checkpoints."""

    def __init__(self, base_dir: Path | None = None):
        self.base_dir = base_dir or (studio_root() / "sessions")
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _project_dir(self, root: Path) -> Path:
        d = self.base_dir / project_key(root)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _session_path(self, root: Path, session_id: str) -> Path:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", session_id)
        if not safe_id:
            raise WorkerError("Invalid session ID.")
        return self._project_dir(root) / f"{safe_id}.json"

    def create(self, root: Path, cwd: Path, title: str = "New Session", prefs: dict | None = None) -> dict:
        prefs = {**DEFAULT_STUDIO_PREFS, **(prefs or {})}
        sid = f"relay-{uuid.uuid4().hex[:12]}"
        now = utc_now()
        permission = prefs.get("default_permission_mode")
        session = {
            "id": sid,
            "title": title.strip()[:120] or "New Session",
            "cwd": str(cwd.resolve()),
            "project_root": str(root.resolve()),
            "created": now,
            "updated": now,
            "archived": False,
            "provider_scope": prefs.get("default_provider", "auto"),
            "model": prefs.get("default_model"),
            "reasoning": prefs.get("default_reasoning"),
            "permission_mode": permission if permission in DEFAULT_PERMISSION_MODES else "ask",
            "custom_rules": dict(prefs.get("custom_rules") or {"allow_paths": [], "deny_paths": []}),
            "allow_cross_provider": False,
            "messages": [],
            "checkpoints": [],
            "last_task_id": None,
            "reviewed_files": [],
            "revision": 0,
            "execution_mode": prefs.get("default_execution_mode", "standard"),
            "supervisor": dict(prefs.get("default_supervisor") or {}),
        }
        orch.save(self._session_path(root, sid), session)
        return session

    def get(self, root: Path, session_id: str) -> dict | None:
        return orch.load(self._session_path(root, session_id), None)

    def save_session(self, root: Path, session: dict) -> dict:
        path = self._session_path(root, session["id"])
        with ProjectLock(path.with_suffix(".lock")):
            previous = orch.load(path, None)
            if previous is None or previous.get("revision", 0) != session.get("revision", 0):
                raise WorkerError("This session changed in another view. Reload it and retry the operation.")
            session["updated"] = utc_now()
            session["revision"] = previous.get("revision", 0) + 1
            orch.save(path, session)
        return session

    def list(self, root: Path, include_archived: bool = False, query: str = "") -> list[dict]:
        pdir = self._project_dir(root)
        q = query.strip().lower()
        items = []
        for path in sorted(pdir.glob("*.json")):
            data = orch.load(path, None)
            if not isinstance(data, dict) or not data.get("id"):
                continue
            if data.get("archived") and not include_archived:
                continue
            if q:
                haystack = (data.get("title", "") + "\n" + "\n".join(
                    str(m.get("text", "")) for m in data.get("messages", [])
                )).lower()
                if q not in haystack:
                    continue
            items.append({
                "id": data["id"],
                "title": data.get("title", "Untitled"),
                "created": data.get("created"),
                "updated": data.get("updated"),
                "archived": bool(data.get("archived")),
                "message_count": len(data.get("messages", [])),
                "provider_scope": data.get("provider_scope", "auto"),
                "model": data.get("model"),
                "permission_mode": data.get("permission_mode", "ask"),
                "checkpoint_count": len(data.get("checkpoints", [])),
            })
        items.sort(key=lambda s: s.get("updated") or "", reverse=True)
        return items

    def rename(self, root: Path, session_id: str, title: str) -> dict:
        session = self.get(root, session_id)
        if not session:
            raise WorkerError("Session not found.")
        cleaned = title.strip()[:120]
        if not cleaned:
            raise WorkerError("Session title cannot be empty.")
        session["title"] = cleaned
        return self.save_session(root, session)

    def archive(self, root: Path, session_id: str, archived: bool = True) -> dict:
        session = self.get(root, session_id)
        if not session:
            raise WorkerError("Session not found.")
        session["archived"] = bool(archived)
        return self.save_session(root, session)

    def delete(self, root: Path, session_id: str) -> bool:
        path = self._session_path(root, session_id)
        with ProjectLock(path.with_suffix(".lock")):
            if path.is_file():
                trash = studio_root() / "trash" / project_key(root)
                trash.mkdir(parents=True, exist_ok=True)
                os.replace(path, trash / f"{path.stem}-{uuid.uuid4().hex}.json")
                return True
            return False

    def add_checkpoint(self, root: Path, session: dict, reason: str, task_id: str | None = None) -> dict:
        ensure_git_configured()
        gstate = orch.git_state(root) if (root / ".git").exists() else {"head": None}
        cp = {
            "id": uuid.uuid4().hex[:10],
            "created": utc_now(),
            "reason": reason[:240],
            "task_id": task_id,
            "git_head": gstate.get("head"),
            "message_count": len(session.get("messages", [])),
        }
        session.setdefault("checkpoints", []).append(cp)
        session["checkpoints"] = session["checkpoints"][-25:]
        self.save_session(root, session)
        return cp

    def export(self, root: Path, session_id: str, fmt: str = "markdown") -> dict:
        session = self.get(root, session_id)
        if not session:
            raise WorkerError("Session not found.")
        fmt = fmt.lower().strip()
        if fmt == "json":
            # Strip large base64 previews for clean export
            sanitized = json.loads(json.dumps(session))
            for m in sanitized.get("messages", []):
                for a in m.get("attachments", []):
                    a.pop("preview_data_url", None)
            content = json.dumps(sanitized, indent=2, ensure_ascii=False)
            filename = f"{session['id']}.json"
        else:
            lines = [
                f"# {session.get('title', 'Relay AI Studio Session')}",
                "",
                f"- **Session ID**: `{session['id']}`",
                f"- **Project**: `{session.get('project_root', '')}`",
                f"- **Created**: {session.get('created', '')}",
                f"- **Updated**: {session.get('updated', '')}",
                f"- **Provider / Model**: `{session.get('provider_scope', 'auto')}` / `{session.get('model') or 'auto'}`",
                f"- **Permission Mode**: `{session.get('permission_mode', 'ask')}`",
                "",
                "---",
                "",
            ]
            for msg in session.get("messages", []):
                role = str(msg.get("role", "assistant")).capitalize()
                ts = msg.get("timestamp", "")
                lines.append(f"## {role} ({ts})")
                lines.append("")
                if msg.get("attachments"):
                    att_names = ", ".join(f"`{a.get('name')}` ({a.get('mime_type')})" for a in msg["attachments"])
                    lines.append(f"*Attachments:* {att_names}")
                    lines.append("")
                lines.append(str(msg.get("text", "")))
                lines.append("")
                if msg.get("checks"):
                    lines.append("**Checks:**")
                    for chk in msg["checks"]:
                        lines.append(f"- {chk}")
                    lines.append("")
            content = "\n".join(lines)
            filename = f"{session['id']}.md"
        export_dir = studio_root() / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        out_path = export_dir / filename
        out_path.write_text(content, encoding="utf-8")
        return {"format": fmt, "filename": filename, "path": str(out_path), "content": content}


class SettingsManager:
    """Safe config.json settings management, skills/MCP read-only inspection, and safe cache clearing."""

    @staticmethod
    def get_settings(root: Path | None = None) -> dict:
        config = orch.settings()
        studio_prefs = {**DEFAULT_STUDIO_PREFS, **(config.get("studio") or {})}
        return {
            "paths": dict(config.get("paths", {})),
            "git_path": config.get("git_path"),
            "max_invocations": config.get("max_invocations", 6),
            "timeout_seconds": config.get("timeout_seconds", 240),
            "quota_cache_seconds": config.get("quota_cache_seconds", 300),
            "weekly_reserve_percent": config.get("weekly_reserve_percent", 15),
            "routing": dict(config.get("routing", {})),
            "manual_quotas": dict(config.get("manual_quotas", {})),
            "studio": studio_prefs,
            "extensions": SettingsManager.inspect_extensions(root),
        }

    @staticmethod
    def update_settings(patch: dict, root: Path | None = None) -> dict:
        config = orch.load(orch.HOME / "config.json", {}) or {}
        if not isinstance(patch, dict):
            raise WorkerError("Settings payload must be an object.")
        for key, lo, hi in (
            ("max_invocations", 1, 18),
            ("timeout_seconds", 10, 3600),
            ("quota_cache_seconds", 120, 3600),
            ("weekly_reserve_percent", 0, 50),
        ):
            if key in patch:
                val = patch[key]
                if type(val) is not int or not lo <= val <= hi:
                    raise WorkerError(f"Invalid {key}: expected integer between {lo} and {hi}.")
                config[key] = val
        if "routing" in patch:
            rt = patch["routing"]
            if not isinstance(rt, dict):
                raise WorkerError("Invalid routing table.")
            for tier_key, vals in rt.items():
                if tier_key not in {"0", "1", "2", "3"} or not isinstance(vals, list) or not 1 <= len(vals) <= 30:
                    raise WorkerError("Invalid routing entry.")
                for v in vals:
                    orch.validate_pin(v)
            config["routing"] = rt
        if "manual_quotas" in patch:
            mq = patch["manual_quotas"]
            if not isinstance(mq, dict):
                raise WorkerError("Invalid manual quotas.")
            for grp, wins in mq.items():
                if grp not in ("codex", "agy-gemini", "agy-claude") or not isinstance(wins, dict):
                    raise WorkerError("Invalid manual quota group.")
                for wk, amt in wins.items():
                    if wk not in {"5h", "weekly"} or percent(amt) is None:
                        raise WorkerError("Manual quotas must be 0-100 percentages.")
            config["manual_quotas"] = mq
        if "studio" in patch and isinstance(patch["studio"], dict):
            sp = {**DEFAULT_STUDIO_PREFS, **(config.get("studio") or {})}
            incoming = patch["studio"]
            if "default_provider" in incoming:
                if incoming["default_provider"] not in {"auto", "codex", "agy", "agy-gemini", "agy-claude"}:
                    raise WorkerError("Invalid default provider.")
                sp["default_provider"] = incoming["default_provider"]
            if "default_model" in incoming:
                dm = incoming["default_model"]
                if dm is not None:
                    orch.validate_pin(dm)
                sp["default_model"] = dm
            if "default_reasoning" in incoming:
                dr = incoming["default_reasoning"]
                if dr is not None and dr not in {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}:
                    raise WorkerError("Invalid reasoning level.")
                sp["default_reasoning"] = dr
            if "default_permission_mode" in incoming:
                pm = incoming["default_permission_mode"]
                if pm not in DEFAULT_PERMISSION_MODES:
                    raise WorkerError("Invalid default permission mode. Full Access requires per-session confirmation.")
                sp["default_permission_mode"] = pm
            for k, lo, hi in (("context_max_files", 1, 50), ("context_max_chars", 2000, 120000)):
                if k in incoming:
                    v = incoming[k]
                    if type(v) is not int or not lo <= v <= hi:
                        raise WorkerError(f"Invalid {k}.")
                    sp[k] = v
            if "custom_rules" in incoming and isinstance(incoming["custom_rules"], dict):
                allow = [str(x).strip() for x in incoming["custom_rules"].get("allow_paths", []) if str(x).strip()][:30]
                deny = [str(x).strip() for x in incoming["custom_rules"].get("deny_paths", []) if str(x).strip()][:30]
                sp["custom_rules"] = {"allow_paths": allow, "deny_paths": deny}
            if "theme" in incoming and incoming["theme"] in {"auto", "dark", "light"}:
                sp["theme"] = incoming["theme"]
            if "default_execution_mode" in incoming:
                if incoming["default_execution_mode"] not in ("standard", "supervisor"):
                    raise WorkerError("Choose Standard or Supervisor.")
                sp["default_execution_mode"] = incoming["default_execution_mode"]
            if "default_supervisor" in incoming:
                # Provider consent always belongs to an individual session.
                profile = supervisor_config(sp.get("default_supervisor"), incoming["default_supervisor"])
                profile.pop("providers", None)
                sp["default_supervisor"] = profile
            if sp["default_execution_mode"] == "supervisor" and not sp["default_supervisor"].get("model"):
                raise WorkerError("Select a default Supervisor model before opting new sessions into Supervisor.")
            config["studio"] = sp
        orch.save(orch.HOME / "config.json", config)
        return SettingsManager.get_settings(root)

    @staticmethod
    def inspect_extensions(root: Path | None = None) -> dict:
        """Read-only inspection of installed skills and MCP server names (never exposes secrets/tokens)."""
        skills = []
        skill_dirs = [Path.home() / ".agents" / "skills"]
        if root:
            skill_dirs.append(root / ".agents" / "skills")
        seen = set()
        for sdir in skill_dirs:
            if not sdir.is_dir():
                continue
            for item in sorted(sdir.iterdir()):
                if item.is_dir() and (item / "SKILL.md").is_file() and item.name not in seen:
                    seen.add(item.name)
                    scope = "project" if root and sdir == (root / ".agents" / "skills") else "user"
                    skills.append({"name": item.name, "scope": scope, "path": str(item / "SKILL.md")})

        mcp_servers = []
        # Gemini / Antigravity settings (names only, zero secrets)
        for cfg_path, source in (
            (Path.home() / ".gemini" / "settings.json", "antigravity"),
            (Path.home() / ".gemini" / "antigravity-cli" / "settings.json", "antigravity-cli"),
        ):
            if cfg_path.is_file():
                try:
                    data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
                    for name in sorted((data.get("mcpServers") or {}).keys()):
                        mcp_servers.append({"name": name, "source": source, "enabled_in_rza_workers": False})
                except Exception:
                    pass
        codex_cfg = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
        if codex_cfg.is_file():
            try:
                import tomllib
                data = tomllib.loads(codex_cfg.read_text(encoding="utf-8-sig"))
                for name in sorted((data.get("mcp_servers") or {}).keys()):
                    mcp_servers.append({"name": name, "source": "codex", "enabled_in_rza_workers": False})
            except Exception:
                pass
        return {"skills": skills, "mcp_servers": mcp_servers}

    @staticmethod
    def clear_cache() -> dict:
        removed = []
        for pattern in ("cooldown-*.json",):
            for p in orch.RUNTIME.glob(pattern):
                try:
                    p.unlink(missing_ok=True)
                    removed.append(p.name)
                except OSError:
                    pass
        projects_dir = orch.RUNTIME / "projects"
        if projects_dir.is_dir():
            for ctx in projects_dir.glob("*/context.json"):
                try:
                    ctx.unlink(missing_ok=True)
                    removed.append(f"projects/{ctx.parent.name}/context.json")
                except OSError:
                    pass
        return {"cleared": True, "removed": removed, "note": "Context caches and stale cooldowns cleared. Sessions and credentials preserved."}


class StudioControl(LiveControl):
    """Extends LiveControl with interactive pre-write approval support for Ask mode."""

    def __init__(self, emit, session_approved_writes: bool = False, approval_timeout: int = 240):
        super().__init__(emit)
        self.session_approved_writes = session_approved_writes
        self._write_approval_lock = threading.Lock()
        self._write_approval_id: str | None = None
        self._write_approval_event = threading.Event()
        self._write_approval_decision: str | None = None
        self._approval_timeout = approval_timeout
        self.supervisor = None

    def send(self, action, value):
        if self.supervisor and action in {"approval", "steer", "pause", "stop"}:
            return self.supervisor.action(action, value)
        return super().send(action, value)

    def request_write_approval(self, task: str, root: str) -> str:
        if self.session_approved_writes:
            return "session"
        req_id = f"write-{uuid.uuid4().hex[:8]}"
        with self._write_approval_lock:
            self._write_approval_id = req_id
            self._write_approval_decision = None
            self._write_approval_event.clear()
        self.emit(
            "approval",
            f"Workspace write approval requested · {root}\nTask: {task[:280]}",
            {"approval_id": req_id, "choices": ["once", "session", "deny", "cancel"], "kind": "workspace_write"},
        )
        deadline = time.monotonic() + self._approval_timeout
        while not self._write_approval_event.wait(timeout=0.15):
            if self.stop.is_set() or time.monotonic() >= deadline:
                with self._write_approval_lock:
                    self._write_approval_id = None
                self.emit("approval-resolved", f"{req_id} · cancelled", {"approval_id": req_id})
                return "cancel"
        decision = self._write_approval_decision or "deny"
        if decision == "session":
            self.session_approved_writes = True
        self.emit("approval-resolved", f"{req_id} · {decision}", {"approval_id": req_id})
        if decision == "cancel":
            self.halt("task cancelled")
        return decision

    def resolve_any_approval(self, approval_id: str, choice: str) -> bool:
        with self._write_approval_lock:
            if self._write_approval_id and str(self._write_approval_id) == str(approval_id):
                self._write_approval_decision = choice
                self._write_approval_id = None
                self._write_approval_event.set()
                return True
        return self.send("approval", (approval_id, choice))


class StudioEngine:
    """Central Relay AI Studio controller shared by Studio JSON-RPC server and ACP server."""

    def __init__(self, cwd: Path | None = None, client_factory=None, event_callback=None):
        self.config = orch.settings()
        ensure_git_configured(self.config)
        self.native_adapters = client_factory is None
        self.cwd = (cwd or Path.cwd()).resolve()
        self.root = orch.project_root(self.cwd)
        self.client_factory = client_factory or (lambda cfg: Clients(cfg["paths"], orch.HOME))
        self.event_callback = event_callback or (lambda event: None)
        self.sessions = SessionStore()
        self.attachments = AttachmentManager()
        self._lock = threading.RLock()
        self._active_runs: dict[str, dict] = {}
        self._session_write_grants: set[str] = set()
        self._usage_pending: set[str] = set()
        self._usage_thread: threading.Thread | None = None
        self._closing = False

    def set_workspace(self, cwd: str | Path) -> dict:
        target = Path(cwd).resolve()
        if not target.is_dir():
            raise WorkerError(f"Workspace directory does not exist: {cwd}")
        with self._lock:
            if self._active_runs and target != self.cwd:
                raise WorkerError("Stop or finish the active task before switching workspaces.")
            self.cwd = target
            self.root = orch.project_root(target)
        return {"cwd": str(self.cwd), "project_root": str(self.root)}

    def emit_event(self, session_id: str, event_type: str, payload: dict) -> None:
        try:
            self.event_callback({
                "session_id": session_id,
                "type": event_type,
                "timestamp": utc_now(),
                **payload,
            })
        except Exception:
            pass

    def get_catalog(self, refresh: bool = False, providers: tuple[str, ...] | None = None,
                    force: bool = True) -> dict:
        """Read the shared catalog and optionally check authenticated provider quota."""
        self.config = orch.settings()
        ttl = self.config.get("quota_cache_seconds", 300)
        cached = (orch.collect_catalog(self.config, self.client_factory(self.config), refresh=force,
                                       providers=providers) if refresh else orch.read_catalog())
        if self.native_adapters:
            cached = orch.account_catalog(cached, for_display=True, ttl=ttl)
        quotas, metadata = quota_view(cached, self.config)

        # Group models by slug with exact discovered efforts
        grouped_models = {}
        families = {}
        for item in cached.get("models", []):
            model = Model(**item)
            key = (item["provider"], item["slug"])
            entry = grouped_models.setdefault(key, {
                "provider": item["provider"],
                "slug": item["slug"],
                "group": model.group,
                "efforts": [],
            })
            if item["effort"] not in entry["efforts"]:
                entry["efforts"].append(item["effort"])
            family = families.setdefault((model.provider, model.family), {
                "provider": model.provider, "family": model.family, "group": model.group, "efforts": {},
            })
            family["efforts"][model.effort] = model.slug

        return {
            "fetched": display_time(cached.get("fetched")) if cached.get("fetched") else None,
            "fetched_epoch": cached.get("fetched", 0),
            "providers": dict(cached.get("providers", {})),
            "models": list(grouped_models.values()),
            "model_families": list(families.values()),
            "effort_order": list(EFFORT_ORDER),
            "raw_models": list(cached.get("models", [])),
            "quotas": quotas,
            "usage": metadata,
            "usage_timezone": "Asia/Baku",
            "routing_quotas": routing_quotas(cached, self.config),
            "weekly_reserve_percent": self.config.get("weekly_reserve_percent", 15),
            "accounts": {p: {"identity": "verified" if a.get("verified_in_process") else
                                         "previous observation" if a.get("fingerprint") else "unavailable",
                             "label": a.get("fingerprint", "")[:8] if a.get("fingerprint") else "",
                             "checked_at": display_time(a.get("checked_at"))}
                         for p, a in cached.get("accounts", {}).items()},
        }

    def queue_usage_refresh(self, session_id: str, providers=PROVIDERS) -> None:
        """Coalesce lifecycle checks without blocking prompts or approval responses."""
        with self._lock:
            if self._closing:
                return
            client = self.client_factory(self.config)
            self._usage_pending.update(p for p in providers if callable(getattr(client, f"discover_{p}", None)))
            if not self._usage_pending or self._usage_thread is not None:
                return

            def refresh():
                while True:
                    with self._lock:
                        if self._closing or not self._usage_pending:
                            self._usage_thread = None
                            return
                        targets = tuple(self._usage_pending)
                        self._usage_pending.clear()
                    try:
                        data = self.get_catalog(refresh=True, providers=targets)
                        self.emit_event(session_id, "quota_update", {"quotas": data["quotas"], "usage": data["usage"]})
                    except (OSError, WorkerError, ValueError):
                        continue

            self._usage_thread = threading.Thread(target=refresh, name="rza-usage-refresh", daemon=True)
            self._usage_thread.start()

    def get_or_create_session(self, session_id: str | None = None) -> dict:
        if session_id:
            s = self.sessions.get(self.root, session_id)
            if s:
                return s
        existing = self.sessions.list(self.root, include_archived=False)
        if existing:
            s = self.sessions.get(self.root, existing[0]["id"])
            if s:
                return s
        prefs = SettingsManager.get_settings(self.root)["studio"]
        return self.sessions.create(self.root, self.cwd, "New Session", prefs)

    def set_session_config(self, session_id: str, updates: dict) -> dict:
        session = self.sessions.get(self.root, session_id)
        if not session:
            raise WorkerError("Session not found.")
        previous_selection = (session.get("provider_scope"), session.get("model"))
        catalog = self.get_catalog(refresh=False)
        raw_models = catalog["raw_models"]
        models_by_pin = {model.pin: model for model in (Model(**item) for item in raw_models)}

        if "provider_scope" in updates:
            ps = updates["provider_scope"]
            if ps not in {"auto", "codex", "agy", "agy-gemini", "agy-claude"}:
                raise WorkerError(f"Unsupported provider scope: {ps}")
            session["provider_scope"] = ps
            if ps != "auto" and session.get("model"):
                m_prov = session["model"].split(":")[0]
                m_group = "codex" if m_prov == "codex" else ("agy-claude" if ":claude-" in session["model"] else "agy-gemini")
                if ps in {"codex", "agy"} and m_prov != ps:
                    session["model"] = None
                elif ps in {"agy-gemini", "agy-claude"} and m_group != ps:
                    session["model"] = None
                if session["model"] is None:
                    session.update(reasoning=None, effort_auto=False)

        if "model" in updates:
            val = updates["model"]
            if val in (None, "", "auto"):
                session.update(model=None, reasoning=None, effort_auto=False)
            else:
                if not isinstance(val, str):
                    raise WorkerError("Invalid model selection.")
                if val.count(":") == 1:
                    # provider:slug without effort -> pick matching effort or default
                    prov, slug = val.split(":", 1)
                    matching = [m for m in models_by_pin.values() if m.provider == prov and
                                (m.slug == slug or m.family == slug)]
                    if not matching:
                        raise WorkerError(f"Model '{val}' is not in the discovered account catalog.")
                    wanted_effort = updates.get("reasoning") or session.get("reasoning")
                    chosen = next((m for m in matching if m.effort == wanted_effort),
                                  min(matching, key=lambda m: EFFORT_ORDER.index(m.effort)))
                else:
                    orch.validate_pin(val)
                    if val not in models_by_pin:
                        raise WorkerError(f"Model '{val}' is not in the discovered account catalog.")
                    chosen = models_by_pin[val]
                session.update(model=chosen.pin, reasoning=chosen.effort, effort_auto=False,
                               provider_scope=chosen.group)

        if "reasoning" in updates:
            raw_effort = updates["reasoning"]
            effort = str(raw_effort).lower().strip() if raw_effort is not None else "auto"
            if effort in {"auto", ""}:
                session.update(reasoning=None, effort_auto=bool(session.get("model")))
            else:
                matched = next((m for m in session_models(raw_models, session) if m.effort == effort), None)
                if not matched:
                    raise WorkerError(f"Reasoning effort '{effort}' is unavailable for this model or provider selection.")
                if session.get("model"):
                    session["model"] = matched.pin
                session.update(reasoning=effort, effort_auto=False)

        if "permission_mode" in updates:
            pm = updates["permission_mode"]
            if pm not in VALID_PERMISSION_MODES:
                raise WorkerError(f"Unsupported permission mode: {pm}")
            if pm == FULL_ACCESS_MODE:
                if reason := full_access_unavailable(session):
                    raise WorkerError(reason)
                if updates.get("confirm_full_access") is not True and not (
                        session.get("permission_mode") == pm and session.get("full_access_confirmed") is True):
                    raise WorkerError("Explicit confirmation is required. Select Full Access in the Relay Studio Access menu.")
                session["full_access_confirmed"] = True
            else:
                session.pop("full_access_confirmed", None)
            session["permission_mode"] = pm

        if "custom_rules" in updates and isinstance(updates["custom_rules"], dict):
            session["custom_rules"] = {
                "allow_paths": [str(x) for x in updates["custom_rules"].get("allow_paths", [])][:30],
                "deny_paths": [str(x) for x in updates["custom_rules"].get("deny_paths", [])][:30],
            }

        if "allow_cross_provider" in updates:
            if type(updates["allow_cross_provider"]) is not bool:
                raise WorkerError("Cross-provider consent must be explicitly true or false.")
            session["allow_cross_provider"] = updates["allow_cross_provider"]

        if "execution_mode" in updates:
            mode = updates["execution_mode"]
            if mode not in ("standard", "supervisor"):
                raise WorkerError("Choose Standard or Supervisor.")
            session["execution_mode"] = mode
        if "supervisor" in updates:
            config = supervisor_config(session.get("supervisor"), updates["supervisor"])
            if config.get("model") and "model" in updates["supervisor"] and config["model"] not in models_by_pin:
                raise WorkerError("Supervisor model or effort is not in the discovered catalog.")
            session["supervisor"] = config
        if session.get("permission_mode") == FULL_ACCESS_MODE and (
                {"permission_mode", "execution_mode", "supervisor"}.intersection(updates)) and full_access_unavailable(session):
            raise WorkerError(AGY_FULL_ACCESS_LIMIT)

        with self._lock:
            protective = {"permission_mode", "execution_mode", "supervisor", "allow_cross_provider"}
            if protective.intersection(updates) and session_id in self._active_runs:
                raise WorkerError("Pause or finish the current task before changing execution settings.")
            self.sessions.save_session(self.root, session)
        self.emit_event(session_id, "session_update", {"session": self._public_session(session)})
        if previous_selection != (session.get("provider_scope"), session.get("model")):
            scope = session.get("provider_scope", "auto")
            providers = ("codex",) if scope == "codex" else ("agy",) if scope.startswith("agy") else PROVIDERS
            self.queue_usage_refresh(session_id, providers)
        return session

    def _public_session(self, session: dict) -> dict:
        return {
            "id": session["id"],
            "title": session["title"],
            "cwd": session["cwd"],
            "project_root": session["project_root"],
            "created": session["created"],
            "updated": session["updated"],
            "archived": session.get("archived", False),
            "provider_scope": session.get("provider_scope", "auto"),
            "model": session.get("model"),
            "reasoning": session.get("reasoning"),
            "effort_auto": bool(session.get("effort_auto")),
            "permission_mode": session.get("permission_mode", "ask"),
            "custom_rules": session.get("custom_rules", {"allow_paths": [], "deny_paths": []}),
            "allow_cross_provider": bool(session.get("allow_cross_provider", False)),
            "execution_mode": session.get("execution_mode", "standard"),
            "supervisor": session.get("supervisor", {}),
            "revision": session.get("revision", 0),
            "checkpoints": session.get("checkpoints", []),
            "reviewed_files": session.get("reviewed_files", []),
            "message_count": len(session.get("messages", [])),
        }

    def get_workers_snapshot(self, session_id: str | None = None) -> list[dict]:
        workers = []
        with self._lock:
            for sid, run in self._active_runs.items():
                if session_id and sid != session_id:
                    continue
                for w in run.get("workers", {}).values():
                    workers.append({
                        **w,
                        "session_id": sid,
                        "task": run.get("task", ""),
                        "active": w.get("status") in {"starting", "running"},
                        "elapsed_seconds": round(time.monotonic() - run["started_mono"], 1),
                    })
        # Also include last persisted workers from current project's task.json when idle
        directory = orch.directory_for(self.root)
        task_state = orch.load(directory / "task.json", {}) or {}
        active_ids = {w["id"] for w in workers}
        for w in reversed(task_state.get("workers", [])[-8:]):
            if w.get("id") not in active_ids:
                workers.append({
                    **w,
                    "session_id": session_id or "",
                    "task": task_state.get("task", ""),
                    "active": False,
                })
        return workers

    def steer_worker(self, session_id: str, text: str) -> dict:
        cleaned = orch.validated_task(text)
        with self._lock:
            run = self._active_runs.get(session_id)
        if not run or not run.get("control"):
            raise WorkerError("No active worker in this session to steer.")
        if run["control"].supervisor:
            run["control"].send("steer", cleaned)
            return {"queued": True, "at_safe_point": True}
        worker = next(reversed(run["workers"].values()), {})
        if worker.get("provider") != "codex" or run["approvals"]:
            return {"queued": False, "followup": True}
        ok = run["control"].send("steer", cleaned)
        if not ok:
            raise WorkerError("Worker steering queue is full.")
        self.emit_event(session_id, "control", {"text": f"Steering message queued: {cleaned}"})
        return {"queued": True}

    def stop_worker(self, session_id: str, reason: str = "worker stopped") -> dict:
        with self._lock:
            run = self._active_runs.get(session_id)
        if not run or not run.get("control"):
            return {"stopped": False, "message": "No active worker in this session."}
        run["control"].halt(reason)
        self.emit_event(session_id, "control", {"text": f"Stop requested ({reason})."})
        return {"stopped": True, "reason": reason}

    def cancel_session(self, session_id: str) -> dict:
        return self.stop_worker(session_id, reason="task cancelled")

    def supervisor_action(self, session_id, action, value=None):
        with self._lock:
            run = self._active_runs.get(session_id)
        if not run or not run["control"].supervisor:
            raise WorkerError("No active Supervisor for this session.")
        if action == "steer":
            value = orch.validated_task(value)
        if action not in {"steer", "pause", "stop"}:
            raise WorkerError("Unknown Supervisor action.")
        return {"accepted": run["control"].send(action, value)}

    def edit_checkpoint(self, session_id, task_id, subtask_id, updates):
        if not isinstance(updates, dict) or not updates or set(updates) - {"retry", "model"}:
            raise WorkerError("Invalid checkpoint update.")
        directory = orch.directory_for(self.root)
        with ProjectLock(directory / "task.lock"):
            journal = TaskJournal(directory)
            task = journal.get(task_id, session_id, unfinished=True)
            if not task or task.get("execution_mode") != "supervisor":
                raise WorkerError("Select a paused Supervisor checkpoint in this session.")
            node = next((n for n in task["supervisor_plan"]["subtasks"] if n["id"] == subtask_id), None)
            if not node or node["status"] not in {"queued", "failed", "blocked"}:
                raise WorkerError("Only queued, failed or blocked subtasks may be reassigned or retried.")
            if "model" in updates:
                model = next((Model(**m) for m in self.get_catalog()["raw_models"]
                              if Model(**m).pin == updates["model"]), None)
                if model is None:
                    raise WorkerError("Unknown model or effort.")
                session = self.sessions.get(self.root, session_id)
                settings = session.get("supervisor") or {}
                allowed = {str(settings.get("model") or "").split(":")[0]}
                if session.get("allow_cross_provider"):
                    allowed.update(settings.get("providers", []))
                if model.provider not in allowed or ("terminal" in node["required_capabilities"] and model.provider != "codex"):
                    raise WorkerError("Reassignment violates provider consent or capabilities.")
                node.update(selected_provider=model.provider, selected_model=model.slug, selected_effort=model.effort)
            if updates.get("retry") is True and node["status"] != "queued":
                node.update(status="queued", retry_count=node["retry_count"] + 1)
            task["updated"] = utc_now()
            journal.save(task)
            current = orch.load(directory / "task.json", {}) or {}
            if current.get("id") == task_id:
                orch.save(directory / "task.json", task)
            return {"task_id": task_id, "plan": task["supervisor_plan"]}

    def resolve_approval(self, session_id: str, approval_id: str, choice: str) -> dict:
        if choice not in {"once", "session", "deny", "cancel"}:
            raise WorkerError("Approval choice must be once, session, deny, or cancel.")
        with self._lock:
            run = self._active_runs.get(session_id)
            pending = run["approvals"].get(str(approval_id)) if run else None
            if not pending or choice not in pending["choices"]:
                raise WorkerError("This approval request or decision is no longer available.")
            ctrl: StudioControl = run["control"]
        if not ctrl.resolve_any_approval(pending["id"], choice):
            raise WorkerError("Approval queue unavailable.")
        with self._lock:
            run["approvals"].pop(str(approval_id), None)
            if choice == "session" and pending["kind"] == "workspace_write":
                self._session_write_grants.add(session_id)
        return {"resolved": True, "approval_id": approval_id, "choice": choice}

    def handle_slash_command(self, session: dict, raw_text: str) -> dict | None:
        """Execute local slash commands in zero AI tokens, or translate task commands (/review, /test, /resume)."""
        stripped = raw_text.strip()
        if not stripped.startswith("/"):
            return None
        parts = stripped.split(None, 1)
        cmd = parts[0][1:].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        sid = session["id"]

        if cmd == "help":
            lines = ["### Relay AI Studio Commands", ""]
            for c in SLASH_COMMANDS:
                lines.append(f"- **`/{c['name']}`** (`{c['usage']}`) — {c['description']}")
            return {"handled": True, "markdown": "\n".join(lines)}

        if cmd == "model":
            if not arg:
                cat = self.get_catalog(refresh=False)
                lines = [
                    f"**Current scope:** `{session.get('provider_scope', 'auto')}` · **Pinned model:** `{session.get('model') or 'automatic'}`",
                    "",
                    "Available discovered account models:",
                ]
                for m in cat["models"]:
                    lines.append(f"- `{m['provider']}:{m['slug']}` ({m['group']}) — efforts: {', '.join(m['efforts'])}")
                return {"handled": True, "markdown": "\n".join(lines)}
            if arg in {"auto", "codex", "agy", "agy-gemini", "agy-claude"}:
                self.set_session_config(sid, {"provider_scope": arg, "model": None})
                return {"handled": True, "markdown": f"Switched provider routing to **`{arg}`** (automatic model selection)."}
            self.set_session_config(sid, {"model": arg})
            return {"handled": True, "markdown": f"Pinned model to **`{session['model']}`**."}

        if cmd == "reasoning":
            if not arg:
                return {"handled": True, "markdown": f"Current reasoning effort: **`{session.get('reasoning') or 'auto'}`**. Use `/reasoning low|medium|high|xhigh|max`."}
            self.set_session_config(sid, {"reasoning": arg})
            updated = self.sessions.get(self.root, sid) or session
            return {"handled": True, "markdown": f"Reasoning effort set to **`{updated.get('reasoning') or 'auto'}`**."}

        if cmd == "permissions":
            if not arg:
                lines = [f"Current permission mode: **`{session.get('permission_mode', 'ask')}`**", ""]
                for pm in PERMISSION_MODES:
                    lines.append(f"- `{pm['id']}` — {pm['description']}")
                return {"handled": True, "markdown": "\n".join(lines)}
            self.set_session_config(sid, {"permission_mode": arg})
            return {"handled": True, "markdown": f"Permission mode changed to **`{arg}`**."}

        if cmd == "agents":
            workers = self.get_workers_snapshot(sid)
            if not workers:
                return {"handled": True, "markdown": "No active or recent workers in this project.", "ui_action": "open_tab:agents"}
            lines = ["### Workers", ""]
            for w in workers:
                lines.append(
                    f"- **{w.get('role', 'Worker')}** (`{w.get('provider')}:{w.get('slug')}/{w.get('effort')}`) — "
                    f"status: `{w.get('status')}`"
                )
            return {"handled": True, "markdown": "\n".join(lines), "ui_action": "open_tab:agents"}

        if cmd == "status":
            cat = self.get_catalog(refresh=False)
            workers = [w for w in self.get_workers_snapshot(sid) if w.get("active")]
            lines = [
                "### Relay AI Studio Status",
                f"- **Project:** `{self.root}`",
                f"- **Session:** `{session['title']}` (`{sid}`)",
                f"- **Provider / Model:** `{session.get('provider_scope', 'auto')}` / `{session.get('model') or 'auto'}`",
                f"- **Permission Mode:** `{session.get('permission_mode', 'ask')}`",
                f"- **Active Workers:** {len(workers)}",
                f"- **Providers:** " + ", ".join(f"{k}: `{v}`" for k, v in cat["providers"].items()),
            ]
            return {"handled": True, "markdown": "\n".join(lines)}

        if cmd == "usage":
            cat = self.get_catalog(refresh=arg == "refresh")
            lines = ["### Usage and quota (Asia/Baku)", ""]
            for grp, label in (("codex", "Codex"), ("agy-gemini", "Antigravity Gemini"), ("agy-claude", "Antigravity Claude/GPT")):
                meta = cat["usage"][grp]
                lines.append(f"- **{label}** · {meta['status']} · Updated: {meta['last_updated'] or 'unknown'}")
                for key, bucket in cat["quotas"][grp].items():
                    usage = (f"{bucket['used']:g}% used · {bucket['remaining']:g}% remaining"
                             if bucket["remaining"] is not None else "unknown")
                    lines.append(f"  - {bucket['label'] or key} · {bucket['status']} · {usage} · Reset: {bucket['reset'] or 'unknown'}")
            lines.append(f"\nWeekly reserve threshold: `{cat['weekly_reserve_percent']}%`")
            return {"handled": True, "markdown": "\n".join(lines), "ui_action": "open_tab:usage"}

        if cmd == "plan":
            if not arg:
                raise WorkerError("Usage: `/plan <task description>`")
            task = orch.validated_task(arg)
            tier = orch.tier_for(task)
            cat = self.get_catalog(refresh=False)
            models = [Model(**m) for m in cat["raw_models"]]
            ps = session.get("provider_scope", "auto")
            groups = {ps} if ps in {"agy-gemini", "agy-claude"} else None
            allowed = {"agy"} if groups else ({ps} if ps != "auto" else set(PROVIDERS))
            if session.get("permission_mode") == FULL_ACCESS_MODE:
                if reason := full_access_unavailable(session):
                    raise WorkerError(reason)
                allowed &= {"codex"}
            request = session_model_route(session)
            overrides = [request["pin"]] if request["pin"] else self.config.get("routing", {}).get(str(tier))
            allowed = {p for p in allowed if cat["providers"].get(p, "available") == "available"}
            picked = route(models, tier, cat["routing_quotas"], self.config["weekly_reserve_percent"], set(),
                           allowed, overrides, larger=tier >= 2, groups=groups,
                           effort=request["reasoning"] if not request["pin"] else None, family=request["model_family"])
            route_str = f"`{picked.provider}:{picked.slug}` (effort: `{picked.effort}`)" if picked else "unavailable in current catalog/quota"
            stages = ["1. Architect (read-only plan)"] if tier >= 2 else []
            full_access = session.get("permission_mode") == FULL_ACCESS_MODE and session.get("full_access_confirmed") is True
            local_delete = full_access and orch.local_delete_target(task, self.root)
            if not local_delete and (orch.ACTION.search(task) or (full_access and orch.SENSITIVE_ACTION.search(task))):
                stages.append("Human approval gate (destructive/remote action blocked)")
            else:
                stages.append(f"{len(stages) + 1}. {orch.role_for(task, tier)}")
                if tier == 3:
                    stages.append(f"{len(stages) + 1}. Security Reviewer (read-only)")
            md = f"### Local Route Preview (0 tokens)\n- **Tier:** {tier}\n- **Selected Model:** {route_str}\n- **Stages:**\n" + "\n".join(f"  - {s}" for s in stages)
            return {"handled": True, "markdown": md}

        if cmd == "diff":
            diff = GitDiffManager.get_changes(self.root)
            if not diff["files"]:
                return {"handled": True, "markdown": f"### Git Diff\n{diff['summary']}", "ui_action": "open_tab:diff"}
            lines = [f"### Git Diff — {diff['summary']}", ""]
            for f in diff["files"][:20]:
                lines.append(f"- `{f['status']}` **{f['path']}** (`+{f['added']}` / `-{f['removed']}`)")
            return {"handled": True, "markdown": "\n".join(lines), "ui_action": "open_tab:diff", "diff": diff}

        if cmd == "context":
            if arg:
                matches = ContextManager.search_mentions(self.root, arg, limit=25)
                lines = [f"### Context matches for `{arg}`", ""] + [f"- `{m['label']}` ({m['kind']})" for m in matches]
                return {"handled": True, "markdown": "\n".join(lines)}
            tree = ContextManager.list_tree(self.root, self.root, max_entries=60, max_depth=3)
            lines = [f"### Project Context (`{self.root}`)", "", "```text", *tree, "```"]
            return {"handled": True, "markdown": "\n".join(lines)}

        if cmd == "attach":
            if not arg:
                return {"handled": True, "markdown": "Select a file, folder, image, or PDF using the Attach button, drag-and-drop, or `Ctrl+V`.", "ui_action": "open_attach_picker"}
            att = self.attachments.ingest(sid, self.root, {"path": arg})
            return {"handled": True, "markdown": f"Attached **`{att['name']}`** (`{att['mime_type']}`, {att['size']} bytes).", "attachment": att}

        if cmd == "new":
            prefs = SettingsManager.get_settings(self.root)["studio"]
            new_sess = self.sessions.create(self.root, self.cwd, arg or "New Session", prefs)
            return {"handled": True, "markdown": f"Created new session **`{new_sess['title']}`** (`{new_sess['id']}`).", "new_session": new_sess}

        if cmd == "history":
            items = self.sessions.list(self.root, include_archived=True, query=arg)
            if not items:
                return {"handled": True, "markdown": "No matching sessions found."}
            lines = ["### Conversation History", ""]
            for it in items[:20]:
                arch = " *(archived)*" if it["archived"] else ""
                lines.append(f"- **`{it['title']}`** (`{it['id']}`){arch} — {it['message_count']} msgs · updated {it['updated']}")
            return {"handled": True, "markdown": "\n".join(lines), "ui_action": "open_history"}

        if cmd == "export":
            fmt = "json" if arg.lower() == "json" else "markdown"
            out = self.sessions.export(self.root, sid, fmt)
            return {"handled": True, "markdown": f"Exported session to **`{out['path']}`** (`{fmt}`).", "export": out}

        if cmd == "cancel":
            res = self.cancel_session(sid)
            return {"handled": True, "markdown": "Cancellation requested." if res.get("stopped") else "No active task to cancel."}

        if cmd == "settings":
            st = SettingsManager.get_settings(self.root)
            md = (
                f"### Settings\n"
                f"- **Max Invocations:** `{st['max_invocations']}`\n"
                f"- **Timeout:** `{st['timeout_seconds']}s`\n"
                f"- **Weekly Reserve:** `{st['weekly_reserve_percent']}%`\n"
                f"- **Default Permission Mode:** `{st['studio']['default_permission_mode']}`\n"
                f"- **Installed Skills:** {len(st['extensions']['skills'])}\n"
                f"- **Detected MCP Servers (disabled in workers):** {len(st['extensions']['mcp_servers'])}"
            )
            return {"handled": True, "markdown": md, "ui_action": "open_tab:settings"}

        if cmd == "review":
            focus = arg or "current uncommitted Git changes for bugs, security issues, and regressions"
            return {"handled": False, "override_task": f"Review {focus}. Report concrete findings and files.", "force_read_only": True}

        if cmd == "test":
            target = arg or "relevant tests for this project"
            return {"handled": False, "override_task": f"Run or verify focused tests for {target} and report exact checks."}

        if cmd == "resume":
            return {"handled": False, "resume": True, "task_id": safe_id(arg) if arg else None}

        return {"handled": True, "markdown": f"Unknown command `/{cmd}`. Use `/help` to list all working commands."}

    def run_prompt(
        self,
        session_id: str,
        prompt_text: str,
        attachments: list[dict] | None = None,
        extra_context: dict | None = None,
        resume: bool = False,
        blocking: bool = False,
        task_id: str | None = None,
    ) -> dict:
        """Process a user prompt (or slash command) using the shared Orchestrator Scheduler."""
        session = self.sessions.get(self.root, session_id)
        if not session:
            raise WorkerError("Session not found.")

        # Validate & ingest attachments first (never silently discard unsupported attachments!)
        if orch.private(prompt_text):
            raise WorkerError("Remove credentials or identifiable clinical information from the task.")
        if attachments and (not isinstance(attachments, list) or len(attachments) > 12):
            raise WorkerError("Attach at most 12 files or folders per prompt.")
        ingested = [self.attachments.resolve(session_id, self.root, raw_att) for raw_att in (attachments or [])]

        # Check slash commands
        slash = self.handle_slash_command(session, prompt_text) if not resume else None
        if slash and slash.get("handled"):
            session = self.sessions.get(self.root, session_id) or session
            now = utc_now()
            user_msg = {"id": uuid.uuid4().hex[:10], "role": "user", "text": prompt_text, "timestamp": now, "attachments": ingested}
            asst_msg = {"id": uuid.uuid4().hex[:10], "role": "assistant", "text": slash["markdown"], "timestamp": now, "local_command": True}
            session["messages"].extend([user_msg, asst_msg])
            self.sessions.save_session(self.root, session)
            self.emit_event(session_id, "message_chunk", {"text": slash["markdown"], "done": True, "local_command": True})
            self.emit_event(session_id, "turn_complete", {
                "stop_reason": "end_turn",
                "summary": slash["markdown"],
                "local_command": True,
                "ui_action": slash.get("ui_action"),
                "attachment": slash.get("attachment"),
                "new_session": slash.get("new_session"),
                "export": slash.get("export"),
            })
            return {"status": "completed", "local": True, "markdown": slash["markdown"], **slash}

        if slash and slash.get("resume"):
            resume = True
            task_id = slash.get("task_id")
        effective_prompt = (slash or {}).get("override_task") or prompt_text
        force_read_only = bool((slash or {}).get("force_read_only"))

        if not resume:
            effective_prompt = orch.validated_task(effective_prompt)

        # Auto-title new session from first real prompt
        if session.get("title") == "New Session" and not session.get("messages") and effective_prompt:
            session["title"] = effective_prompt.splitlines()[0].strip()[:64]

        # Resolve @mentions and extra_context safely
        ctx_bundle = self._build_context_bundle(effective_prompt, extra_context)

        user_msg = {
            "id": uuid.uuid4().hex[:10],
            "role": "user",
            "text": prompt_text or "/resume",
            "timestamp": utc_now(),
            "attachments": [{k: v for k, v in a.items() if k != "preview_data_url"} for a in ingested],
            "context_summary": list(ctx_bundle.keys()),
        }
        with self._lock:
            if session_id in self._active_runs:
                raise WorkerError("A task is already running in this session. Steer or cancel it first.")
            latest = self.sessions.get(self.root, session_id)
            if not latest:
                raise WorkerError("Session not found.")
            if latest.get("permission_mode") != session.get("permission_mode") or (
                    latest.get("full_access_confirmed") != session.get("full_access_confirmed")):
                raise WorkerError("The session permission changed. Send the prompt again with the updated mode.")
            session["messages"].append(user_msg)
            self.sessions.save_session(self.root, session)
            control = StudioControl(
                emit=lambda kind, text, fields: self._on_scheduler_event(session_id, kind, text, fields),
                session_approved_writes=session_id in self._session_write_grants,
                approval_timeout=self.config["timeout_seconds"],
            )
            run_entry = {
                "control": control,
                "started_mono": time.monotonic(),
                "task": effective_prompt,
                "workers": {},
                "approvals": {},
                "chunks": [],
                "tool_calls": [],
                "plan_steps": [],
                "checks": [],
                "result_summary": None,
                "error": None,
                "checkpoint": None,
                "stop_reason": "end_turn",
                "done": threading.Event(),
            }
            self._active_runs[session_id] = run_entry

        def runner():
            code = 2
            try:
                code = self._execute_orchestrator_run(
                    session, effective_prompt, ingested, ctx_bundle, control, resume, force_read_only, task_id
                )
                if code == 0:
                    run_entry["stop_reason"] = "end_turn"
                elif control.stop.is_set() and control.stop_reason == "task cancelled":
                    run_entry["stop_reason"] = "cancelled"
                else:
                    run_entry["stop_reason"] = "paused"
            except (WorkerError, OSError, ValueError) as exc:
                run_entry["error"] = str(exc)
                run_entry["stop_reason"] = "cancelled" if control.stop.is_set() else "error"
                self.emit_event(session_id, "error", {"text": str(exc)})
            finally:
                try:
                    result_event = finalize(code)
                except Exception:
                    run_entry["error"] = "Could not finalize the Studio session."
                    run_entry["stop_reason"] = "error"
                    self.emit_event(session_id, "error", {"text": run_entry["error"]})
                    result_event = {"stop_reason": "error", "code": 2}
                with self._lock:
                    self._active_runs.pop(session_id, None)
                self.emit_event(session_id, "turn_complete", result_event)
                run_entry["done"].set()
                providers = {w["provider"] for w in run_entry["workers"].values() if w.get("provider")}
                if providers:
                    self.queue_usage_refresh(session_id, providers)

        def finalize(code):
            diff_data = GitDiffManager.get_changes(self.root)
            summary = run_entry["result_summary"] or run_entry["error"] or (
                "Task cancelled." if run_entry["stop_reason"] == "cancelled" else "Task stopped."
            )
            with self._lock:
                latest_session = self.sessions.get(self.root, session_id) or session
                latest_session["messages"].append({
                    "id": uuid.uuid4().hex[:10], "role": "assistant", "text": summary,
                    "timestamp": utc_now(), "tool_calls": run_entry["tool_calls"][-30:],
                    "plan": run_entry["plan_steps"], "checks": run_entry["checks"],
                    "stop_reason": run_entry["stop_reason"], "workers": list(run_entry["workers"].values()),
                })
                self.sessions.save_session(self.root, latest_session)
                if run_entry["stop_reason"] != "end_turn":
                    self.sessions.add_checkpoint(self.root, latest_session, summary, run_entry.get("checkpoint"))
            self.emit_event(session_id, "diff_update", {"diff": diff_data})
            self.emit_event(session_id, "session_update", {"session": self._public_session(latest_session)})
            return {"stop_reason": run_entry["stop_reason"], "summary": summary,
                    "checks": run_entry["checks"], "plan": run_entry["plan_steps"], "diff": diff_data, "code": code}

        thread = threading.Thread(target=runner, name=f"relay-studio-{session_id[:8]}", daemon=True)
        thread.start()
        if blocking:
            run_entry["done"].wait()
            return {
                "status": "completed" if run_entry["stop_reason"] == "end_turn" else run_entry["stop_reason"],
                "stop_reason": run_entry["stop_reason"],
                "summary": run_entry["result_summary"] or run_entry["error"] or "",
                "checks": run_entry["checks"],
                "plan": run_entry["plan_steps"],
            }
        return {"status": "started", "session_id": session_id}

    def _build_context_bundle(self, prompt_text: str, extra_context: dict | None) -> dict:
        bundle: dict = {}
        ec = extra_context or {}
        if ec.get("active_file"):
            af = str(ec["active_file"])
            try:
                p = Path(af).resolve()
                if is_safe_project_path(self.root, p):
                    bundle["active_file"] = p.relative_to(self.root.resolve()).as_posix()
            except (OSError, ValueError):
                pass
        if ec.get("selection") and isinstance(ec["selection"], str):
            sel = ec["selection"][:8000]
            if not orch.private(sel):
                bundle["selected_code"] = sel
        if ec.get("terminal_output") and ec.get("terminal_permitted") and isinstance(ec["terminal_output"], str):
            term = ec["terminal_output"][-4000:]
            if not orch.private(term):
                bundle["terminal_context"] = term
        # Resolve @mentions in prompt text
        mentions = re.findall(r"@([a-zA-Z0-9_./\\-]+)", prompt_text)
        mentioned_files = {}
        for m in mentions[:8]:
            if m == "git-diff":
                diff = GitDiffManager.get_changes(self.root)
                bundle["git_diff_summary"] = diff["summary"]
                bundle["git_changed_files"] = [f["path"] for f in diff["files"][:12]]
            elif m == "project-tree":
                bundle["project_tree"] = ContextManager.list_tree(self.root, self.root, max_entries=80, max_depth=3)
            elif m not in {"active-file", "selection", "terminal"}:
                candidate = (self.root / m).resolve()
                if is_safe_project_path(self.root, candidate):
                    rel = candidate.relative_to(self.root.resolve()).as_posix()
                    if candidate.is_file():
                        try:
                            mentioned_files[rel] = ContextManager.read_safe_file(self.root, rel, max_chars=8000)
                        except WorkerError:
                            pass
                    elif candidate.is_dir():
                        mentioned_files[rel + "/"] = ContextManager.list_tree(candidate, self.root, max_entries=50, max_depth=3)
        if mentioned_files:
            bundle["mentions"] = mentioned_files
        return bundle

    def _on_scheduler_event(self, session_id: str, kind: str, text: str, fields: dict) -> None:
        with self._lock:
            run = self._active_runs.get(session_id)
        if not run:
            return
        safe_text = "[sensitive text omitted]" if text and orch.private(text) else text
        if kind in {"worker-start", "worker-state", "worker-end"} and "worker" in fields:
            w = dict(fields["worker"])
            prior = run["workers"].get(w["id"], {})
            if kind == "worker-end" and prior.get("permission"):
                w["permission"] = prior["permission"]
            run["workers"][w["id"]] = w
            self.emit_event(session_id, "worker_update", {"worker": w, "event": kind, "text": safe_text})
            return
        if kind == "permission":
            worker = run["workers"].get(fields.get("worker_id")) or next(
                (w for w in run["workers"].values() if w.get("status") == "running"), None)
            if worker:
                worker["permission"] = fields["permission"]
                self.emit_event(session_id, "worker_update", {
                    "worker": dict(worker), "event": "worker-permission", "text": safe_text,
                })
            return
        if kind == "supervisor":
            self.emit_event(session_id, "supervisor_update", {"status": safe_text, **fields})
            return
        if kind == "approval":
            with self._lock:
                run["approvals"][str(fields["approval_id"])] = {
                    "id": fields["approval_id"], "choices": fields["choices"],
                    "kind": fields.get("kind", "provider"),
                }
            self.emit_event(session_id, "approval_request", {
                "approval_id": fields["approval_id"],
                "choices": fields["choices"],
                "text": safe_text,
                "kind": fields.get("kind", "provider"),
            })
            return
        if kind == "approval-resolved":
            with self._lock:
                run["approvals"].pop(str(fields["approval_id"]), None)
            self.emit_event(session_id, "approval_resolved", {
                "approval_id": fields["approval_id"],
                "text": safe_text,
            })
            return
        if kind == "control" and fields.get("unsent"):
            if not orch.private(fields["unsent"]):
                self.emit_event(session_id, "followup_queued", {"text": fields["unsent"]})
            return
        if kind == "quota":
            if "limits" in fields:
                quotas, usage = orch.record_usage_notification(self.config, fields["limits"])
            else:
                quotas, usage = quota_view(orch.read_catalog(), self.config)
            self.emit_event(session_id, "quota_update", {"quotas": quotas, "usage": usage})
            return
        if kind == "account-change":
            self.emit_event(session_id, "account_update", {})
            self.queue_usage_refresh(session_id, ("codex",))
            return
        if kind == "plan":
            steps = fields.get("steps") or [ln.strip() for ln in safe_text.splitlines() if ln.strip()]
            run["plan_steps"] = steps
            self.emit_event(session_id, "plan_update", {"steps": steps, "text": safe_text})
            return
        if kind in {"tool", "shell", "file", "output"}:
            entry = {"id": uuid.uuid4().hex[:8], "kind": kind, "text": safe_text, "timestamp": utc_now()}
            run["tool_calls"].append(entry)
            self.emit_event(session_id, "tool_call", {"tool_call": entry})
            return
        if kind == "worker":
            run["chunks"].append(safe_text)
            self.emit_event(session_id, "message_chunk", {"text": safe_text})
            return
        if kind == "result":
            run["result_summary"] = safe_text
            self.emit_event(session_id, "message_chunk", {"text": safe_text, "final": True})
            return
        if kind == "check":
            run["checks"].append(safe_text.lstrip(" •"))
            self.emit_event(session_id, "check", {"text": safe_text})
            return
        if kind == "checkpoint":
            run["error"] = safe_text
            run["checkpoint"] = fields.get("checkpoint")
            self.emit_event(session_id, "checkpoint", {"text": safe_text, "checkpoint": fields.get("checkpoint")})
            return
        self.emit_event(session_id, "status_event", {"kind": kind, "text": safe_text})

    def _execute_orchestrator_run(
        self,
        session: dict,
        task_text: str,
        attachments: list[dict],
        ctx_bundle: dict,
        control: StudioControl,
        resume: bool,
        force_read_only: bool,
        task_id: str | None = None,
    ) -> int:
        self.config = orch.settings()
        ensure_git_configured(self.config)
        root = self.root
        cwd = self.cwd
        if root in {Path.home(), orch.HOME} or root == Path(root.anchor) or root.is_relative_to(orch.HOME):
            raise WorkerError("Open a project directory outside the orchestrator and user profile root.")
        directory = orch.directory_for(root)
        client = self.client_factory(self.config)

        # Load cached catalog without invoking Codex unnecessarily; only refresh if empty
        catalog = orch.read_catalog()
        if not catalog.get("models") or all(hasattr(client, f"discover_{p}") for p in PROVIDERS):
            catalog = orch.collect_catalog(self.config, client, refresh=False)

        with ProjectLock(directory / "task.lock"):
            state = orch.load(directory / "task.json", {}) or {}
            journal = TaskJournal(directory)
            if resume:
                previous = journal.get(task_id, session["id"], unfinished=task_id is None)
                if previous:
                    state = previous
                elif task_id is not None:
                    raise WorkerError("Checkpoint not found in this session.")
                if not state or state.get("status") == "completed":
                    raise WorkerError("No unfinished checkpoint in this project.")
                if state.get("studio_session_id") not in (None, session["id"]):
                    raise WorkerError("Open the session that owns this checkpoint to resume it.")
                (directory / f"{safe_id(state['id'])}.stop").unlink(missing_ok=True)
                current = orch.git_state(root)
                for field in ("head", "index"):
                    if current.get(field) != state["baseline"].get(field):
                        raise WorkerError("Git HEAD or staged content differs from this checkpoint.")
                if state.get("recovery_stamp") and state["recovery_stamp"] != orch.workspace_stamp(root):
                    raise WorkerError("Working tree differs from this checkpoint. Review the changes first.")
                for item in state.get("workers", []):
                    if item.get("status") in {"starting", "running"}:
                        item.update(status="interrupted", finished=utc_now())
                state["provider"] = session.get("provider_scope", "auto")
                state.update(session_model_route(session))
                state["permission_mode"] = "read-only" if force_read_only else session.get("permission_mode", "ask")
                state["cross_provider"] = bool(session.get("allow_cross_provider", False))
                state["custom_rules"] = session.get("custom_rules") if state["permission_mode"] == "custom" else None
                reviews = [w for w in state.get("workers", []) if w["stage"] == "review"]
                if state.get("execution_mode") != "supervisor":
                    if state.get("reason") == "git diff --check reported issues. Inspect changes before resuming.":
                        state["completed"].pop("review", None)
                        state["completed"].pop("implement", None)
                    if reviews and reviews[-1]["status"] == "changes_requested":
                        state["completed"].pop("implement", None)
                        state["completed"]["feedback"] = reviews[-1]["result"]
                orch.update_exhausted_groups(state, catalog, self.config)
            else:
                estimated = orch.tier_for(task_text)
                baseline = orch.git_state(root)
                references, cached = orch.project_context(root, cwd, directory, baseline["head"])
                references = list(dict.fromkeys([*references, *orch.task_paths(task_text, root, cwd)]))
                previous = (journal.get(session["last_task_id"], session["id"]) if session.get("last_task_id") else None) or state
                perm_mode = "read-only" if force_read_only else session.get("permission_mode", "ask")
                read_only = bool(force_read_only or perm_mode in {"read-only", "plan"} or orch.QUERY.search(task_text))
                state = {
                    "id": uuid.uuid4().hex,
                    "task": task_text,
                    "studio_session_id": session["id"],
                    "tier": estimated,
                    "cwd": str(cwd),
                    "baseline": baseline,
                    "provider": session.get("provider_scope", "auto"),
                    "cross_provider": bool(session.get("allow_cross_provider", False)),
                    **session_model_route(session),
                    "read_only": read_only,
                    "permission_mode": perm_mode,
                    "custom_rules": session.get("custom_rules") if perm_mode == "custom" else None,
                    "attachments": [{k: v for k, v in a.items() if k != "preview_data_url"} for a in attachments],
                    "extra_context": ctx_bundle or None,
                    "context": references,
                    "status": "running",
                    "workers": [],
                    "completed": {},
                    "retries": 0,
                    "created": utc_now(),
                    "execution_mode": session.get("execution_mode", "standard"),
                }
                if state["execution_mode"] == "supervisor":
                    state["portable_context"] = [
                        {"role": m.get("role"), "text": m["text"][:650]}
                        for m in session.get("messages", [])[-8:] if isinstance(m.get("text"), str) and
                        not m.get("local_command") and not orch.private(m["text"])
                    ]
                # Safe follow-up continuity inside the same session
                if (session.get("last_task_id") and previous.get("id") == session.get("last_task_id")
                        and previous.get("status") == "completed"):
                    old_provider = previous.get("initial_provider")
                    if not state["cross_provider"] and old_provider:
                        req_prov = state["provider"]
                        if req_prov in {"agy-gemini", "agy-claude"}:
                            req_prov = "agy"
                        if req_prov not in ("auto", old_provider) or (
                                state["pin"] and not state["pin"].startswith(old_provider + ":")):
                            raise WorkerError(
                                "Switching providers on a follow-up requires enabling Cross-Provider in session settings."
                            )
                        state["initial_provider"] = old_provider
                    prev_impl = previous.get("completed", {}).get("implement", {})
                    state["followup_summary"] = {k: prev_impl[k] for k in ("summary", "files") if k in prev_impl}
                    old_stamp = previous.get("workspace_after")
                    state["followup_verified"] = bool(
                        old_stamp and previous.get("result_git") == baseline
                        and old_stamp == orch.workspace_stamp(root)
                    )
                if previous and previous.get("id"):
                    journal.save(previous)
                control.emit("routing", f'Tier {estimated} · {root} · context {"cache hit" if cached else "refreshed"}', {"tier": estimated})

            scheduler = orch.Scheduler(self.config, client, catalog, root, directory, state, control,
                                       full_access_confirmed=session.get("full_access_confirmed") is True)
            control.emit("quota", "", {"quotas": catalog.get("quotas", {})})
            state["status"] = "running"
            scheduler.persist()
            if state.get("execution_mode") == "supervisor":
                supervisor = session.get("supervisor") or {}
                if not supervisor.get("model"):
                    raise WorkerError("Choose a Supervisor model and effort before starting or resuming.")
                old_pin = state.get("supervisor_settings", {}).get("model")
                old_provider = old_pin.split(":")[0] if old_pin else state.get("initial_provider")
                new_provider = supervisor["model"].split(":")[0]
                if old_provider and old_provider != new_provider and not state["cross_provider"]:
                    raise WorkerError("Explicit cross-provider consent is required to change the Supervisor provider.")
                state.setdefault("context_provider", old_provider or new_provider)
                state.setdefault("initial_provider", new_provider)
                coordinator = Supervisor(scheduler, supervisor)
                control.supervisor = coordinator
                rc = coordinator.execute()
            else:
                rc = scheduler.execute()
            if rc == 0:
                latest = self.sessions.get(root, session["id"]) or session
                latest["last_task_id"] = state["id"]
                self.sessions.save_session(root, latest)
            return rc

    def shutdown(self) -> None:
        with self._lock:
            self._closing = True
            runs = list(self._active_runs.items())
        for sid, run in runs:
            if run.get("control"):
                run["control"].halt("task cancelled")
        for _, run in runs:
            run["done"].wait(timeout=3.0)


class StudioServer:
    """Line-delimited JSON-RPC 2.0 server over stdio for Antigravity IDE and IntelliJ IDEA frontends."""

    def __init__(self, cwd: Path | None = None, stdin=None, stdout=None, client_factory=None):
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout
        self._write_lock = threading.Lock()
        self.engine = StudioEngine(cwd=cwd, client_factory=client_factory, event_callback=self._send_event)

    def _write(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        with self._write_lock:
            self.stdout.write(line + "\n")
            self.stdout.flush()

    def _send_event(self, payload: dict) -> None:
        self._write({"jsonrpc": "2.0", "method": "studio/event", "params": payload})

    def respond(self, req_id, method, params):
        try:
            result = self.dispatch(method, params)
            answer = {"result": result}
        except Exception as exc:
            answer = {"error": {"code": -32000, "message": str(exc)}}
        if req_id is not None:
            self._write({"jsonrpc": "2.0", "id": req_id, **answer})

    def dispatch(self, method: str, params: dict) -> dict:
        if method == "studio/initialize":
            if params.get("cwd"):
                self.engine.set_workspace(params["cwd"])
            session = self.engine.get_or_create_session(params.get("session_id"))
            self.engine.queue_usage_refresh(session["id"])
            return {
                "version": STUDIO_VERSION,
                "cwd": str(self.engine.cwd),
                "project_root": str(self.engine.root),
                "session": session,
                "sessions": self.engine.sessions.list(self.engine.root, include_archived=True),
                "catalog": self.engine.get_catalog(refresh=False),
                "permission_modes": PERMISSION_MODES,
                "slash_commands": SLASH_COMMANDS,
                "settings": SettingsManager.get_settings(self.engine.root),
                "diff": GitDiffManager.get_changes(self.engine.root),
                "workers": self.engine.get_workers_snapshot(),
            }
        if method == "studio/set_workspace":
            info = self.engine.set_workspace(params["cwd"])
            session = self.engine.get_or_create_session()
            return {**info, "session": session, "sessions": self.engine.sessions.list(self.engine.root, include_archived=True),
                    "diff": GitDiffManager.get_changes(self.engine.root)}
        if method == "studio/catalog":
            return self.engine.get_catalog(
                refresh=bool(params.get("refresh", False)),
                providers=tuple(params["providers"]) if params.get("providers") else None,
                force=bool(params.get("force", True)),
            )
        if method == "studio/session/list":
            return {"sessions": self.engine.sessions.list(
                self.engine.root,
                include_archived=bool(params.get("include_archived", False)),
                query=str(params.get("query", "")),
            )}
        if method == "studio/session/new":
            prefs = SettingsManager.get_settings(self.engine.root)["studio"]
            s = self.engine.sessions.create(self.engine.root, self.engine.cwd, str(params.get("title") or "New Session"), prefs)
            return {"session": s, "sessions": self.engine.sessions.list(self.engine.root, include_archived=True)}
        if method == "studio/session/get":
            s = self.engine.sessions.get(self.engine.root, params["session_id"])
            if not s:
                raise WorkerError("Session not found.")
            return {"session": s}
        if method == "studio/session/rename":
            s = self.engine.sessions.rename(self.engine.root, params["session_id"], params["title"])
            return {"session": s, "sessions": self.engine.sessions.list(self.engine.root, include_archived=True)}
        if method == "studio/session/archive":
            s = self.engine.sessions.archive(self.engine.root, params["session_id"], bool(params.get("archived", True)))
            return {"session": s, "sessions": self.engine.sessions.list(self.engine.root, include_archived=True)}
        if method == "studio/session/delete":
            if params.get("confirm") is not True:
                raise WorkerError("Confirm deleting this conversation.")
            with ProjectLock(orch.directory_for(self.engine.root) / "task.lock"):
                with self.engine._lock:
                    if params["session_id"] in self.engine._active_runs:
                        raise WorkerError("Stop the active task before deleting its session.")
                    deleted = self.engine.sessions.delete(self.engine.root, params["session_id"])
            return {"deleted": deleted, "sessions": self.engine.sessions.list(self.engine.root, include_archived=True)}
        if method == "studio/session/export":
            return self.engine.sessions.export(self.engine.root, params["session_id"], str(params.get("format") or "markdown"))
        if method == "studio/session/config":
            s = self.engine.set_session_config(params["session_id"], params.get("updates") or {})
            return {"session": s}
        if method == "studio/session/draft":
            s = self.engine.sessions.get(self.engine.root, params["session_id"])
            if not s:
                raise WorkerError("Session not found.")
            draft = params.get("text", "")
            followups = params.get("followups", [])
            if not isinstance(draft, str) or len(draft) > orch.MAX_PROMPT or orch.private(draft) or (
                    not isinstance(followups, list) or len(followups) > 4 or any(
                        not isinstance(value, str) or len(value) > orch.MAX_PROMPT or orch.private(value)
                        for value in followups)):
                raise WorkerError("Draft could not be saved. Remove protected data or shorten it.")
            if "draft_revision" in params and params["draft_revision"] != s.get("draft_revision", 0):
                raise WorkerError("The draft changed in another IDE. Reload before saving it.")
            attachments = params.get("attachments", [])
            if not isinstance(attachments, list) or len(attachments) > 12:
                raise WorkerError("Invalid draft attachment list.")
            saved = []
            for item in attachments:
                if not isinstance(item, dict) or not isinstance(item.get("stored_path"), str):
                    raise WorkerError("Invalid stored attachment.")
                path = Path(item["stored_path"]).resolve()
                owner = self.engine.attachments._session_dir(s["id"]).resolve()
                if item.get("kind") == "folder":
                    if not path.is_dir() or not is_safe_project_path(self.engine.root, path):
                        raise WorkerError("Invalid draft folder.")
                elif path.parent != owner or not path.is_file():
                    raise WorkerError("Draft attachment belongs to another session or is missing.")
                name = str(item.get("name") or path.name)[:180]
                if orch.private(name) or orch.SECRET_PATH.search(name):
                    raise WorkerError("Protected draft attachment name.")
                saved.append({"stored_path": str(path), "name": name, "kind": item.get("kind"),
                              "mime_type": str(item.get("mime_type") or "")[:100],
                              "size": item.get("size") if type(item.get("size")) is int else 0})
            s.update(draft=draft, followups=followups, draft_attachments=saved,
                     draft_revision=s.get("draft_revision", 0) + 1)
            self.engine.sessions.save_session(self.engine.root, s)
            return {"draft_revision": s["draft_revision"]}
        if method == "studio/task/list":
            return {"tasks": TaskJournal(orch.directory_for(self.engine.root)).list(params.get("session_id"))}
        if method == "studio/task/get":
            task = TaskJournal(orch.directory_for(self.engine.root)).get(params.get("task_id"), params["session_id"])
            if not task:
                raise WorkerError("Task not found in this session.")
            return {"id": task["id"], "status": task["status"], "plan": task.get("supervisor_plan"),
                    "supervisor_status": task.get("supervisor_status"), "remaining_budget": task.get("remaining_budget"),
                    "workers": task.get("workers", []), "reason": task.get("reason")}
        if method == "studio/task/edit":
            return self.engine.edit_checkpoint(params["session_id"], params["task_id"], params["subtask_id"],
                                               params.get("updates"))
        if method == "studio/supervisor/control":
            return self.engine.supervisor_action(params["session_id"], params["action"], params.get("value"))
        if method in {"studio/memory/get", "studio/memory/update"}:
            scope = params.get("scope", "project")
            if scope not in {"global", "project"}:
                raise WorkerError("Select project or global memory.")
            memory = (ProjectMemory(studio_root() / "global", scope="global") if scope == "global" else
                      ProjectMemory(orch.directory_for(self.engine.root), root=self.engine.root))
            return memory.view() if method.endswith("/get") else memory.update(params["action"], params)
        if method in {"studio/performance/get", "studio/performance/update"}:
            performance = Performance(orch.directory_for(self.engine.root))
            if method.endswith("/get"):
                return performance.analytics()
            if params.get("reset") and params.get("confirm") is not True:
                raise WorkerError("Confirm resetting local observations.")
            return performance.update(params.get("enabled"), params.get("reset") is True)
        if method == "studio/performance/feedback":
            directory = orch.directory_for(self.engine.root)
            task = TaskJournal(directory).get(params["task_id"], params["session_id"])
            plan = task.get("supervisor_plan") if task else None
            if not plan or task["status"] != "completed" or not plan.get("supervisor_model"):
                raise WorkerError("Feedback requires a completed Supervisor task in this session.")
            model = Model(plan["supervisor_provider"], plan["supervisor_model"], plan["supervisor_effort"])
            return Performance(directory).feedback(task["id"], model, params.get("rating"))
        if method == "studio/session/checkpoint":
            s = self.engine.sessions.get(self.engine.root, params["session_id"])
            if not s:
                raise WorkerError("Session not found.")
            cp = self.engine.sessions.add_checkpoint(self.engine.root, s, str(params.get("reason") or "Manual checkpoint"))
            return {"checkpoint": cp, "session": s}
        if method == "studio/attachment/add":
            att = self.engine.attachments.ingest(params["session_id"], self.engine.root, params["attachment"])
            return {"attachment": att}
        if method == "studio/attachment/remove":
            self.engine.attachments.remove(params["session_id"], params.get("stored_path"))
            return {"removed": True}
        if method == "studio/context/search":
            return {"items": ContextManager.search_mentions(self.engine.root, str(params.get("query", "")), int(params.get("limit", 30)))}
        if method == "studio/context/tree":
            return {"tree": ContextManager.list_tree(self.engine.root, self.engine.root, max_entries=120, max_depth=4)}
        if method == "studio/prompt":
            return self.engine.run_prompt(
                session_id=params["session_id"],
                prompt_text=str(params.get("text") or ""),
                attachments=params.get("attachments"),
                extra_context=params.get("context"),
                resume=bool(params.get("resume", False)),
                blocking=bool(params.get("blocking", False)),
                task_id=safe_id(params["task_id"]) if params.get("task_id") else None,
            )
        if method == "studio/approval/respond":
            return self.engine.resolve_approval(params["session_id"], params["approval_id"], params["choice"])
        if method == "studio/worker/list":
            return {"workers": self.engine.get_workers_snapshot(params.get("session_id"))}
        if method == "studio/worker/steer":
            return self.engine.steer_worker(params["session_id"], params["text"])
        if method == "studio/worker/stop":
            return self.engine.stop_worker(params["session_id"], str(params.get("reason") or "worker stopped"))
        if method == "studio/cancel":
            return self.engine.cancel_session(params["session_id"])
        if method == "studio/diff/get":
            return GitDiffManager.get_changes(self.engine.root)
        if method in {"studio/diff/revert_file", "studio/diff/revert_hunk"}:
            if params.get("confirm") is not True:
                raise WorkerError("Confirm reverting the selected Git change.")
            root = self.engine.root
            with ProjectLock(orch.directory_for(root) / "task.lock"):
                file = next((f for f in GitDiffManager.get_changes(root)["files"] if f["path"] == params["path"]), None)
                if not file or file["revision"] != params.get("revision"):
                    raise WorkerError("Git diff changed. Refresh Review before reverting.")
                if method.endswith("/revert_file"):
                    res = GitDiffManager.revert_file(root, params["path"])
                else:
                    res = GitDiffManager.revert_hunk(root, params["path"], int(params["hunk_index"]))
                return {**res, "diff": GitDiffManager.get_changes(root)}
        if method == "studio/diff/mark_reviewed":
            s = self.engine.sessions.get(self.engine.root, params["session_id"])
            if not s:
                raise WorkerError("Session not found.")
            reviewed = set(s.get("reviewed_files", []))
            revisions = s.setdefault("reviewed_revisions", {})
            if params.get("reviewed", True):
                file = next((f for f in GitDiffManager.get_changes(self.engine.root)["files"] if f["path"] == params["path"]), None)
                if not file or file.get("revision") != params.get("revision"):
                    raise WorkerError("Git diff changed. Refresh Review before accepting it.")
                reviewed.add(params["path"])
                revisions[params["path"]] = file["revision"]
            else:
                reviewed.discard(params["path"])
                revisions.pop(params["path"], None)
            s["reviewed_files"] = sorted(reviewed)
            self.engine.sessions.save_session(self.engine.root, s)
            return {"reviewed_files": s["reviewed_files"], "reviewed_revisions": revisions}
        if method == "studio/settings/get":
            return SettingsManager.get_settings(self.engine.root)
        if method == "studio/settings/update":
            return SettingsManager.update_settings(params.get("settings") or {}, self.engine.root)
        if method == "studio/cache/clear":
            return SettingsManager.clear_cache()
        if method == "studio/commands":
            return {"commands": SLASH_COMMANDS}
        raise WorkerError(f"Unknown studio method: {method}")

    def serve(self) -> int:
        pool = ThreadPoolExecutor(max_workers=2)
        quota_slots = threading.BoundedSemaphore(3)
        try:
            for line in self.stdin:
                line = line.strip()
                if not line:
                    continue
                req_id = None
                try:
                    msg = json.loads(line)
                    req_id = msg.get("id")
                    method = msg.get("method")
                    params = msg.get("params") or {}
                    if not method:
                        continue
                    if method == "studio/catalog" and params.get("refresh"):
                        if not quota_slots.acquire(blocking=False):
                            raise WorkerError("Quota refresh is already in progress. Try again shortly.")
                        future = pool.submit(self.respond, req_id, method, params)
                        future.add_done_callback(lambda _: quota_slots.release())
                    else:
                        self.respond(req_id, method, params)
                except Exception as exc:
                    if req_id is not None:
                        self._write({
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32000, "message": str(exc)},
                        })
        finally:
            self.engine.shutdown()
            pool.shutdown(wait=True, cancel_futures=True)
        return 0


def run_studio_server(argv: list[str] | None = None) -> int:
    cwd = None
    args = list(argv or [])
    if "--cwd" in args:
        idx = args.index("--cwd")
        if idx + 1 < len(args):
            cwd = Path(args[idx + 1])
    server = StudioServer(cwd=cwd)
    return server.serve()
