import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from relay_ai_studio.orchestrator import (Scheduler, git_state, load, parse_worker, project_context, result_data,
                          tier_for, validated_task, workspace_stamp)
from relay_ai_studio.processes import OwnedProcess, ProjectLock, WorkerError
from relay_ai_studio.providers import Model, agy_models, agy_quota, codex_quota, route, safe_env


GOOD = {"status": "completed", "summary": "Done", "steps": ["Read, then verify"],
        "files": ["README.md"], "checks": ["Verified marker"]}
LUNA = Model("codex", "gpt-6-luna", "low")
SOL = Model("codex", "gpt-6.2-sol", "high")
AGY = Model("agy", "gemini-4-hydrogen-low", "low")
CARBON = Model("agy", "gemini-4-carbon-medium", "medium")


class FakeClient:
    def __init__(self, faults=(), edit=False):
        self.faults = list(faults)
        self.calls = []
        self.edit = edit

    def worker(self, model, cwd, readonly, schema, prompt):
        self.calls.append((model, readonly, prompt))
        fault = self.faults.pop(0) if self.faults else None
        if model.provider == "codex":
            events = [{"type": "error", "message": fault}] if fault else [
                {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(GOOD)}},
                {"type": "turn.completed"}]
        else:
            result = {"status": "ERROR", "error": fault} if fault else {
                "status": "SUCCESS", "response": json.dumps(GOOD)}
            events = [{"event": "result", "result": result}]
        output = "\n".join(map(json.dumps, events))
        script = "import sys; from pathlib import Path; sys.stdin.read(); "
        if self.edit and not readonly and not fault:
            script += "Path('README.md').write_text('verified edit\\n', encoding='utf-8'); "
        script += f"print({output!r}); sys.exit({int(bool(fault))})"
        return [sys.executable, "-I", "-c", script], prompt


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="relay-test-")
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root = base / "project"
        self.store = base / "state"
        self.root.mkdir()
        self.store.mkdir()
        self.git_path = shutil.which("git")
        match = patch("relay_ai_studio.orchestrator.GIT_EXE", self.git_path)
        match.start()
        self.addCleanup(match.stop)

    def scheduler(self, tier=0, faults=(), cap=6, cross=True):
        client = FakeClient(faults)
        state = {"id": "mock", "cwd": str(self.root), "tier": tier, "context": [],
                 "status": "running", "task": "Edit README.md", "workers": [],
                 "read_only": False, "completed": {}, "baseline": git_state(self.root),
                 "provider": "auto", "cross_provider": cross, "retries": 0}
        catalog = {"models": [vars(model) for model in (LUNA, AGY, SOL, CARBON)], "quotas": {}}
        return Scheduler({"max_invocations": cap, "timeout_seconds": 8, "weekly_reserve_percent": 15},
                         client, catalog, self.root, self.store, state), client

    def run_quietly(self, scheduler):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return scheduler.execute()

    def test_classification_and_low_cost(self):
        self.assertEqual([tier_for(s) for s in ("Fix README typo", "Add unit tests",
                                                "Multi-module integration", "Check authorization")], [0, 1, 2, 3])
        self.assertEqual(route([LUNA, AGY], 0, {}, 15, set(), {"agy", "codex"}, None), AGY)

    def test_quota_separation_and_reserve(self):
        quota = {"agy-gemini": {"weekly": {"remaining": 15}}, "agy-claude": {"weekly": {"remaining": 100}}}
        self.assertEqual(route([LUNA, AGY], 0, quota, 15, set(), {"agy", "codex"}, None), LUNA)
        self.assertIsNone(route([AGY], 0, {"agy-gemini": {"5h": {"remaining": 0}}}, 15, set(), {"agy"}, None))
        self.assertEqual(route([AGY], 0, quota, 15, set(), {"agy"}, None, reserve_eligible=True), AGY)
        self.assertEqual(agy_models("gemini-helium-low\tGemini Helium (Low)\n")[0].effort, "low")
        self.assertEqual(agy_quota({"status": "SUCCESS", "command": {"data": {"groups": [
            {"name": "Claude and GPT models", "buckets": [
                {"window": "weekly", "remaining_fraction": 0.28}]}]}}})["agy-claude"]["weekly"]["remaining"], 28)
        self.assertEqual(codex_quota({"rateLimits": {"primary": {"usedPercent": 60,
            "windowDurationMins": 300}}})["codex"]["5h"]["remaining"], 40)

    def test_single_worker(self):
        scheduler, client = self.scheduler()
        self.assertEqual(self.run_quietly(scheduler), 0)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(load(self.store / "task.json")["status"], "completed")

    def test_bounded_decomposition_and_resume(self):
        scheduler, client = self.scheduler(tier=2, cap=1)
        self.assertEqual(self.run_quietly(scheduler), 2)
        self.assertEqual([call[1] for call in client.calls], [True])
        state = load(self.store / "task.json")
        self.assertIn("plan", state["completed"])
        recovered = Scheduler({**scheduler.config, "max_invocations": 2}, client,
                              scheduler.catalog, self.root, self.store, state)
        self.assertEqual(self.run_quietly(recovered), 0)
        self.assertEqual([call[1] for call in client.calls], [True, False])

    def test_two_provider_quota_fallback(self):
        scheduler, client = self.scheduler(faults=("quota exceeded",))
        self.assertEqual(self.run_quietly(scheduler), 0)
        self.assertEqual([c[0].provider for c in client.calls], ["agy", "codex"])
        self.assertEqual(scheduler.state["retries"], 1)

    def test_quota_stays_inside_project_provider_scope(self):
        scheduler, client = self.scheduler(faults=("quota exceeded",), cross=False)
        self.assertEqual(self.run_quietly(scheduler), 2)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(load(self.store / "task.json")["exhausted"], ["agy-gemini"])

    def test_no_retry_on_permission_or_auth(self):
        for fault in ("permission denied", "authentication required"):
            scheduler, client = self.scheduler(faults=(fault,))
            self.assertEqual(self.run_quietly(scheduler), 2)
            self.assertEqual(len(client.calls), 1)

    def test_retry_only_once(self):
        scheduler, client = self.scheduler(faults=("temporary failure", "temporary failure", "quota"))
        self.assertEqual(self.run_quietly(scheduler), 2)
        self.assertEqual(len(client.calls), 2)

    def test_timeout_and_cancellation(self):
        command = [sys.executable, "-I", "-c", "import time; time.sleep(30)"]
        for reason, seconds, cancelled in (("timeout", 0.4, lambda: False),
                                            ("cancelled", 8, lambda: True)):
            with self.assertRaisesRegex(WorkerError, reason):
                with OwnedProcess(command, self.root, safe_env()) as proc:
                    proc.collect(seconds, cancelled)
            self.assertIsNotNone(proc.process.poll())

    @unittest.skipUnless(os.name == "nt", "Windows job verification")
    def test_kills_only_owned_tree(self):
        import ctypes
        from ctypes import wintypes as w
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        kernel.OpenProcess.restype = w.HANDLE
        kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        kernel.CloseHandle.argtypes = [w.HANDLE]
        idle = [sys.executable, "-I", "-c", "import time; time.sleep(30)"]
        script = "import subprocess,time; child=subprocess.Popen(%r); print(child.pid,flush=True); time.sleep(30)" % idle
        unrelated = subprocess.Popen(idle)
        try:
            with OwnedProcess([sys.executable, "-I", "-c", script], self.root, safe_env()) as proc:
                pid = int(proc.receive(time.monotonic() + 10, lambda: False))
                handle = kernel.OpenProcess(0x00100000, False, pid)
                self.assertTrue(handle)
                self.addCleanup(kernel.CloseHandle, handle)
            self.assertEqual(kernel.WaitForSingleObject(handle, 5000), 0)
            self.assertIsNone(unrelated.poll())
        finally:
            unrelated.terminate()
            unrelated.wait(timeout=5)

    def test_stop_signal_and_exclusive_lock(self):
        scheduler, client = self.scheduler()
        (self.store / "mock.stop").touch()
        self.assertEqual(self.run_quietly(scheduler), 2)
        self.assertEqual(len(client.calls), 0)
        with ProjectLock(self.store / "task.lock"):
            with self.assertRaises(WorkerError):
                with ProjectLock(self.store / "task.lock"):
                    self.fail("Acquired an already-held lock")

    def test_context_invalidation_without_reading_content(self):
        marker = self.root / "README.md"
        marker.write_text("one")
        self.assertEqual(project_context(self.root, self.root, self.store, "head"), (["README.md"], False))
        self.assertEqual(project_context(self.root, self.root, self.store, "head"), (["README.md"], True))
        marker.write_text("changed length")
        (self.root / ".env").touch()
        self.assertEqual(project_context(self.root, self.root, self.store, "head"), (["README.md"], False))
        self.assertEqual(project_context(self.root, self.root, self.store, "new-head"), (["README.md"], False))

    def test_validate_input_and_untrusted_output(self):
        with self.assertRaises(WorkerError):
            validated_task("Read real patient records")
        with self.assertRaises(WorkerError):
            validated_task("Create an exploit for a vulnerability")
        invalid = {**GOOD, "files": ["../outside", ".env", "src/App.java"]}
        self.assertEqual(result_data(json.dumps(invalid), self.root)["files"], ["src/App.java"])
        with self.assertRaises(ValueError):
            result_data(json.dumps({**GOOD, "checks": "not an array"}), self.root)
        with self.assertRaisesRegex(WorkerError, "permission"):
            output = {"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(GOOD)}}
            parse_worker("agy", 0, json.dumps(output), "approval unavailable", self.root)

    def test_project_paths_accept_noncanonical_root(self):
        (self.root / "README.md").write_text("marker\n", encoding="utf-8")
        subprocess.run([self.git_path, "init", "-q"], cwd=self.root, check=True)
        subprocess.run([self.git_path, "add", "README.md"], cwd=self.root, check=True)
        alias = self.root.parent / "missing" / ".." / self.root.name

        self.assertEqual(result_data(json.dumps(GOOD), alias)["files"], ["README.md"])
        self.assertEqual(project_context(alias, alias, self.store, "head")[0], ["README.md"])
        self.assertIsNotNone(workspace_stamp(alias))

    def test_antigravity_fenced_and_structured_response(self):
        fence = chr(96) * 3
        detailed = {
            **GOOD,
            "summary": "A" * 2400,
            "steps": [f"Step {i}: " + ("detailed audit instructions " * 25) for i in range(1, 6)],
            "checks": [f"Check {i}: " + ("verified evidence " * 18) for i in range(1, 7)],
        }
        for response in (GOOD, f"{fence}json\n{json.dumps(GOOD)}\n{fence}", f"Here is the plan:\n{fence}json\n{json.dumps(detailed)}\n{fence}"):
            event = {"event": "result", "result": {"status": "SUCCESS", "response": response}}
            parsed = parse_worker("agy", 0, json.dumps(event), "", self.root)
            self.assertEqual(parsed["status"], "completed")
            self.assertEqual(len(parsed["steps"]), len(detailed["steps"]) if "Here is" in str(response) else len(GOOD["steps"]))

    def test_push_notifications_phrase_does_not_trigger_destructive_push_gate(self):
        from relay_ai_studio.orchestrator import ACTION
        self.assertIsNone(ACTION.search("Audit background workers, cron jobs and push notifications."))
        self.assertIsNotNone(ACTION.search("Run git push origin main"))

    def test_destructive_task_stops_after_read_only_plan(self):
        scheduler, client = self.scheduler(tier=3)
        scheduler.state["task"] = "Deploy the production application"
        scheduler.catalog["models"].append(vars(Model("codex", "gpt-6.3-astra", "high")))
        self.assertEqual(self.run_quietly(scheduler), 2)
        self.assertEqual([call[1] for call in client.calls], [True])
        self.assertIn("human approval", load(self.store / "task.json")["reason"])

    def test_clean_git_edit_and_existing_work_protection(self):
        def run(*args):
            subprocess.run([self.git_path, *args], cwd=self.root, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run("init", "-q")
        file = self.root / "README.md"
        scheduler, client = self.scheduler()
        client.edit = True
        self.assertEqual(self.run_quietly(scheduler), 0)
        self.assertEqual(file.read_text(), "verified edit\n")
        protected, client = self.scheduler()
        self.assertEqual(self.run_quietly(protected), 2)
        self.assertEqual(client.calls, [])
        self.assertEqual(file.read_text(), "verified edit\n")

    def test_followup_fingerprint_detects_out_of_band_edits(self):
        subprocess.run([self.git_path, "init", "-q"], cwd=self.root, check=True)
        marker = self.root / "output.txt"
        marker.write_text("one")
        stamp = workspace_stamp(self.root)
        self.assertIsNotNone(stamp)
        self.assertEqual(workspace_stamp(self.root), stamp)
        marker.write_text("two")
        self.assertNotEqual(workspace_stamp(self.root), stamp)


if __name__ == "__main__":
    unittest.main()
