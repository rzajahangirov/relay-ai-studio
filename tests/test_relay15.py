"""Offline release verification against real Git and mocked provider protocols."""
import contextlib
import io
import json
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from relay_ai_studio import orchestrator as orch
from relay_ai_studio.live_workers import CodexTurn, LiveControl
from relay_ai_studio.processes import WorkerError
from relay_ai_studio.providers import Model, account_fingerprint
from relay_ai_studio.relay_cli import supervisor_cli
from relay_ai_studio.relay_state import Performance, ProjectMemory, TaskJournal
from relay_ai_studio.relay_worktree import IsolatedWrites, IsolationUnavailable
from relay_ai_studio.studio_core import StudioEngine, StudioServer
from relay_ai_studio.supervisor import workspace_files
from tests import test_studio_acp as fixtures
from tests.test_live_workers import FakeCodex, RESULT
from tests.test_supervisor import PIN, decision, node, outcome


class GitAndStateTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.StudioAndACPTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root = self.case.project
        self.directory = orch.directory_for(self.root)

    def supervisor(self):
        engine = StudioEngine(cwd=self.root, client_factory=lambda _: fixtures.MockClient())
        self.addCleanup(engine.shutdown)
        session = engine.get_or_create_session()
        engine.set_session_config(session["id"], {"execution_mode": "supervisor", "permission_mode": "workspace",
            "supervisor": {"model": PIN}})
        return engine, session["id"]

    def test_independent_writers_are_concurrent_in_detached_worktrees(self):
        engine, sid = self.supervisor()
        notes = self.root / "notes.txt"
        prior = iter([decision({**node("prior", mode="write"), "file_ownership": ["notes.txt", "local.txt"]}),
                      decision(action="finish")])

        def existing_change(client, model, cwd, root, prompt, readonly, full_access, control, stopped, seconds, schema, parse):
            if "Relay Supervisor instruction template" in prompt:
                return parse(json.dumps(next(prior)), root)
            (root / "notes.txt").write_text("dirty but authorized baseline\n", encoding="utf-8")
            (root / "local.txt").write_text("untracked baseline\n", encoding="utf-8")
            return parse(outcome(), root)

        with patch("relay_ai_studio.supervisor.invoke_provider", side_effect=existing_change):
            result = engine.run_prompt(sid, "Implement previous notes", blocking=True)
            self.assertEqual(result["status"], "completed", TaskJournal(self.directory).get(session_id=sid).get("reason"))
        pinned = orch.git_state(self.root)
        plans = iter([decision(node("first", mode="write"), node("second", mode="write", filename="new.txt")),
                      decision(action="finish")])
        barrier = threading.Barrier(2)
        checkouts = []

        def invoke(client, model, cwd, root, prompt, readonly, full_access, control, stopped, seconds, schema, parse):
            if "Relay Supervisor instruction template" in prompt:
                return parse(json.dumps(next(plans)), root)
            self.assertNotEqual(root, self.root)
            self.assertEqual((root / "notes.txt").read_text(), "dirty but authorized baseline\n")
            self.assertEqual((root / "local.txt").read_text(), "untracked baseline\n")
            checkouts.append(root)
            data = json.loads(prompt.split("Relay data: ", 1)[1])
            filename = "new.txt" if "new.txt" in json.dumps(data) else "notes.txt"
            (root / filename).write_text(f"worker {filename}\n", encoding="utf-8")
            barrier.wait(timeout=10)
            self.assertFalse((self.root / "new.txt").exists())
            self.assertEqual(notes.read_text(), "dirty but authorized baseline\n")
            return parse(outcome(), root)

        with patch("relay_ai_studio.supervisor.invoke_provider", side_effect=invoke):
            result = engine.run_prompt(sid, "Implement two independent file changes", blocking=True)
        task = TaskJournal(self.directory).get(session_id=sid)
        self.assertEqual(result["status"], "completed", task.get("reason"))
        self.assertEqual(len(set(checkouts)), 2)
        self.assertFalse(any(path.exists() for path in checkouts))
        self.assertEqual(notes.read_text(), "worker notes.txt\n")
        self.assertEqual((self.root / "new.txt").read_text(), "worker new.txt\n")
        self.assertEqual((self.root / "local.txt").read_text(), "untracked baseline\n")
        for key in ("head", "index"):
            self.assertEqual(pinned[key], orch.git_state(self.root)[key])

    def patch_fixture(self):
        ledger = IsolatedWrites(self.root, self.directory, uuid4().hex)
        base, changed = orch.git_state(self.root), workspace_files(self.root)
        assigned = {"id": "worker", "file_ownership": ["notes.txt"]}
        ledger.available(base, changed, "workspace")
        job = ledger.prepare(assigned, base, changed)
        (job.path / "notes.txt").write_text("isolated result\n", encoding="utf-8")
        output = workspace_files(job.path)
        names = ledger.changes(job, assigned, changed, output)
        ledger.stage_patch(job, names, output)
        return ledger, job

    def test_foreign_primary_edit_is_preserved_and_patch_retained(self):
        ledger, job = self.patch_fixture()
        target = self.root / "notes.txt"
        target.write_text("new user edit\n", encoding="utf-8")
        with self.assertRaisesRegex(WorkerError, "Primary file changed"):
            ledger.integrate(job, lambda: workspace_files(self.root))
        self.assertEqual(target.read_text(), "new user edit\n")
        self.assertEqual((job.path / "notes.txt").read_text(), "isolated result\n")
        self.assertFalse(ledger.cleanup(job))

    def test_partly_applied_patch_recovery_is_idempotent_and_retains_later_work(self):
        ledger, job = self.patch_fixture()
        ledger.record(job, status="integrating")
        (self.root / "notes.txt").write_bytes((job.path / "notes.txt").read_bytes())
        resumed, status = ledger.load_job(job.owner)
        self.assertEqual(status["status"], "integrating")
        self.assertEqual(ledger.integrate(resumed, lambda: workspace_files(self.root)), ["notes.txt"])
        (job.path / "later.txt").write_text("unresolved work", encoding="utf-8")
        self.assertFalse(ledger.cleanup(resumed))
        self.assertTrue((job.path / "later.txt").exists())

    def test_staged_baseline_falls_back_without_changing_index(self):
        (self.root / "notes.txt").write_text("staged by user\n", encoding="utf-8")
        self.assertEqual(orch.git(self.root, ["add", "notes.txt"])[0], 0)
        before = orch.git_state(self.root)
        ledger = IsolatedWrites(self.root, self.directory, uuid4().hex)
        with self.assertRaisesRegex(IsolationUnavailable, "staged baseline"):
            ledger.available(before, workspace_files(self.root), "workspace")
        self.assertEqual(before["index"], orch.git_state(self.root)["index"])

    def test_memory_scope_dedup_conflict_and_invalidated_source(self):
        api = StudioServer(cwd=self.root, client_factory=lambda _: fixtures.MockClient())
        self.addCleanup(api.engine.shutdown)
        api.dispatch("studio/memory/update", {"scope": "global", "action": "enable", "enabled": True})
        record = {"action": "add", "text": "Prefer focused tests", "kind": "preference", "topic": "tests", "persistent": True}
        api.dispatch("studio/memory/update", {"scope": "global", **record})
        api.dispatch("studio/memory/update", {"scope": "global", **record, "text": " prefer   focused tests "})
        self.assertEqual(len(api.dispatch("studio/memory/get", {"scope": "global"})["entries"]), 1)
        self.assertFalse(api.dispatch("studio/memory/get", {})["entries"])
        memory = ProjectMemory(self.directory, root=self.root)
        memory.update("enable", {"enabled": True})
        memory.update("add", {**record, "source": "notes.txt"})
        memory.update("add", {**record, "text": "Prefer full tests"})
        self.assertEqual({row["status"] for row in memory.view()["entries"]}, {"conflict"})
        self.assertFalse(memory.relevant("tests"))
        (self.root / "notes.txt").write_text("changed evidence", encoding="utf-8")
        self.assertEqual({row["status"] for row in memory.view()["entries"]}, {"outdated", "current"})

    def test_statistics_exclude_infrastructure_from_quality_rate_and_record_samples(self):
        performance = Performance(self.directory)
        performance.update(enabled=True)
        model = Model(*PIN.split(":"))
        for _ in range(5):
            performance.record(model, "Reviewer", "review", "completed", 3, True,
                               tests=[{"exit_code": 0}], tokens={"inputTokens": 10})
        performance.record(model, "Reviewer", "review", "quota", 1)
        row, = performance.analytics()["rows"]
        self.assertEqual(row["samples"], 6)
        self.assertEqual(row["verified_completion_rate"], 1)
        self.assertEqual(row["provider_last_samples"]["count"], 5)
        self.assertTrue(performance.hints([model]))
        performance.update(reset=True)
        self.assertFalse(performance.analytics()["rows"])

    def test_supervisor_cli_uses_existing_session_and_task_journal(self):
        engine, sid = self.supervisor()
        with contextlib.redirect_stdout(io.StringIO()) as output, patch("relay_ai_studio.supervisor.invoke_provider",
                return_value=decision(action="finish")) as mock:
            status = supervisor_cli(engine, sid, "Explain this repository")
        self.assertEqual(status, 0, output.getvalue())
        self.assertEqual(mock.call_count, 1)
        self.assertEqual(TaskJournal(self.directory).get(session_id=sid)["status"], "completed")

    def test_overlapping_file_owners_are_serialized_and_integrated_cleanly(self):
        engine, sid = self.supervisor()
        plans = iter([
            decision(node("first", mode="write", filename="notes.txt"),
                     node("second", mode="write", filename="notes.txt")),
            decision(action="finish"),
        ])
        active_writers = 0
        max_concurrent = 0
        counter_lock = threading.Lock()
        call_order = []

        def invoke(client, model, cwd, root, prompt, readonly, full_access, control, stopped, seconds, schema, parse):
            nonlocal active_writers, max_concurrent
            if "Relay Supervisor instruction template" in prompt:
                return parse(json.dumps(next(plans)), root)
            with counter_lock:
                active_writers += 1
                max_concurrent = max(max_concurrent, active_writers)
            try:
                idx = len(call_order) + 1
                call_order.append(idx)
                (root / "notes.txt").write_text(f"sequential edit {idx}\n", encoding="utf-8")
                return parse(outcome(), root)
            finally:
                with counter_lock:
                    active_writers -= 1

        with patch("relay_ai_studio.supervisor.invoke_provider", side_effect=invoke):
            result = engine.run_prompt(sid, "Update notes.txt in two overlapping steps", blocking=True)
        task = TaskJournal(self.directory).get(session_id=sid)
        self.assertEqual(result["status"], "completed", task.get("reason"))
        self.assertEqual(max_concurrent, 1)
        self.assertEqual(call_order, [1, 2])
        self.assertEqual((self.root / "notes.txt").read_text(), "sequential edit 2\n")
        subtasks = task["supervisor_plan"]["subtasks"]
        self.assertEqual(subtasks[0]["serialized_with"], ["second"])
        self.assertEqual(subtasks[1]["serialized_with"], ["first"])

    def test_isolated_worker_undeclared_edit_and_deletion_are_blocked_and_retained(self):
        ledger = IsolatedWrites(self.root, self.directory, uuid4().hex)
        base, changed = orch.git_state(self.root), workspace_files(self.root)
        assigned = {"id": "worker", "file_ownership": ["notes.txt"]}
        job = ledger.prepare(assigned, base, changed)
        # Undeclared file edit outside ownership
        (job.path / "notes.txt").write_text("owned edit\n", encoding="utf-8")
        (job.path / "rogue.txt").write_text("undeclared\n", encoding="utf-8")
        with self.assertRaisesRegex(WorkerError, "undeclared changes"):
            ledger.changes(job, assigned, changed, workspace_files(job.path))
        (job.path / "rogue.txt").unlink()
        # File deletion is blocked as a separate safety operation
        (job.path / "notes.txt").unlink()
        with self.assertRaisesRegex(WorkerError, "file deletion"):
            ledger.changes(job, assigned, changed, workspace_files(job.path))
        # Primary workspace remains completely untouched and worktree is retained
        self.assertEqual((self.root / "notes.txt").read_text(), "initial notes\n")
        self.assertFalse(ledger.cleanup(job))
        self.assertTrue(job.path.exists())

    def test_multi_file_integration_rolls_back_atomically_on_conflict(self):
        ledger = IsolatedWrites(self.root, self.directory, uuid4().hex)
        base, changed = orch.git_state(self.root), workspace_files(self.root)
        assigned = {"id": "worker", "file_ownership": ["notes.txt", "app.py"]}
        job = ledger.prepare(assigned, base, changed)
        (job.path / "notes.txt").write_text("new notes\n", encoding="utf-8")
        (job.path / "app.py").write_text("new app\n", encoding="utf-8")
        out = workspace_files(job.path)
        names = ledger.changes(job, assigned, changed, out)
        ledger.stage_patch(job, names, out)
        orig_notes = (self.root / "notes.txt").read_text()
        orig_app = (self.root / "app.py").read_text()
        # Simulate failure on second file write during integration
        real_replace = __import__("relay_ai_studio.relay_worktree", fromlist=["*"]).replace
        calls = 0

        def fail_second(path, data, mode=None):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated disk error on second file")
            return real_replace(path, data, mode)

        with patch("relay_ai_studio.relay_worktree.replace", side_effect=fail_second):
            with self.assertRaises(OSError):
                ledger.integrate(job, lambda: workspace_files(self.root))
        self.assertEqual((self.root / "notes.txt").read_text(), orig_notes)
        self.assertEqual((self.root / "app.py").read_text(), orig_app)
        self.assertEqual(ledger.load_job(job.owner)[1]["status"], "conflict")

    def test_memory_edit_delete_clear_secret_blocking_and_bounded_injection(self):
        api = StudioServer(cwd=self.root, client_factory=lambda _: fixtures.MockClient())
        self.addCleanup(api.engine.shutdown)
        api.dispatch("studio/memory/update", {"scope": "project", "action": "enable", "enabled": True})
        # Reject secret text and secret source paths
        with self.assertRaisesRegex(WorkerError, "safe project information"):
            api.dispatch("studio/memory/update", {"scope": "project", "action": "add",
                                                  "text": "api_key = sk-proj-1234567890abcdef1234"})
        with self.assertRaisesRegex(WorkerError, "protected path"):
            api.dispatch("studio/memory/update", {"scope": "project", "action": "add",
                                                  "text": "Config note", "source": ".env"})
        # Global memory rejects project sources and project-only kinds
        api.dispatch("studio/memory/update", {"scope": "global", "action": "enable", "enabled": True})
        with self.assertRaisesRegex(WorkerError, "Global memory accepts"):
            api.dispatch("studio/memory/update", {"scope": "global", "action": "add",
                                                  "text": "Project detail", "source": "notes.txt", "kind": "stack"})
        # Add 8 distinct persistent entries -> relevant() stays bounded to <= 4
        ids = []
        for idx in range(8):
            view = api.dispatch("studio/memory/update", {"scope": "project", "action": "add",
                                                         "text": f"Architecture rule {idx} for auth", "kind": "architecture",
                                                         "persistent": True})
            ids.append(view["entries"][-1]["id"])
        mem = ProjectMemory(self.directory, root=self.root)
        injected = mem.relevant("auth architecture")
        self.assertEqual(len(injected), 4)
        # Edit and remove
        api.dispatch("studio/memory/update", {"scope": "project", "action": "edit", "id": ids[0],
                                              "text": "Updated architecture rule 0", "kind": "architecture"})
        self.assertTrue(any(e["text"] == "Updated architecture rule 0" for e in mem.view()["entries"]))
        api.dispatch("studio/memory/update", {"scope": "project", "action": "remove", "id": ids[0]})
        self.assertFalse(any(e["id"] == ids[0] for e in mem.view()["entries"]))
        # Clear requires explicit confirmation
        with self.assertRaisesRegex(WorkerError, "Confirm clearing"):
            api.dispatch("studio/memory/update", {"scope": "project", "action": "clear"})
        cleared = api.dispatch("studio/memory/update", {"scope": "project", "action": "clear", "confirm": True})
        self.assertEqual(cleared["entries"], [])

    def test_analytics_feedback_and_adaptive_hints_wired_into_supervisor_prompt(self):
        api = StudioServer(cwd=self.root, stdout=io.StringIO(), client_factory=lambda _: fixtures.MockClient())
        self.addCleanup(api.engine.shutdown)
        sid = api.engine.get_or_create_session()["id"]
        api.engine.set_session_config(sid, {"execution_mode": "supervisor", "permission_mode": "read-only",
                                            "supervisor": {"model": PIN}})
        perf = Performance(self.directory)
        perf.update(enabled=True)
        model = Model(*PIN.split(":"))
        for _ in range(6):
            perf.record(model, "Reviewer", "review", "completed", 4, True, tests=[{"exit_code": 0}])

        seen_prompts = []

        def invoke(client, model, cwd, root, prompt, readonly, full_access, control, stopped, seconds, schema, parse):
            seen_prompts.append(prompt)
            return parse(json.dumps(decision(action="finish")), root)

        with patch("relay_ai_studio.supervisor.invoke_provider", side_effect=invoke):
            res = api.engine.run_prompt(sid, "Review architecture", blocking=True)
        self.assertEqual(res["status"], "completed")
        self.assertTrue(seen_prompts)
        data = json.loads(seen_prompts[0].split("Relay data: ", 1)[1])
        self.assertIn(PIN, data["performance"])
        self.assertEqual(data["performance"][PIN]["quality_samples"], 6)
        self.assertEqual(data["performance"][PIN]["confidence"], "medium")
        # Operator feedback on completed task
        task = TaskJournal(self.directory).get(session_id=sid)
        fb = api.dispatch("studio/performance/feedback", {"session_id": sid, "task_id": task["id"], "rating": "helpful"})
        self.assertEqual(fb["rating"], "helpful")
        self.assertEqual(perf.hints([model])[PIN]["helpful_feedback"], 1)

    def test_cli_supervisor_and_task_id_resume_routing(self):
        import argparse

        engine, sid = self.supervisor()
        # Missing --session-id is rejected
        bad_args = argparse.Namespace(tier=None, provider=None, model=None, allow_cross_provider=False,
                                      read_only=False, models=False, refresh=False, max_invocations=None,
                                      interactive=False, task_id=None, session_id=None, words=["supervisor", "Inspect"])
        with patch("pathlib.Path.cwd", return_value=self.root):
            with self.assertRaisesRegex(WorkerError, "--session-id"):
                orch.handle(bad_args)
        # Valid supervisor CLI routes through supervisor_cli
        good_args = argparse.Namespace(**{**vars(bad_args), "session_id": sid})
        with patch("pathlib.Path.cwd", return_value=self.root), \
             patch("relay_ai_studio.relay_cli.supervisor_cli", return_value=0) as mocked_cli:
            self.assertEqual(orch.handle(good_args), 0)
            self.assertEqual(mocked_cli.call_args.args[1], sid)
            self.assertEqual(mocked_cli.call_args.args[2], "Inspect")
        # Task-ID resume for a paused Supervisor checkpoint routes to supervisor_cli with that task_id
        paused_id = uuid4().hex
        TaskJournal(self.directory).save({
            "id": paused_id, "task": "Paused task", "status": "paused", "execution_mode": "supervisor",
            "studio_session_id": sid, "cwd": str(self.root), "workers": [], "created": orch.utc(), "updated": orch.utc(),
        })
        resume_args = argparse.Namespace(**{**vars(bad_args), "task_id": paused_id, "words": ["resume"]})
        with patch("pathlib.Path.cwd", return_value=self.root), \
             patch("relay_ai_studio.relay_cli.supervisor_cli", return_value=0) as mocked_resume:
            self.assertEqual(orch.handle(resume_args), 0)
            self.assertEqual(mocked_resume.call_args.args[1], sid)
            self.assertEqual(mocked_resume.call_args.args[3], paused_id)

    def test_release_deploy_lock_and_checksum_rollback_on_relay15_files(self):
        import tempfile
        from pathlib import Path
        from relay_ai_studio import relay_release
        from relay_ai_studio.processes import ProjectLock

        with tempfile.TemporaryDirectory(prefix="relay15-rel-") as td:
            base = Path(td)
            install, staged, snap = base / "install", base / "staged", base / "backup"
            install.mkdir()
            staged.mkdir()
            (install / "runtime" / "projects" / "p1").mkdir(parents=True)
            for name in relay_release.FILES:
                for root_dir, body in ((install, f"v1.4 {name}"), (staged, f"v1.5 {name}")):
                    f = root_dir / name
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_text(body, encoding="utf-8")
            # Active task lock blocks deployment
            with ProjectLock(install / "runtime" / "projects" / "p1" / "task.lock"):
                with self.assertRaisesRegex(WorkerError, "already owns"):
                    relay_release.deploy(install, staged, snap)
            self.assertFalse(snap.exists())
            # Clean deploy succeeds and verifies every file including relay_worktree.py and relay_cli.py
            relay_release.deploy(install, staged, snap)
            self.assertEqual((install / "relay_worktree.py").read_text(), "v1.5 relay_worktree.py")
            # Checksum tampering in backup is detected and refused before restoring
            tampered = snap / "source" / "relay_worktree.py"
            saved_bytes = tampered.read_bytes()
            tampered.write_text("corrupted", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                relay_release.restore_source(install, snap)
            tampered.write_bytes(saved_bytes)
            relay_release.restore_source(install, snap)
            self.assertEqual((install / "relay_worktree.py").read_text(), "v1.4 relay_worktree.py")


class NativeAccountFixture(FakeCodex):
    def __init__(self, account, *, missing=False):
        super().__init__()
        self.account = account
        self.missing = missing

    def send(self, line):
        packet = json.loads(line)
        method = packet.get("method")
        if method not in {"account/read", "thread/resume", "thread/start", "turn/start"}:
            return super().send(line)
        self.sent.append(packet)
        rid, params = packet["id"], packet["params"]
        if method == "account/read":
            result = {"account": {"type": "chatgpt"}, "userId": self.account}
        elif method == "thread/resume" and self.missing:
            self.lines.append({"id": rid, "error": {"message": "unknown thread"}})
            return
        elif method in {"thread/start", "thread/resume"}:
            result = {"thread": {"id": "th"}, "model": params["model"], "cwd": params["cwd"],
                      "activePermissionProfile": {"id": "relay-orchestrator"}, "approvalsReviewer": "user",
                      "approvalPolicy": "never", "sandbox": {"type": "readOnly"}}
        else:
            self.lines.append({"id": rid, "result": {"turn": {"id": "turn"}}})
            self.emit("thread/tokenUsage/updated", turnId="other", tokenUsage={"last": {"inputTokens": 99}})
            self.emit("thread/tokenUsage/updated", turnId="turn", tokenUsage={"last": {"inputTokens": 17}})
            self.emit("item/completed", item={"type": "agentMessage", "text": json.dumps(RESULT)})
            self.emit("turn/completed", turn={"id": "turn", "status": "completed"})
            return
        self.lines.append({"id": rid, "result": result})


class NativeResumeTests(unittest.TestCase):
    def test_same_account_native_resume_then_missing_thread_falls_back(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for missing in (False, True):
                with self.subTest(missing=missing):
                    wire = NativeAccountFixture("account-a", missing=missing)
                    events = []
                    self.assertEqual(self.run_native(wire, root, events), RESULT)
                    methods = [message.get("method") for message in wire.sent]
                    self.assertEqual(methods.count("thread/resume"), 1)
                    self.assertEqual(methods.count("thread/start"), int(missing))
                    self.assertEqual(methods.count("turn/start"), 1)
                    self.assertTrue(any(key == "native-thread" and details["resumed"] is not missing
                                        for key, _, details in events))
                    self.assertEqual([details["tokens"]["inputTokens"] for key, _, details in events
                                      if key == "turn-usage"], [17])

    def test_changed_account_sends_no_native_id_or_project_prompt(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            wire = NativeAccountFixture("account-b")
            with self.assertRaisesRegex(WorkerError, "account changed"):
                self.run_native(wire, Path(folder), [])
            self.assertEqual([message.get("method") for message in wire.sent], ["initialize", "initialized", "account/read"])

    def test_isolated_worktree_refuses_escalation_and_cwd_mismatch(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            luna = Model("codex", "gpt-6-luna", "low")
            # 1. Policy mismatch (approvalPolicy != never) refused with isolated message
            wire_bad_policy = FakeCodex(honor_policy=False)
            turn = CodexTurn(wire_bad_policy, LiveControl(lambda *e: None), lambda: False, root,
                             False, {}, lambda m: m, isolated=True)
            with self.assertRaisesRegex(WorkerError, "no-escalation policy for isolated writes"):
                turn.run(luna, root, "Edit file", 2, lambda r, _: json.loads(r))
            # 2. Unexpected escalation request inside isolated worktree is declined & aborted
            class IsolatedCwdCodex(FakeCodex):
                def send(self, line):
                    pkt = json.loads(line)
                    if pkt.get("method") == "thread/start":
                        self.sent.append(pkt)
                        self.lines.append({"id": pkt["id"], "result": {
                            "thread": {"id": "th"}, "model": pkt["params"]["model"], "cwd": str(root),
                            "activePermissionProfile": {"id": "relay-orchestrator"}, "approvalsReviewer": "user",
                            "approvalPolicy": "never", "sandbox": {"type": "workspaceWrite", "networkAccess": False},
                        }})
                        return
                    super().send(line)

            wire_esc = IsolatedCwdCodex()
            turn2 = CodexTurn(wire_esc, LiveControl(lambda *e: None), lambda: False, root,
                              False, {}, lambda m: m, isolated=True)
            with self.assertRaisesRegex(WorkerError, "isolated worktree sandbox"):
                turn2.run(luna, root, "Edit file", 2, lambda r, _: json.loads(r))
            # 3. Missing/mismatched reported cwd in isolated mode is rejected before turn/start
            wire_no_cwd = FakeCodex(honor_policy=True)
            turn3 = CodexTurn(wire_no_cwd, LiveControl(lambda *e: None), lambda: False, root,
                              False, {}, lambda m: m, isolated=True)
            with self.assertRaisesRegex(WorkerError, "thread workspace"):
                turn3.run(luna, root, "Edit file", 2, lambda r, _: json.loads(r))

    def test_mid_turn_account_updated_aborts_and_invalidates_cache(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            class MidTurnAccountShift(NativeAccountFixture):
                def send(self, line):
                    pkt = json.loads(line)
                    if pkt.get("method") == "turn/start":
                        self.sent.append(pkt)
                        self.lines.append({"id": pkt["id"], "result": {"turn": {"id": "turn"}}})
                        self.emit("turn/started", turn={"id": "turn"})
                        self.lines.append({"method": "account/updated", "params": {}})
                        return
                    super().send(line)

            wire = MidTurnAccountShift("account-a")
            events = []
            with patch("relay_ai_studio.orchestrator.invalidate_account") as inv:
                with self.assertRaisesRegex(WorkerError, "account change during execution"):
                    self.run_native(wire, root, events)
                inv.assert_called_with("codex")
            self.assertTrue(any(kind == "account-change" for kind, _, _ in events))

    def run_native(self, wire, root, events):
        expected = account_fingerprint({"type": "chatgpt", "accountId": "account-a"}, root)
        turn = CodexTurn(wire, LiveControl(lambda *event: events.append(event)), lambda: False, root,
                         True, None, lambda message: message, deny_escalation=True,
                         expected_account=expected, account_home=root)
        return turn.run(Model(*PIN.split(":")), root, "Portable prompt fixture", 2,
                        lambda response, _: json.loads(response), persist_native=True, native_thread="th")
