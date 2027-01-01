"""Dual-mode regression coverage with isolated project and mocked providers."""
import json
from pathlib import Path
import threading
import tempfile
import unittest
from unittest.mock import patch

from relay_ai_studio import orchestrator as orch
from relay_ai_studio.processes import WorkerError
from relay_ai_studio.providers import Clients, Model
from relay_ai_studio.relay_state import Performance, ProjectMemory, TaskJournal
from relay_ai_studio.supervisor import InvalidDecision, validate_decision
from relay_ai_studio.relay_release import FILES, deploy, restore_source

from relay_ai_studio.studio_core import GitDiffManager, StudioEngine, StudioServer
from tests.test_studio_acp import MockClient
from tests import test_studio_acp as fixtures

PIN = "codex:gpt-6.2-sol:medium"


def node(identity, *, mode="read", dependency=(), pin=PIN, filename="notes.txt"):
    return {"id": identity, "assignment": "Implement report" if mode == "write" else "Review task context",
            "dependencies": list(dependency), "role": "Engineer", "model": pin, "access": mode,
            "capabilities": ["files"], "expected_files": [filename], "file_ownership": [filename] if mode == "write" else [],
            "expected_outputs": ["Report observed changes"], "verification_steps": ["Inspect workspace"]}


def decision(*subtasks, action="plan", supersede=()):
    return {"version": 1, "action": action, "summary": "Mock decision", "acceptance_criteria": ["Observe the change"],
            "subtasks": list(subtasks), "supersede": list(supersede), "unverified_criteria": []}


def outcome(status="completed"):
    return {"status": status, "summary": "Mock result", "files": [], "checks": [], "unresolved": [],
            "remaining_dependencies": [], "next_steps": []}


