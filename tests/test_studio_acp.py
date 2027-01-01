"""Comprehensive unit & integration tests for Relay AI Studio backend, ACP server, attachments, diffs, permissions, and CLI."""
import base64
import io
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from relay_ai_studio import orchestrator as orch
from relay_ai_studio.processes import WorkerError
from relay_ai_studio.providers import Clients, Model, codex_permissions, route
from relay_ai_studio.studio_core import (
    AttachmentManager,
    ContextManager,
    GitDiffManager,
    PERMISSION_MODES,
    SLASH_COMMANDS,
    SessionStore,
    SettingsManager,
    StudioEngine,
    StudioServer,
    available_efforts,
    session_model_route,
)
from relay_ai_studio.acp_server import ACPServer


GOOD_RESULT = {
    "status": "completed",
    "summary": "Studio mock completed cleanly",
    "steps": ["Inspect target file", "Apply verified edit"],
    "files": ["app.py"],
    "checks": ["Mock unit test passed"],
}

MOCK_MODELS = [
    Model("agy", "gemini-helium-low", "low"),
    Model("agy", "gemini-helium-medium", "medium"),
    Model("agy", "gemini-4-carbon-medium", "medium"),
    Model("agy", "claude-sonnet-5-5-medium", "medium"),
    Model("codex", "gpt-6-luna", "low"),
    Model("codex", "gpt-6.2-sol", "medium"),
]

# Minimal valid 1x1 transparent PNG
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)

# Minimal valid PDF containing extractable text
TINY_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
    b"3 0 obj << /Type /Page /Parent 2 0 R /Contents 4 0 R >> endobj\n"
    b"4 0 obj << /Length 44 >> stream\n"
    b"BT /F1 12 Tf (Hello Relay AI Studio PDF) Tj ET\n"
    b"endstream endobj\n"
    b"%%EOF\n"
)


