import argparse
from collections import deque
import contextlib
import io
import json
from pathlib import Path
import tempfile
import time
import unittest

from relay_ai_studio.live_workers import CodexTurn, LiveControl, agy_turn, approval_choices
from relay_ai_studio.orchestrator import failure, private, result_data, validated_task
from relay_ai_studio.processes import NO_LINE, WorkerError
from relay_ai_studio.providers import Model
from relay_ai_studio.terminal_ui import Terminal


RESULT = {"status": "completed", "summary": "Verified fixture", "steps": [],
          "files": ["output.txt"], "checks": ["Exact marker matched."]}


class FakeCodex:
    stderr = b""

    def __init__(self, honor_policy=True):
        self.lines = deque()
        self.sent = []
        self.honor_policy = honor_policy

    def emit(self, method, **params):
        self.lines.append({"method": method, "params": {"threadId": "th", **params}})

    def send(self, line):
        packet = json.loads(line)
        self.sent.append(packet)
        method = packet.get("method")
        rid = packet.get("id")
        if method == "initialize":
            self.lines.append({"id": rid, "result": {}})
        elif method == "thread/start":
            self.lines.append({"id": rid, "result": {"thread": {"id": "th"}, "model": "gpt-6-luna",
                "activePermissionProfile": {"id": "relay-orchestrator"}, "approvalsReviewer": "user",
                "approvalPolicy": packet["params"].get("approvalPolicy", "on-request") if self.honor_policy else "on-request",
                "sandbox": {"type": "workspaceWrite", "networkAccess": False}}})
        elif method == "turn/start":
            self.lines.append({"id": rid, "result": {"turn": {"id": "t"}}})
            self.emit("turn/started", turn={"id": "t"})
            self.emit("item/agentMessage/delta", itemId="intro", delta="Checking the fixture.\n")
            self.emit("item/reasoning/textDelta", itemId="reasoning", delta="private mock reasoning")
            self.emit("item/started", item={"id": "cmd", "type": "commandExecution",
                                          "command": "Get-Content output.txt"})
            self.lines.append({"id": "req", "method": "item/commandExecution/requestApproval",
                               "params": {"threadId": "th", "turnId": "t", "itemId": "cmd",
                                          "command": "Get-Content output.txt",
                                          "availableDecisions": ["accept", "acceptForSession", "decline", "cancel"]}})
        elif method == "turn/steer":
            self.lines.append({"id": rid, "result": {"turnId": "t"}})
        elif method == "turn/interrupt":
            self.emit("turn/completed", turn={"id": "t", "status": "interrupted"})
        elif rid == "req":
            decision = packet["result"]["decision"]
            self.emit("item/completed", item={"id": "cmd", "type": "commandExecution",
                                              "status": "declined" if decision == "decline" else "completed",
                                              "exitCode": 0 if decision != "decline" else None})
            self.emit("item/completed", item={"id": "f", "type": "fileChange", "status": "completed",
                                              "changes": [{"kind": {"type": "add"}, "path": "output.txt"}]})
            self.emit("item/completed", item={"id": "a", "type": "agentMessage", "text": json.dumps(RESULT)})
            self.emit("turn/completed", turn={"id": "t", "status": "completed"})

    def poll_line(self, seconds):
        return json.dumps(self.lines.popleft()) if self.lines else NO_LINE


class FakeAgy:
    def __init__(self, events, error=b""):
        self.stderr = error
        self.lines = deque([json.dumps(item) for item in events] + [None])
        self.process = self
        self.stdin = self
        self.inputs = []

    def close(self):
        pass

    def send(self, line):
        self.inputs.append(line)

    def poll(self):
        return 0

    def poll_line(self, seconds):
        return self.lines.popleft()