class DualModeTests(unittest.TestCase):
    def setUp(self):
        case = fixtures.StudioAndACPTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case = case

    def test_legacy_session_defaults_to_standard_and_runs_existing_worker(self):
        adapter = MockClient()
        engine = StudioEngine(cwd=self.case.project, client_factory=lambda _: adapter)
        session = engine.get_or_create_session()
        session.pop("execution_mode", None)
        engine.sessions.save_session(engine.root, session)
        engine.set_session_config(session["id"], {"permission_mode": "workspace", "provider_scope": "codex"})
        result = engine.run_prompt(session["id"], "Implement validation", blocking=True)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(adapter.calls, [("codex_live", False)])
        reopened = engine.get_or_create_session(session["id"])
        self.assertEqual(reopened.get("execution_mode", "standard"), "standard")
        self.assertTrue(reopened["messages"])

    def supervised(self, **options):
        events = []
        engine = StudioEngine(cwd=self.case.project, client_factory=lambda _: MockClient(), event_callback=events.append)
        session = engine.get_or_create_session()
        engine.set_session_config(session["id"], {"execution_mode": "supervisor", "permission_mode": "workspace",
            "supervisor": {"model": PIN, **options}})
        return engine, session["id"], events

    def test_valid_plan_graph_path_and_model_validation(self):
        root = self.case.project

        def eligible(pin, access, required):
            if pin != PIN:
                raise InvalidDecision("Ineligible model or effort.")
            return Model(*pin.split(":"))

        valid = validate_decision(decision(node("first"), node("second", dependency=["first"])),
                                  root, [], eligible, True, 3)
        self.assertEqual(valid[3][1]["selected_effort"], "medium")
        for invalid in (
            decision(node("a", dependency=["b"]), node("b", dependency=["a"])),
            decision(node("a"), node("a")),
            decision(node("a", pin="codex:invented:high")),
            decision(node("a", pin="codex:gpt-6.2-sol:unverified")),
            decision(node("a", filename="../secret.txt")),
            decision(node("a", filename=".env")),
            decision({**node("a"), "capabilities": ["network"]}),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidDecision):
                validate_decision(invalid, root, [], eligible, True, 3)
        with self.assertRaises(InvalidDecision):
            validate_decision(decision(node("a", mode="write")), root, [], eligible, False, 3)

    def test_dynamic_plan_parallel_reads_serial_writes_and_observed_verification(self):
        engine, sid, events = self.supervised()
        plans = iter([decision(node("explore"), node("review"), node("edit", mode="write", dependency=["explore", "review"])),
                      decision(action="finish")])
        barrier = threading.Barrier(2)

        def invoke(client, model, cwd, root, prompt, readonly, full_access, control, stopped, seconds, schema, parse):
            control.emit("process", "", {"pid": 11})
            if "Relay Supervisor instruction template" in prompt:
                self.assertTrue(readonly)
                return parse(json.dumps(next(plans)), root)
            data = json.loads(prompt.split("Relay data: ", 1)[1])
            if readonly:
                barrier.wait(timeout=5)
            else:
                self.assertEqual({d["id"] for d in data["dependencies"]}, {"explore", "review"})
                active = [w["stage"] for w in engine.get_workers_snapshot(sid) if w["active"]]
                self.assertEqual(active, ["edit"])
                (root / "notes.txt").write_text("verified fixture edit", encoding="utf-8")
                control.emit("execution-evidence", "", {"command": "python -m unittest", "exit_code": 0})
            return parse(outcome(), root)

        with patch("relay_ai_studio.supervisor.invoke_provider", side_effect=invoke):
            result = engine.run_prompt(sid, "Implement report", blocking=True)
        self.assertEqual(result["status"], "completed")
        journal = TaskJournal(orch.directory_for(engine.root))
        task = journal.get(session_id=sid)
        self.assertEqual(task["supervisor_status"], "completed_verified")
        self.assertEqual(len(task["workers"]), 5)
        self.assertTrue(any(e["type"] == "supervisor_update" for e in events))

    def test_repair_then_budget_checkpoint_never_starts_unvalidated_plan(self):
        engine, sid, _ = self.supervised(limits={"total": 3, "supervisor": 2})
        malformed = decision(node("a", dependency=["a"]))
        with patch("relay_ai_studio.supervisor.invoke_provider", side_effect=[malformed, malformed]) as call:
            result = engine.run_prompt(sid, "Inspect report options", blocking=True)
        self.assertEqual(result["status"], "paused")
        self.assertEqual(call.call_count, 2)
        task = TaskJournal(orch.directory_for(engine.root)).get(session_id=sid)
        self.assertIn("Circular", call.call_args_list[1].args[4])
        self.assertIn("budget", task["reason"])
        self.assertFalse(task["supervisor_plan"]["subtasks"])

    def test_replan_after_worker_failure_and_resume_preserves_stage(self):
        engine, sid, _ = self.supervised()
        responses = iter([decision(node("first")), WorkerError("timeout"),
                          decision(node("replacement"), supersede=["first"]), outcome(), decision(action="finish")])

        def invoke(*args):
            value = next(responses)
            if isinstance(value, Exception):
                raise value
            return args[-1](value, args[3])

        with patch("relay_ai_studio.supervisor.invoke_provider", side_effect=invoke):
            result = engine.run_prompt(sid, "Inspect report options", blocking=True)
        self.assertEqual(result["status"], "completed")
        task = TaskJournal(orch.directory_for(engine.root)).get(session_id=sid)
        self.assertEqual(task["supervisor_status"], "completed_unverified")
        self.assertEqual([n["status"] for n in task["supervisor_plan"]["subtasks"]], ["superseded", "completed"])
        self.assertEqual(task["supervisor_plan"]["replans"], 1)

    def test_no_parallel_ownership_and_refuses_intervening_edits_on_resume(self):
        engine, sid, _ = self.supervised()
        responses = iter([decision(node("one", mode="write"), node("two", mode="write")), outcome(),
                          WorkerError("quota")])
        invoked = []

        def invoke(*args):
            value = next(responses)
            if isinstance(value, Exception):
                raise value
            if not args[5]:
                invoked.append(args[4])
                (args[3] / "notes.txt").write_text("first write", encoding="utf-8")
            return args[-1](value, args[3])

        with patch("relay_ai_studio.supervisor.invoke_provider", side_effect=invoke):
            result = engine.run_prompt(sid, "Implement report", blocking=True)
        self.assertEqual(result["status"], "paused")
        self.assertEqual(len(invoked), 1)
        checkpoint = TaskJournal(orch.directory_for(engine.root)).get(session_id=sid)
        self.assertEqual(checkpoint["supervisor_plan"]["subtasks"][0]["status"], "completed")
        self.assertEqual(checkpoint["supervisor_plan"]["subtasks"][0]["serialized_with"], ["two"])
        (engine.root / "notes.txt").write_text("user edits", encoding="utf-8")
        with patch("relay_ai_studio.supervisor.invoke_provider") as no_calls:
            result = engine.run_prompt(sid, "", resume=True, task_id=checkpoint["id"], blocking=True)
        self.assertEqual(result["status"], "paused")
        self.assertIn("differs", result["summary"])
        no_calls.assert_not_called()

    def test_pause_then_reopen_resume_preserves_completed_subtasks_and_budget(self):
        engine, sid, _ = self.supervised()
        entered, release = threading.Event(), threading.Event()
        responses = iter([decision(node("first")), outcome()])

        def invoke(*args):
            response = next(responses)
            if "Bounded Relay assignment" in args[4]:
                entered.set()
                self.assertTrue(release.wait(6))
            return args[-1](response, args[3])

        try:
            with patch("relay_ai_studio.supervisor.invoke_provider", side_effect=invoke):
                engine.run_prompt(sid, "Inspect project naming")
                self.assertTrue(entered.wait(6))
                self.assertTrue(engine.supervisor_action(sid, "pause")["accepted"])
                pending = engine._active_runs[sid]["done"]
                release.set()
                self.assertTrue(pending.wait(8))
        finally:
            release.set()
        task = TaskJournal(orch.directory_for(engine.root)).get(session_id=sid)
        self.assertEqual(task["status"], "paused")
        self.assertEqual(task["supervisor_plan"]["subtasks"][0]["status"], "completed")
        reopened = StudioEngine(cwd=engine.root, client_factory=lambda _: MockClient())
        with patch("relay_ai_studio.supervisor.invoke_provider", return_value=decision(action="finish")) as model:
            result = reopened.run_prompt(sid, "", resume=True, task_id=task["id"], blocking=True)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(model.call_count, 1)
        self.assertEqual(TaskJournal(orch.directory_for(engine.root)).get(task["id"], sid)["remaining_budget"]["total"], 3)

    def test_unsupported_provider_terminal_is_rejected_before_worker_start(self):
        engine, sid, _ = self.supervised(providers=["agy"])
        engine.set_session_config(sid, {"allow_cross_provider": True})
        wrong = decision({**node("terminal", pin="agy:gemini-helium-low:low"), "capabilities": ["terminal"]})
        with patch("relay_ai_studio.supervisor.invoke_provider", side_effect=[wrong, decision(action="blocked")]) as invocation:
            result = engine.run_prompt(sid, "Inspect verification tools", blocking=True)
        self.assertEqual(result["status"], "paused")
        self.assertTrue(all("Relay Supervisor instruction template" in c.args[4] for c in invocation.call_args_list))
        self.assertIn("Antigravity workers cannot", invocation.call_args_list[1].args[4])

    def test_review_requires_confirmation_revision_and_project_lock(self):
        server = StudioServer(cwd=self.case.project, client_factory=lambda _: MockClient())
        path = self.case.project / "notes.txt"
        path.write_text("first update\n", encoding="utf-8")
        change = GitDiffManager.get_changes(self.case.project)["files"][0]
        with self.assertRaisesRegex(WorkerError, "Confirm"):
            server.dispatch("studio/diff/revert_file", {"path": "notes.txt"})
        path.write_text("subsequent user change\n", encoding="utf-8")
        with self.assertRaisesRegex(WorkerError, "diff changed"):
            server.dispatch("studio/diff/revert_file", {"path": "notes.txt", "confirm": True,
                                                         "revision": change["revision"]})
        self.assertEqual(path.read_text(encoding="utf-8"), "subsequent user change\n")

    def test_draft_privacy_and_conflict_detection(self):
        server = StudioServer(cwd=self.case.project, client_factory=lambda _: MockClient())
        sid = server.engine.get_or_create_session()["id"]
        saved = server.dispatch("studio/session/draft", {
            "session_id": sid, "text": "Draft for tomorrow", "followups": ["Run a focused test"], "draft_revision": 0})
        self.assertEqual(saved["draft_revision"], 1)
        with self.assertRaisesRegex(WorkerError, "another IDE"):
            server.dispatch("studio/session/draft", {"session_id": sid, "text": "stale", "draft_revision": 0})
        with self.assertRaisesRegex(WorkerError, "protected"):
            server.dispatch("studio/session/draft", {"session_id": sid, "text": "api_key: fixture-secret-value"})
        reopened = server.engine.get_or_create_session(sid)
        self.assertEqual(reopened["draft"], "Draft for tomorrow")

    def test_session_revisions_and_archived_task_selection(self):
        engine, sid, _ = self.supervised()
        a = engine.sessions.get(engine.root, sid)
        b = engine.sessions.get(engine.root, sid)
        engine.sessions.save_session(engine.root, a)
        with self.assertRaisesRegex(WorkerError, "another view"):
            engine.sessions.save_session(engine.root, b)
        journal = TaskJournal(orch.directory_for(engine.root))
        journal.save({"id": "older", "studio_session_id": sid, "status": "paused", "task": "fixture task"})
        journal.save({"id": "newer", "studio_session_id": "other-session", "status": "paused", "task": "fixture task"})
        self.assertEqual(journal.get("older", sid)["id"], "older")
        self.assertIsNone(journal.get("older", "other-session"))

    def test_memory_and_learning_are_local_opt_in_and_resettable(self):
        engine, _, _ = self.supervised()
        directory = orch.directory_for(engine.root)
        memory = ProjectMemory(directory)
        memory.update("add", {"text": "Use SQLite for fixture storage", "persistent": True})
        self.assertEqual(memory.relevant("SQLite"), [])
        memory.update("enable", {"enabled": True})
        self.assertEqual(len(memory.relevant("SQLite")), 1)
        with self.assertRaises(WorkerError):
            memory.update("add", {"text": "api_key: this-is-not-an-actual-key"})
        self.assertEqual(ProjectMemory(directory / "isolated").relevant("SQLite"), [])
        stats = Performance(directory)
        stats.update(enabled=True)
        model = Model(*PIN.split(":"))
        for _ in range(5):
            stats.record(model, "Engineer", "read", "quota", 2)
        self.assertEqual(stats.hints([model])[PIN]["weighted_verified"], 0)
        self.assertEqual(stats.hints([model])[PIN]["weighted_failed_or_review"], 0)
        stats.update(reset=True)
        self.assertEqual(stats.hints([model]), {})

    def test_account_a_to_b_quota_snapshot_and_cooldown_isolation(self):
        class Adapter(Clients):
            def __init__(self, home):
                super().__init__({}, home)
                self.label = "a" * 32
                self.left = 5

            def discover_codex(self, usage):
                self.accounts["codex"] = {"fingerprint": self.label, "observation": self.label}
                return [Model(*PIN.split(":"))], {"codex": {"5h": {"remaining": self.left}}}

        adapter = Adapter(self.case.rza_home)
        a = orch.refresh_catalog(adapter, targets=("codex",))
        dirpath = orch.directory_for(self.case.project)
        old = orch.quota_cooldown_path(a, "codex", dirpath)
        adapter.label, adapter.left = "b" * 32, 75
        b = orch.refresh_catalog(adapter, a, targets=("codex",))
        self.assertEqual(b["quotas"]["codex"]["5h"]["remaining"], 75)
        self.assertNotEqual(old, orch.quota_cooldown_path(b, "codex", dirpath))
        state = {"exhausted": ["codex"], "exhausted_accounts": {"codex": "a" * 32}}
        orch.update_exhausted_groups(state, b, orch.settings())
        self.assertFalse(state["exhausted"])

    def test_release_backup_and_rollback_preserve_current_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            staged, home, backup = (base / name for name in ("staged", "home", "backup"))
            (home / "runtime" / "studio").mkdir(parents=True)
            for name in FILES:
                file = staged / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("release")
            (home / "orchestrator.py").write_text("legacy")
            session = home / "runtime" / "studio" / "session.json"
            session.write_text("legacy session")
            deploy(home, staged, backup)
            self.assertEqual((backup / "runtime" / "studio" / "session.json").read_text(), "legacy session")
            session.write_text("session changed since upgrade")
            restore_source(home, backup)
            self.assertEqual((home / "orchestrator.py").read_text(), "legacy")
            self.assertFalse((home / "supervisor.py").exists())
            self.assertEqual(session.read_text(), "session changed since upgrade")