class MockClient:
    """Mock provider client supporting both Antigravity and Codex turns without ever invoking real Codex."""

    def __init__(self, delay: float = 0.0, edit_file: str | None = None, require_codex_approval: bool = False):
        self.delay = delay
        self.edit_file = edit_file
        self.require_codex_approval = require_codex_approval
        self.calls: list[tuple] = []

    def worker(self, model, cwd, readonly, schema, prompt):
        self.calls.append((model, readonly, prompt))
        events = [
            {"event": "init", "conversation_id": "conv-mock", "init": {"permission_mode": "default"}},
            {"event": "step_update", "step_update": {"step_type": "read_file", "state": "DONE", "step_index": 1, "file_path": "app.py"}},
            {"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(GOOD_RESULT)}},
        ]
        script_parts = ["import json, sys, time; from pathlib import Path; sys.stdin.read()"]
        if self.delay > 0:
            script_parts.append(f"time.sleep({self.delay!r})")
        if self.edit_file and not readonly:
            script_parts.append(f"Path({self.edit_file!r}).write_text('updated by mock\\n', encoding='utf-8')")
        for ev in events:
            script_parts.append(f"print({json.dumps(ev)!r}, flush=True)")
        return [sys.executable, "-I", "-c", "; ".join(script_parts)], prompt

    def codex_live(self, cwd, readonly, *, full_access=False):
        self.calls.append(("codex_live", readonly))
        self.full_access_requested = full_access
        script = f"""
import json, sys, time
from pathlib import Path
req_approval = {self.require_codex_approval!r}
edit_file = {self.edit_file!r}
readonly = {readonly!r}
delay = {self.delay!r}
result = {GOOD_RESULT!r}
for line in sys.stdin:
    pkt = json.loads(line)
    m = pkt.get("method")
    rid = pkt.get("id")
    if m == "initialize":
        print(json.dumps({{"id": rid, "result": {{}}}}), flush=True)
    elif m == "thread/start":
        sb = "readOnly" if readonly else "workspaceWrite"
        print(json.dumps({{"id": rid, "result": {{
            "thread": {{"id": "th-mock"}},
            "model": pkt["params"]["model"],
            "activePermissionProfile": {{"id": "relay-orchestrator"}},
            "approvalsReviewer": "user",
            "approvalPolicy": pkt["params"].get("approvalPolicy", "on-request"),
            "sandbox": {{"type": sb, "networkAccess": False}},
        }}}}), flush=True)
    elif m == "turn/start":
        print(json.dumps({{"id": rid, "result": {{"turn": {{"id": "t-mock"}}}}}}), flush=True)
        print(json.dumps({{"method": "turn/started", "params": {{"threadId": "th-mock", "turn": {{"id": "t-mock"}}}}}}), flush=True)
        print(json.dumps({{"method": "item/agentMessage/delta", "params": {{"threadId": "th-mock", "itemId": "m1", "delta": "Analyzing workspace...\\n"}}}}), flush=True)
        if delay > 0:
            time.sleep(delay)
        if req_approval:
            print(json.dumps({{"id": "ap-1", "method": "item/commandExecution/requestApproval", "params": {{
                "threadId": "th-mock", "turnId": "t-mock", "itemId": "cmd1",
                "command": "python -m unittest",
                "availableDecisions": ["accept", "acceptForSession", "decline", "cancel"],
            }}}}), flush=True)
        else:
            if edit_file and not readonly:
                Path(edit_file).write_text("edited by mock codex\\n", encoding="utf-8")
            print(json.dumps({{"method": "item/completed", "params": {{"threadId": "th-mock", "item": {{"id": "a1", "type": "agentMessage", "text": json.dumps(result)}}}}}}), flush=True)
            print(json.dumps({{"method": "turn/completed", "params": {{"threadId": "th-mock", "turn": {{"id": "t-mock", "status": "completed"}}}}}}), flush=True)
    elif m == "turn/steer":
        print(json.dumps({{"id": rid, "result": {{"turnId": "t-mock"}}}}), flush=True)
    elif m == "turn/interrupt":
        print(json.dumps({{"method": "turn/completed", "params": {{"threadId": "th-mock", "turn": {{"id": "t-mock", "status": "interrupted"}}}}}}), flush=True)
    elif rid == "ap-1":
        dec = pkt["result"]["decision"]
        if dec in ("accept", "acceptForSession") and edit_file and not readonly:
            Path(edit_file).write_text("approved codex edit\\n", encoding="utf-8")
        print(json.dumps({{"method": "item/completed", "params": {{"threadId": "th-mock", "item": {{"id": "a1", "type": "agentMessage", "text": json.dumps(result)}}}}}}), flush=True)
        print(json.dumps({{"method": "turn/completed", "params": {{"threadId": "th-mock", "turn": {{"id": "t-mock", "status": "completed"}}}}}}), flush=True)
"""
        return [sys.executable, "-I", "-c", script]


class QueueIO:
    """Thread-safe line stream for testing bidirectional stdio JSON-RPC servers."""

    def __init__(self):
        self._q: queue.Queue[str | None] = queue.Queue()

    def write(self, data: str) -> int:
        for line in data.splitlines(True):
            self._q.put(line)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self._q.put(None)

    def readline(self, timeout: float = 8.0) -> str | None:
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def __iter__(self):
        while True:
            item = self._q.get()
            if item is None:
                break
            yield item


class StudioAndACPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="relay-studio-test-")
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.rza_home = base / "rza_home"
        self.rza_home.mkdir()
        self.runtime = self.rza_home / "runtime"
        self.runtime.mkdir()
        self.project = base / "demo-project"
        self.project.mkdir()
        self.config_file = self.rza_home / "config.json"

        self.git_path = os.environ.get("GIT_EXE") or shutil.which("git")
        if not self.git_path:
            for base_dir in (os.environ.get("ProgramFiles"), os.environ.get("PUBLIC")):
                if base_dir and (Path(base_dir) / "Git" / "cmd" / "git.exe").is_file():
                    self.git_path = str(Path(base_dir) / "Git" / "cmd" / "git.exe")
                    break
        if not self.git_path:
            self.git_path = "git"

        # Initialize clean temporary Git repo
        subprocess.run([self.git_path, "init", "-q"], cwd=self.project, check=True)
        subprocess.run([self.git_path, "config", "user.email", "test@local"], cwd=self.project, check=True)
        subprocess.run([self.git_path, "config", "user.name", "RelayTest"], cwd=self.project, check=True)
        (self.project / "app.py").write_text(
            "\n".join(f"line{i}" for i in range(1, 13)) + "\n", encoding="utf-8"
        )
        (self.project / "notes.txt").write_text("initial notes\n", encoding="utf-8")
        (self.project / "src").mkdir()
        (self.project / "src" / "helper.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        subprocess.run([self.git_path, "add", "."], cwd=self.project, check=True)
        subprocess.run([self.git_path, "commit", "-q", "-m", "initial"], cwd=self.project, check=True)

        # Write isolated config & catalog
        cfg = {
            "paths": {"agy": sys.executable, "codex": sys.executable},
            "git_path": self.git_path,
            "max_invocations": 6,
            "timeout_seconds": 30,
            "quota_cache_seconds": 300,
            "weekly_reserve_percent": 15,
            "routing": {},
            "manual_quotas": {},
        }
        self.config_file.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        catalog = {
            "fetched": time.time(),
            "models": [vars(m) for m in MOCK_MODELS],
            "quotas": {
                "codex": {"5h": {"remaining": 30, "reset": 1798681877}, "weekly": {"remaining": 80, "reset": 1799268677}},
                "agy-gemini": {"5h": {"remaining": 95, "reset": "2026-12-31T08:00:00Z"}, "weekly": {"remaining": 98, "reset": "2027-01-03T18:00:00Z"}},
                "agy-claude": {"5h": {"remaining": 100, "reset": None}, "weekly": {"remaining": 100, "reset": None}},
            },
            "providers": {"codex": "available", "agy": "available"},
        }
        (self.runtime / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")

        self.patches = [
            patch.object(orch, "HOME", self.rza_home),
            patch.object(orch, "RUNTIME", self.runtime),
            patch.object(orch, "GIT_EXE", self.git_path),
            patch.object(orch, "SCHEMA", Path(orch.__file__).resolve().parent / "result.schema.json"),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_attachments_preserve_mime_and_reject_unsupported_or_secrets(self):
        mgr = AttachmentManager(self.runtime / "studio" / "attachments")
        # 1. PNG image via clipboard data URL
        data_url = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode("ascii")
        img = mgr.ingest("s1", self.project, {"name": "screenshot.png", "data_url": data_url})
        self.assertEqual(img["mime_type"], "image/png")
        self.assertEqual(img["kind"], "image")
        self.assertEqual(Path(img["stored_path"]).read_bytes(), TINY_PNG)
        self.assertTrue(img["preview_data_url"].startswith("data:image/png;base64,"))

        # 2. PDF file
        pdf_path = self.project / "spec.pdf"
        pdf_path.write_bytes(TINY_PDF)
        pdf = mgr.ingest("s1", self.project, {"path": str(pdf_path)})
        self.assertEqual(pdf["mime_type"], "application/pdf")
        self.assertEqual(pdf["kind"], "pdf")
        self.assertIn("Hello Relay AI Studio PDF", pdf["text_excerpt"])
        self.assertEqual(Path(pdf["stored_path"]).read_bytes(), TINY_PDF)

        # 3. Source file & project folder
        src = mgr.ingest("s1", self.project, {"path": "src/helper.py"})
        self.assertEqual(src["kind"], "code")
        self.assertIn("def add", src["text_excerpt"])
        folder = mgr.ingest("s1", self.project, {"path": "src"})
        self.assertEqual(folder["kind"], "folder")
        self.assertIn("src/helper.py", folder["listing"])

        # 4. Unsupported binary attachment MUST raise clear error (never silently discarded)
        with self.assertRaisesRegex(WorkerError, "Unsupported attachment type"):
            mgr.ingest("s1", self.project, {
                "name": "archive.bin",
                "mime_type": "application/octet-stream",
                "data_base64": base64.b64encode(b"\x00\x01\x02\x03").decode("ascii"),
            })

        # 5. Secret path blocked
        env_file = self.project / ".env"
        env_file.write_text("SECRET=1234567890\n", encoding="utf-8")
        with self.assertRaisesRegex(WorkerError, "Blocked secret"):
            mgr.ingest("s1", self.project, {"path": str(env_file)})

    def test_git_diff_and_safe_hunk_and_file_revert_preserve_other_edits(self):
        app = self.project / "app.py"
        # Create two distinct hunks in app.py (separated by 10 unchanged lines) and edit notes.txt
        lines = [f"line{i}" for i in range(1, 13)]
        lines[0] = "line1-changed"
        lines[-1] = "line12-changed"
        app.write_text("\n".join(lines) + "\n", encoding="utf-8")
        (self.project / "notes.txt").write_text("keep my note edit\n", encoding="utf-8")

        diff = GitDiffManager.get_changes(self.project)
        self.assertTrue(diff["is_git"])
        self.assertEqual(len(diff["files"]), 2)
        app_entry = next(f for f in diff["files"] if f["path"] == "app.py")
        self.assertEqual(app_entry["added"], 2)
        self.assertEqual(app_entry["removed"], 2)
        self.assertEqual(len(app_entry["hunks"]), 2)

        # Revert ONLY hunk 0 -> line1 restored, line12-changed & notes.txt preserved!
        GitDiffManager.revert_hunk(self.project, "app.py", 0)
        after_hunk = app.read_text(encoding="utf-8")
        self.assertIn("line1\n", after_hunk)
        self.assertIn("line12-changed\n", after_hunk)
        self.assertEqual((self.project / "notes.txt").read_text(encoding="utf-8"), "keep my note edit\n")

        # Revert ONLY app.py -> notes.txt still preserved!
        GitDiffManager.revert_file(self.project, "app.py")
        self.assertIn("line12\n", app.read_text(encoding="utf-8"))
        self.assertEqual((self.project / "notes.txt").read_text(encoding="utf-8"), "keep my note edit\n")

    def test_session_lifecycle_search_export_and_checkpoints(self):
        store = SessionStore(self.runtime / "studio" / "sessions")
        s1 = store.create(self.project, self.project, "Auth Refactor")
        s2 = store.create(self.project, self.project, "UI Polish")
        s1["messages"].append({"id": "m1", "role": "user", "text": "Fix OAuth token validation", "timestamp": "2026-12-31T00:00:00Z"})
        store.save_session(self.project, s1)

        found = store.list(self.project, query="oauth")
        self.assertEqual([x["id"] for x in found], [s1["id"]])

        store.rename(self.project, s2["id"], "Studio Theme Polish")
        self.assertEqual(store.get(self.project, s2["id"])["title"], "Studio Theme Polish")

        cp = store.add_checkpoint(self.project, s1, "Before edit")
        self.assertTrue(cp["id"])
        self.assertEqual(len(store.get(self.project, s1["id"])["checkpoints"]), 1)

        exp_md = store.export(self.project, s1["id"], "markdown")
        self.assertIn("Auth Refactor", exp_md["content"])
        self.assertTrue(Path(exp_md["path"]).is_file())
        exp_json = store.export(self.project, s1["id"], "json")
        self.assertEqual(json.loads(exp_json["content"])["id"], s1["id"])

        store.archive(self.project, s2["id"], True)
        self.assertEqual(len(store.list(self.project, include_archived=False)), 1)
        self.assertEqual(len(store.list(self.project, include_archived=True)), 2)

        self.assertTrue(store.delete(self.project, s2["id"]))
        self.assertIsNone(store.get(self.project, s2["id"]))

    def test_model_switching_rejects_invented_models_and_supports_all_scopes(self):
        engine = StudioEngine(cwd=self.project, client_factory=lambda cfg: MockClient())
        sess = engine.get_or_create_session()

        for scope in ("auto", "codex", "agy-gemini", "agy-claude"):
            updated = engine.set_session_config(sess["id"], {"provider_scope": scope, "model": None})
            self.assertEqual(updated["provider_scope"], scope)

        # Valid discovered model + reasoning switch
        updated = engine.set_session_config(sess["id"], {"model": "agy:gemini-helium-low:low"})
        self.assertEqual(updated["model"], "agy:gemini-helium-low:low")
        updated = engine.set_session_config(sess["id"], {"reasoning": "medium"})
        self.assertEqual(updated["model"], "agy:gemini-helium-medium:medium")

        # Invented model ID must be rejected
        with self.assertRaisesRegex(WorkerError, "not in the discovered account catalog"):
            engine.set_session_config(sess["id"], {"model": "codex:invented-model-99:high"})

    def test_model_family_auto_and_native_effort_arguments(self):
        engine = StudioEngine(cwd=self.project, client_factory=lambda cfg: MockClient())
        session_id = engine.get_or_create_session()["id"]
        catalog = engine.get_catalog()
        helium = next(m for m in catalog["model_families"] if m["family"] == "gemini-helium")
        self.assertEqual(helium["efforts"], {"low": "gemini-helium-low", "medium": "gemini-helium-medium"})
        session = engine.set_session_config(session_id, {"model": "agy:gemini-helium", "reasoning": None})
        self.assertEqual(available_efforts(catalog["raw_models"], session), ["low", "medium"])
        session = engine.set_session_config(session_id, {"reasoning": "medium"})
        self.assertEqual(session_model_route(session)["pin"], "agy:gemini-helium-medium:medium")
        client = Clients({"paths": {"agy": "agy"}}, self.rza_home)
        with patch.object(client, "check_agy_agents"), patch.object(client, "path", return_value="agy"):
            args, _ = client.worker(Model("agy", "gemini-helium-medium", "medium"), self.project, True,
                                    self.project / "schema.json", "Test prompt")
        self.assertEqual(args[args.index("--model") + 1], "gemini-helium-medium")
        self.assertEqual(args[args.index("--effort") + 1], "medium")
        with self.assertRaisesRegex(WorkerError, "unavailable"):
            engine.set_session_config(session_id, {"reasoning": "xhigh"})
        engine.set_session_config(session_id, {"reasoning": None})
        reopened = engine.get_or_create_session(session_id)
        self.assertEqual(session_model_route(reopened), {
            "pin": None, "model_family": "agy:gemini-helium", "reasoning": None,
        })

    def test_scope_pins_supported_effort_and_full_access_fails_closed(self):
        engine = StudioEngine(cwd=self.project, client_factory=lambda cfg: MockClient())
        session = engine.get_or_create_session()
        self.assertEqual(session["permission_mode"], "ask")
        with self.assertRaisesRegex(WorkerError, "Explicit confirmation"):
            engine.set_session_config(session["id"], {"permission_mode": "full-access"})
        self.assertTrue(next(mode for mode in PERMISSION_MODES if mode["id"] == "full-access")["session_only"])
        self.assertEqual(engine.get_or_create_session(session["id"])["permission_mode"], "ask")
        expensive = Model("codex", "gpt-6.2-sol", "xhigh")
        routed = route([*MOCK_MODELS, expensive], 0, {}, 15, set(), {"codex"}, {}, effort="xhigh")
        self.assertEqual(routed, expensive)

    def test_full_access_confirmation_is_session_local_and_provider_aware(self):
        engine = StudioEngine(cwd=self.project, client_factory=lambda cfg: MockClient())
        session_id = engine.get_or_create_session()["id"]
        with self.assertRaisesRegex(WorkerError, "per-session confirmation"):
            SettingsManager.update_settings({"studio": {"default_permission_mode": "full-access"}}, self.project)
        with self.assertRaisesRegex(WorkerError, "Explicit confirmation"):
            engine.set_session_config(session_id, {"permission_mode": "full-access", "confirm_full_access": "true"})
        engine.set_session_config(session_id, {"provider_scope": "agy-gemini"})
        with self.assertRaisesRegex(WorkerError, "Antigravity Gemini/Claude"):
            engine.set_session_config(session_id, {"permission_mode": "full-access", "confirm_full_access": True})
        engine.set_session_config(session_id, {"provider_scope": "codex", "permission_mode": "full-access",
                                                "confirm_full_access": True})
        self.assertTrue(engine.get_or_create_session(session_id)["full_access_confirmed"])
        self.assertEqual(engine.sessions.create(engine.root, self.project)["permission_mode"], "ask")
        engine.set_session_config(session_id, {"permission_mode": "workspace"})
        self.assertNotIn("full_access_confirmed", engine.get_or_create_session(session_id))

    def test_full_access_codex_worker_applies_workspace_policy_without_prompts(self):
        mock = MockClient(edit_file="report.txt")
        events = []
        engine = StudioEngine(cwd=self.project, client_factory=lambda cfg: mock, event_callback=events.append)
        session_id = engine.get_or_create_session()["id"]
        engine.set_session_config(session_id, {"permission_mode": "full-access", "confirm_full_access": True})
        result = engine.run_prompt(session_id, "Create report.txt", blocking=True)
        self.assertEqual(result["status"], "completed")
        self.assertTrue((self.project / "report.txt").is_file())
        self.assertFalse(any(event["type"] == "approval_request" for event in events))
        permissions = [ev["worker"].get("permission", {}) for ev in events if ev["type"] == "worker_update"]
        self.assertTrue(any(perm.get("approval_policy") == "never" and perm.get("sandbox") == "workspaceWrite"
                            for perm in permissions))
        self.assertEqual(mock.calls, [("codex_live", False)])
        self.assertTrue(mock.full_access_requested)

    def test_full_access_build_paths_leave_private_and_read_only_policy_intact(self):
        protected = self.project / "protected.txt"
        full = codex_permissions(False, None, (protected,), full_access=True)[-1]
        normal = codex_permissions(False, None)[-1]
        managed = codex_permissions(False, ":read-only", full_access=True)[-1]
        for path in ("**/node_modules/**", "**/target/**", "**/.venv/**"):
            self.assertNotIn(path, full)
            self.assertIn(path, normal)
            self.assertIn(path, managed)
        for rule in ("**/.env", "**/patient-data/**", protected.as_posix(), "network={enabled=false}"):
            self.assertIn(rule, full)
        self.assertIn('extends=":read-only"', managed)

    def test_full_access_provider_and_remote_gate_do_not_start_editing_worker(self):
        mock = MockClient()
        engine = StudioEngine(cwd=self.project, client_factory=lambda cfg: mock)
        session_id = engine.get_or_create_session()["id"]
        engine.set_session_config(session_id, {"permission_mode": "full-access", "confirm_full_access": True})
        engine.set_session_config(session_id, {"provider_scope": "agy-claude"})
        result = engine.run_prompt(session_id, "Edit app.py", blocking=True)
        self.assertNotEqual(result["status"], "completed")
        self.assertEqual(mock.calls, [])
        engine.set_session_config(session_id, {"provider_scope": "codex"})
        result = engine.run_prompt(session_id, "Deploy app.py to production", blocking=True)
        self.assertNotEqual(result["status"], "completed")
        self.assertTrue(all(call == ("codex_live", True) for call in mock.calls))

    def test_full_access_local_delete_requires_one_non_sensitive_tracked_file(self):
        self.assertEqual(orch.local_delete_target("delete file `src/helper.py`", self.project), "src/helper.py")
        for task in ("delete file ../other.txt", "delete file .git/config", "delete file src",
                     "delete file notes.txt and deploy", "delete file .env", "delete file unknown.txt",
                     "delete files src/helper.py", "remove all files"):
            with self.subTest(task=task):
                self.assertIsNone(orch.local_delete_target(task, self.project))

    def test_all_advertised_slash_commands_work_and_local_use_zero_workers(self):
        mock = MockClient()
        engine = StudioEngine(cwd=self.project, client_factory=lambda cfg: mock)
        sess = engine.get_or_create_session()

        local_cmds = [
            "/help", "/model", "/model agy-gemini", "/reasoning medium",
            "/permissions plan", "/agents", "/status", "/usage",
            "/plan Add validation to app.py", "/diff", "/context",
            "/attach src/helper.py", "/history", "/export markdown",
            "/cancel", "/settings", "/new Follow-up Session",
        ]
        for cmd in local_cmds:
            res = engine.handle_slash_command(sess, cmd)
            self.assertIsNotNone(res, cmd)
            self.assertTrue(res["handled"], cmd)
            self.assertTrue(res["markdown"].strip(), cmd)
        self.assertEqual(len(mock.calls), 0, "Local slash commands must never invoke AI workers")

        # Task slash commands translate cleanly
        self.assertEqual(engine.handle_slash_command(sess, "/review app.py")["force_read_only"], True)
        self.assertIn("tests", engine.handle_slash_command(sess, "/test app.py")["override_task"].lower())
        self.assertTrue(engine.handle_slash_command(sess, "/resume")["resume"])
        self.assertEqual(len(SLASH_COMMANDS), 19)

    def test_ask_mode_approval_and_mocked_codex_streaming_and_steering(self):
        mock = MockClient(require_codex_approval=True, edit_file="app.py")
        events = []

        def on_event(ev):
            events.append(ev)
            if ev["type"] == "approval_request":
                # Auto-approve in test asynchronously
                threading.Thread(
                    target=engine.resolve_approval,
                    args=(ev["session_id"], ev["approval_id"], "once"),
                    daemon=True,
                ).start()

        engine = StudioEngine(cwd=self.project, client_factory=lambda cfg: mock, event_callback=on_event)
        sess = engine.get_or_create_session()
        engine.set_session_config(sess["id"], {
            "provider_scope": "codex",
            "model": "codex:gpt-6-luna:low",
            "permission_mode": "ask",
        })
        res = engine.run_prompt(sess["id"], "Update app.py safely", blocking=True)
        self.assertEqual(res["status"], "completed")
        self.assertEqual((self.project / "app.py").read_text(encoding="utf-8"), "approved codex edit\n")
        ap_events = [e for e in events if e["type"] == "approval_request"]
        self.assertGreaterEqual(len(ap_events), 2)  # Ask-mode write approval + Codex command approval
        self.assertTrue(any(e["type"] == "message_chunk" and "Analyzing workspace" in e.get("text", "") for e in events))

    def test_acp_protocol_full_lifecycle_permissions_attachments_and_cancel(self):
        c2s = QueueIO()
        s2c = QueueIO()
        mock = MockClient(delay=0.15, edit_file="app.py")
        server = ACPServer(cwd=self.project, stdin=c2s, stdout=s2c, client_factory=lambda cfg: mock)
        t = threading.Thread(target=server.serve, daemon=True)
        t.start()

        def send(obj):
            c2s.write(json.dumps(obj) + "\n")

        def read_until_id(target_id, auto_approve=True):
            notifs = []
            while True:
                line = s2c.readline(timeout=10.0)
                self.assertIsNotNone(line, f"Timed out waiting for response id={target_id}")
                msg = json.loads(line)
                if msg.get("method") == "session/request_permission" and auto_approve:
                    notifs.append(msg)
                    send({
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "result": {"outcome": {"outcome": "selected", "optionId": "once"}},
                    })
                elif msg.get("id") == target_id and "method" not in msg:
                    return msg, notifs
                else:
                    notifs.append(msg)

        try:
            # 1. Initialize
            send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": True}}}})
            init_resp, _ = read_until_id(1)
            self.assertEqual(init_resp["result"]["protocolVersion"], 1)
            self.assertTrue(init_resp["result"]["agentCapabilities"]["loadSession"])
            self.assertTrue(init_resp["result"]["agentCapabilities"]["promptCapabilities"]["image"])

            # 2. session/new + available_commands_update
            send({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(self.project), "mcpServers": []}})
            new_resp, _ = read_until_id(2)
            sid = new_resp["result"]["sessionId"]
            self.assertTrue(new_resp["result"]["models"]["availableModels"])
            self.assertTrue(new_resp["result"]["modes"]["availableModes"])
            self.assertTrue(new_resp["result"]["configOptions"])
            cmd_notif = json.loads(s2c.readline(timeout=5.0))
            self.assertEqual(cmd_notif["params"]["update"]["sessionUpdate"], "available_commands_update")
            self.assertEqual(len(cmd_notif["params"]["update"]["availableCommands"]), 19)

            # 3. Configure model & mode
            send({"jsonrpc": "2.0", "id": 3, "method": "session/set_config_option", "params": {"sessionId": sid, "configId": "model", "value": "agy:gemini-helium-low:low"}})
            cfg_resp, _ = read_until_id(3)
            self.assertIn("configOptions", cfg_resp["result"])

            # 4. Prompt with image attachment + ask mode approval -> real permission request round-trip!
            send({
                "jsonrpc": "2.0",
                "id": 4,
                "method": "session/prompt",
                "params": {
                    "sessionId": sid,
                    "prompt": [
                        {"type": "text", "text": "Update app.py using the screenshot"},
                        {"type": "image", "mimeType": "image/png", "data": base64.b64encode(TINY_PNG).decode("ascii")},
                    ],
                },
            })
            prompt_resp, notifs = read_until_id(4, auto_approve=True)
            self.assertEqual(prompt_resp["result"]["stopReason"], "end_turn")
            self.assertTrue(any(n.get("method") == "session/request_permission" for n in notifs))
            self.assertTrue(any(
                n.get("method") == "session/update" and n["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
                for n in notifs
            ))
            self.assertTrue(any(
                n.get("method") == "session/update" and n["params"]["update"].get("sessionUpdate") == "tool_call"
                for n in notifs
            ))

            # 5. Unsupported content block rejected clearly
            send({
                "jsonrpc": "2.0",
                "id": 5,
                "method": "session/prompt",
                "params": {"sessionId": sid, "prompt": [{"type": "audio", "data": "AAAA", "mimeType": "audio/wav"}]},
            })
            err_resp, _ = read_until_id(5)
            self.assertIn("error", err_resp)
            self.assertIn("Unsupported ACP content block", err_resp["error"]["message"])

            # 6. session/load & session/list
            send({"jsonrpc": "2.0", "id": 6, "method": "session/list", "params": {"cwd": str(self.project)}})
            list_resp, _ = read_until_id(6)
            self.assertTrue(any(s["sessionId"] == sid for s in list_resp["result"]["sessions"]))

            send({"jsonrpc": "2.0", "id": 7, "method": "session/load", "params": {"sessionId": sid, "cwd": str(self.project)}})
            load_resp, load_notifs = read_until_id(7)
            self.assertEqual(load_resp["result"]["sessionId"], sid)
            self.assertTrue(any(
                n.get("method") == "session/update" and n["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
                for n in load_notifs
            ))

            # 7. Cancellation during slow prompt
            mock.delay = 4.0
            send({"jsonrpc": "2.0", "id": 8, "method": "session/set_mode", "params": {"sessionId": sid, "modeId": "read-only"}})
            read_until_id(8)
            send({"jsonrpc": "2.0", "id": 9, "method": "session/prompt", "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "Inspect app.py slowly"}]}})
            time.sleep(0.25)
            send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
            cancel_resp, _ = read_until_id(9)
            self.assertEqual(cancel_resp["result"]["stopReason"], "cancelled")
        finally:
            c2s.close()
            t.join(timeout=5.0)

    def test_settings_update_and_safe_cache_clear(self):
        st = SettingsManager.get_settings(self.project)
        self.assertEqual(st["weekly_reserve_percent"], 15)
        updated = SettingsManager.update_settings({
            "weekly_reserve_percent": 20,
            "studio": {"default_permission_mode": "read-only", "theme": "light"},
        }, self.project)
        self.assertEqual(updated["weekly_reserve_percent"], 20)
        self.assertEqual(updated["studio"]["default_permission_mode"], "read-only")
        self.assertEqual(updated["studio"]["theme"], "light")

        # Create session + cooldown, clear cache, verify session survives while cooldown is removed
        store = SessionStore(self.runtime / "studio" / "sessions")
        s = store.create(self.project, self.project, "Keep Me")
        cd = self.runtime / "cooldown-codex.json"
        cd.write_text('{"until": 9999999999}', encoding="utf-8")
        res = SettingsManager.clear_cache()
        self.assertTrue(res["cleared"])
        self.assertFalse(cd.exists())
        self.assertIsNotNone(store.get(self.project, s["id"]))

    def test_studio_jsonrpc_server_roundtrip(self):
        c2s = QueueIO()
        s2c = QueueIO()
        srv = StudioServer(cwd=self.project, stdin=c2s, stdout=s2c, client_factory=lambda cfg: MockClient())
        t = threading.Thread(target=srv.serve, daemon=True)
        t.start()
        try:
            c2s.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "studio/initialize", "params": {}}) + "\n")
            resp = json.loads(s2c.readline(timeout=5.0))
            self.assertEqual(resp["id"], 1)
            self.assertEqual(len(resp["result"]["slash_commands"]), 19)
            self.assertEqual(len(resp["result"]["permission_modes"]), len(PERMISSION_MODES))

            c2s.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "studio/context/search", "params": {"query": "helper"}}) + "\n")
            ctx_resp = json.loads(s2c.readline(timeout=5.0))
            self.assertTrue(any("helper.py" in it["label"] for it in ctx_resp["result"]["items"]))
        finally:
            c2s.close()
            t.join(timeout=5.0)

    def test_usage_refresh_does_not_block_control_requests(self):
        waiting = threading.Event()
        release = threading.Event()

        class UsageClient(MockClient):
            def discover_codex(self, usage):
                waiting.set()
                if not release.wait(5):
                    raise WorkerError("Fixture timeout")
                return [m for m in MOCK_MODELS if m.provider == "codex"], {"codex": {
                    "5h": {"remaining": 71, "reset": time.time() + 600},
                    "weekly": {"remaining": 42, "reset": time.time() + 3600},
                }}

        c2s, s2c = QueueIO(), QueueIO()
        server = StudioServer(cwd=self.project, stdin=c2s, stdout=s2c, client_factory=lambda cfg: UsageClient())
        thread = threading.Thread(target=server.serve, daemon=True)
        thread.start()
        try:
            c2s.write(json.dumps({"id": 10, "method": "studio/catalog",
                                  "params": {"refresh": True, "providers": ["codex"]}}) + "\n")
            self.assertTrue(waiting.wait(3))
            c2s.write(json.dumps({"id": 11, "method": "studio/worker/list", "params": {}}) + "\n")
            self.assertEqual(json.loads(s2c.readline(timeout=3))["id"], 11)
            release.set()
            update = json.loads(s2c.readline(timeout=4))
            self.assertEqual(update["id"], 10)
            self.assertEqual(update["result"]["quotas"]["codex"]["5h"]["used"], 29)
            self.assertEqual(update["result"]["usage"]["agy-gemini"]["status"], "STALE")
        finally:
            release.set()
            c2s.close()
            thread.join(timeout=5)

    def test_fake_approval_and_unowned_stored_attachment_are_rejected(self):
        engine = StudioEngine(self.project, client_factory=lambda cfg: MockClient())
        session_id = engine.get_or_create_session()["id"]
        engine._active_runs[session_id] = {"approvals": {}}
        with self.assertRaises(WorkerError):
            engine.resolve_approval(session_id, "write-fake", "session")
        self.assertNotIn(session_id, engine._session_write_grants)
        with self.assertRaises(WorkerError):
            engine.attachments.resolve(session_id, self.project, {
                "id": "012345abcdef", "supported": True, "stored_path": str(self.project / "app.py"),
            })

    def test_file_revert_preserves_the_staged_snapshot(self):
        target = self.project / "notes.txt"
        target.write_text("staged change\n", encoding="utf-8")
        subprocess.run([self.git_path, "add", "notes.txt"], cwd=self.project, check=True)
        target.write_text("unstaged change\n", encoding="utf-8")
        self.assertTrue(GitDiffManager.revert_file(self.project, "notes.txt")["reverted"])
        self.assertEqual(target.read_text(encoding="utf-8"), "staged change\n")
        staged = subprocess.check_output([self.git_path, "show", ":notes.txt"], cwd=self.project).decode()
        self.assertEqual(staged, "staged change\n")


if __name__ == "__main__":
    unittest.main()