class DummyInput:
    def clear(self):
        pass


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="relay-live-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.model = Model("codex", "gpt-6-luna", "low")

    def test_native_approval_responses_and_live_events(self):
        for ui_name, wire_decision in (("once", "accept"), ("session", "acceptForSession"), ("deny", "decline")):
            with self.subTest(ui_name=ui_name):
                provider = FakeCodex()
                events = []

                def emit(kind, text, fields):
                    events.append((kind, text, fields))
                    if kind == "approval":
                        self.assertFalse(any(m.get("id") == "req" for m in provider.sent))
                        control.send("approval", (fields["approval_id"], ui_name))

                control = LiveControl(emit)
                turn = CodexTurn(provider, control, lambda: False, self.root, False, {}, failure)
                self.assertEqual(turn.run(self.model, self.root, "Mark fixture", 3, result_data), RESULT)
                request = next(packet for packet in provider.sent if packet.get("method") == "turn/start")
                self.assertEqual(request["params"]["effort"], self.model.effort)
                response = next(packet for packet in provider.sent if packet.get("id") == "req")
                self.assertEqual(response["result"]["decision"], wire_decision)
                self.assertEqual(provider.sent[-1]["method"], "thread/unsubscribe")
                kinds = [kind for kind, _, _ in events]
                self.assertTrue(any(kind == "worker" and text == "Checking the fixture." for kind, text, _ in events))
                self.assertFalse(any("private mock reasoning" in text for _, text, _ in events))
                self.assertLess(kinds.index("shell"), kinds.index("approval"))
                self.assertLess(kinds.index("approval-resolved"), kinds.index("file"))
                started = next(packet for packet in provider.sent if packet.get("method") == "thread/start")
                self.assertEqual(started["params"]["approvalsReviewer"], "user")
                self.assertEqual(started["params"]["permissions"], "relay-orchestrator")

    def test_full_access_denies_unexpected_escalation_and_refuses_policy_mismatch(self):
        for honor_policy in (True, False):
            provider = FakeCodex(honor_policy=honor_policy)
            events = []
            turn = CodexTurn(provider, LiveControl(lambda *event: events.append(event)),
                             lambda: False, self.root, False, {}, failure, deny_escalation=True)
            error = "escalation outside" if honor_policy else "did not permit Full Access"
            with self.assertRaisesRegex(WorkerError, error):
                turn.run(self.model, self.root, "Run local tests", 3, result_data)
            thread = next(packet for packet in provider.sent if packet.get("method") == "thread/start")
            self.assertEqual(thread["params"]["approvalPolicy"], "never")
            self.assertEqual(thread["params"]["permissions"], "relay-orchestrator")
            self.assertFalse(any(kind == "approval" for kind, *_ in events))
            if honor_policy:
                response = next(packet for packet in provider.sent if packet.get("id") == "req")
                self.assertEqual(response["result"]["decision"], "decline")
            else:
                self.assertFalse(any(packet.get("method") == "turn/start" for packet in provider.sent))

    def test_steer_into_active_turn(self):
        provider = FakeCodex()

        def emit(kind, text, fields):
            if kind == "turn":
                control.send("steer", "Use the second marker.")
            if kind == "approval":
                control.send("approval", (fields["approval_id"], "deny"))

        control = LiveControl(emit)
        turn = CodexTurn(provider, control, lambda: False, self.root, False, {}, failure)
        self.assertEqual(turn.run(self.model, self.root, "Mark fixture", 3, result_data), RESULT)
        request = next(packet for packet in provider.sent if packet.get("method") == "turn/steer")
        self.assertEqual(request["params"]["expectedTurnId"], "t")
        self.assertEqual(control.notes, ["Use the second marker."])

    def test_worker_stop_interrupts_without_changing_stop_reason(self):
        provider = FakeCodex()

        def emit(kind, text, fields):
            if kind == "approval":
                control.halt("worker stopped")

        control = LiveControl(emit)
        turn = CodexTurn(provider, control, lambda: False, self.root, False, {}, failure)
        with self.assertRaisesRegex(WorkerError, "worker stopped"):
            turn.run(self.model, self.root, "Mark fixture", 3, result_data)
        self.assertTrue(any(x.get("method") == "turn/interrupt" for x in provider.sent))
        self.assertEqual(next(x for x in provider.sent if x.get("id") == "req")["result"]["decision"], "cancel")
        self.assertEqual(provider.sent[-1]["method"], "thread/unsubscribe")

    def test_approval_choices_never_offer_policy_amendments_or_remote_writes(self):
        method = "item/commandExecution/requestApproval"
        self.assertEqual(approval_choices(method, {"command": "git push"}, self.root, False), ["deny", "cancel"])
        supported = {"command": "git status", "availableDecisions": ["accept", {"policy": {}}]}
        self.assertEqual(approval_choices(method, supported, self.root, False), ["once", "deny", "cancel"])
        self.assertEqual(approval_choices(method, supported, self.root, True), ["deny", "cancel"])

    def test_antigravity_events_and_permission_handoff(self):
        events = [{"event": "init", "conversation_id": "conversation", "init": {"permission_mode": "request-review"}},
                  {"event": "step_update", "step_update": {"step_type": "read_file", "state": "DONE", "step_index": 1}},
                  {"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(RESULT)}}]
        logged = []
        control = LiveControl(lambda kind, text, data: logged.append((kind, text, data)))
        provider = FakeAgy(events)
        self.assertEqual(agy_turn(provider, control, lambda: False, "prompt", 2, result_data, self.root, failure), RESULT)
        self.assertEqual(provider.inputs, ["prompt"])
        self.assertEqual([k for k, _, _ in logged], ["provider", "permission", "tool"])
        self.assertEqual(logged[1][2]["permission"]["provider"], "agy")
        provider = FakeAgy(events, b"permission denied: test fixture")
        with self.assertRaisesRegex(WorkerError, "approval blocked"):
            agy_turn(provider, control, lambda: False, "prompt", 2, result_data, self.root, failure)
        self.assertEqual(logged[-1][0], "handoff")

    def test_terminal_followup_retains_compact_checkpoint_id(self):
        calls = []

        def run(args, control, continuity):
            calls.append((args.words, continuity))
            control.emit("result", "Done", {"checkpoint": str(len(calls))})
            return 0

        terminal = Terminal(argparse.Namespace(), run, lambda *x: [], private, validated_task, DummyInput())
        with contextlib.redirect_stdout(io.StringIO()):
            for text in ("Create marker.", "Change the marker."):
                terminal.command(text)
                deadline = time.monotonic() + 2
                while terminal.active and time.monotonic() < deadline:
                    terminal.drain()
                    time.sleep(0.01)
        self.assertEqual(calls, [(["Create marker."], None), (["Change the marker."], "1")])
        self.assertEqual(list(terminal.history)[-1], ("assistant", "Done"))


if __name__ == "__main__":
    unittest.main()
