"""Line-oriented Windows terminal client for the local scheduler."""
from collections import deque
from copy import copy
import os
import queue
import re
import shutil
import sys
import threading
import time
import unicodedata

from relay_ai_studio.live_workers import LiveControl
from relay_ai_studio.processes import WorkerError


HELP = [
    "/help                 Show commands",
    "/status  /agents      Quota, elapsed time and worker status",
    "/models [codex|agy]    Show the cached model catalog",
    "/model ID|auto        Set provider:model:effort for the next task or resume",
    "/provider NAME        Set auto, codex or agy for the next task or resume",
    "/diff  /plan TASK     Local Git summary or routing preview",
    "/history              Show this terminal session's conversation",
    "/steer TEXT           Send a correction to an active Codex turn",
    "/approve once|session|deny|cancel [ID]  Answer a displayed approval",
    "/pause  /resume       Checkpoint the task or continue it",
    "/stop-worker          Interrupt this worker and wait for a resume",
    "/cancel  /exit        Cancel the task or close the terminal",
    "/handoff              Show the protected Antigravity launch command",
    "Enter a task or follow-up at the prompt.",
]


class Input:
    """Read keystrokes in a Windows console and lines in redirected sessions."""
    def __init__(self):
        self.console = os.name == "nt" and sys.stdin.isatty() and sys.stdout.isatty()
        self.buffer = ""
        self.drawn = 0
        self.drawn_text = None
        self.lines = queue.Queue(maxsize=32)
        self.keys = None
        if self.console:
            import msvcrt
            self.keys = msvcrt
        else:
            threading.Thread(target=self.read_lines, daemon=True).start()

    def read_lines(self):
        for line in sys.stdin:
            self.lines.put(line.rstrip("\r\n"))
        self.lines.put(None)

    def poll(self):
        if not self.console:
            try:
                value = self.lines.get_nowait()
            except queue.Empty:
                return False, None
            return True, value
        while self.keys.kbhit():
            key = self.keys.getwch()
            if key in ("\x00", "\xe0"):
                self.keys.getwch()
            elif key in ("\r", "\n"):
                line, self.buffer = self.buffer, ""
                self.clear()
                return True, line
            elif key == "\b":
                self.buffer = self.buffer[:-1]
            elif key == "\x1a" and not self.buffer:
                return True, None
            elif key >= " " and len(self.buffer) < 12000:
                self.buffer += key
        return False, None

    def clear(self):
        if self.console and self.drawn:
            print("\r" + " " * self.drawn + "\r", end="", flush=True)
        self.drawn = 0
        self.drawn_text = None

    def prompt(self, label):
        if self.console:
            width = max(10, min(120, shutil.get_terminal_size((80, 24)).columns - 2))
            # Cap by UTF-16 length and leave room for East Asian wide characters.
            short = visible_width_tail(self.buffer, max(1, width - len(label)))
            line = label + short
            displayed = sum(char_width(char) for char in line)
            if line != self.drawn_text:
                print("\r" + line + " " * max(0, self.drawn - displayed) + "\r" + line, end="", flush=True)
                self.drawn = displayed
                self.drawn_text = line


def char_width(char):
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def visible_width_tail(text, width):
    count = 0
    for i in range(len(text) - 1, -1, -1):
        count += char_width(text[i])
        if count > width:
            return text[i + 1:]
    return text


def powershell_command(argv):
    return "& " + " ".join("'" + str(arg).replace("'", "''") + "'" for arg in argv)


class Terminal:
    def __init__(self, args, run_task, info, contains_private, validate, input_source=None):
        self.args = args
        self.run_task, self.info = run_task, info
        self.contains_private, self.validate = contains_private, validate
        self.input = input_source or Input()
        self.messages = queue.Queue(maxsize=256)
        self.history = deque(maxlen=40)
        self.followups = deque(maxlen=4)
        self.approvals = {}
        self.quota = {}
        self.workers = {}
        self.thread = self.control = None
        self.started = None
        self.followup_id = None
        self.handoff = None
        self.handoff_conversation = None
        self.exiting = False
        self.exit_code = 0
        self.task_text = None
        self.tier = None

    @property
    def active(self):
        return self.thread is not None

    def output(self, kind, text):
        if not text:
            return
        self.input.clear()
        text = str(text)
        elapsed = f"{time.monotonic() - self.started:6.1f}s " if self.started is not None else ""
        for line in text.splitlines()[:18]:
            if self.contains_private(line):
                line = "[sensitive text omitted]"
            visible = "".join(c for c in line if c == "\t" or unicodedata.category(c)[0] != "C")
            print(f"{elapsed}{kind:>10} │ {visible[:1100]}", flush=True)

    def emit(self, kind, text, fields):
        self.messages.put((kind, text, fields))

    def quotas(self):
        labels = {"codex": "Codex", "agy-gemini": "Gemini", "agy-claude": "Claude"}
        parts = []
        for key, label in labels.items():
            windows = self.quota.get(key, {})
            values = []
            for name in ("5h", "weekly"):
                bucket = windows.get(name, {})
                left = bucket.get("remaining")
                label = bucket.get("status", "UNAVAILABLE")
                values.append(f"{left:g}%" if label == "CURRENT" and isinstance(left, (int, float)) else label)
            parts.append(f'{label} {"/".join(values)}')
        return " · ".join(parts) + " (5h/weekly)"

    def start(self, text=None, resume=False):
        options = copy(self.args)
        options.words = ["resume"] if resume else [self.validate(text)]
        self.task_text = text or self.task_text
        self.control = LiveControl(self.emit)
        self.started = time.monotonic()
        self.approvals.clear()
        self.workers.clear()
        self.handoff = None
        self.handoff_conversation = None
        if text:
            self.history.append(("you", text))
            self.output("you", text)
        continuity = self.followup_id if not resume else None

        def task():
            code = 2
            try:
                code = self.run_task(options, self.control, continuity)
            except (WorkerError, OSError, ValueError) as exc:
                self.emit("checkpoint", str(exc), {})
            finally:
                self.emit("task-end", "", {"code": code})

        self.thread = threading.Thread(target=task, name="relay-task")
        self.thread.start()

    def render_event(self, kind, text, fields):
        if kind == "routing":
            self.tier = fields.get("tier")
        if kind in {"worker-start", "worker-state", "worker-end"}:
            worker = fields["worker"]
            self.workers[worker["id"]] = worker
            if kind == "worker-state":
                return
        elif kind == "approval":
            request_id = fields["approval_id"]
            self.approvals[request_id] = fields["choices"]
            self.output("approval", text)
            self.output("approval", f'{request_id} · /approve {"|".join(fields["choices"])} {request_id}')
            return
        elif kind == "approval-resolved":
            self.approvals.pop(fields["approval_id"], None)
        elif kind == "quota":
            before = self.quotas()
            quotas = fields.get("quotas") if "quotas" in fields else self.info("live_quota", fields.get("limits", {}))
            self.quota.update({group: data for group, data in quotas.items() if data})
            if self.quotas() != before:
                self.output("quota", self.quotas())
            return
        elif kind == "result":
            self.followup_id = fields.get("checkpoint")
            self.history.append(("assistant", text))
        elif kind == "handoff":
            candidate = fields.get("conversation")
            self.handoff_conversation = candidate if isinstance(candidate, str) and re.fullmatch(
                r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", candidate) else None
        elif kind == "handoff-command":
            self.handoff = fields
        elif kind == "control" and fields.get("unsent"):
            self.queue_followup(fields["unsent"])
        elif kind == "task-end":
            self.exit_code = fields["code"]
            self.output("task", "Completed." if self.exit_code == 0 else "Stopped. Use /resume if a checkpoint is available.")
            self.thread.join()
            self.thread = self.control = None
            self.started = None
            self.approvals.clear()
            if self.exit_code == 0:
                for line in self.info("diff"):
                    self.output("git", line)
            return
        self.output(kind.replace("worker-start", "worker").replace("worker-end", "worker"), text)

    def drain(self):
        for _ in range(64):
            try:
                self.render_event(*self.messages.get_nowait())
            except queue.Empty:
                break

    def queue_followup(self, text):
        if len(self.followups) < self.followups.maxlen:
            self.followups.append(text)
            self.output("input", "Saved as a local follow-up. Use /send after the task stops.")
        else:
            self.output("input", "Follow-up queue is full.")

    def steer(self, text):
        if not self.active:
            raise WorkerError("No active worker to steer.")
        text = self.validate(text)
        worker = next(reversed(self.workers.values()), {}) if self.workers else {}
        if worker.get("provider") != "codex" or self.approvals:
            self.queue_followup(text)
        elif self.control.send("steer", text):
            self.history.append(("correction", text))
        else:
            self.queue_followup(text)

    def approve(self, text):
        words = text.split()
        if not words or len(words) > 2 or not self.approvals or self.control is None:
            raise WorkerError("Choose once, session, deny, or cancel for a pending approval.")
        if len(words) == 1 and len(self.approvals) != 1:
            raise WorkerError("Include the displayed approval ID.")
        wanted = words[1] if len(words) == 2 else str(next(iter(self.approvals)))
        request_id = next((key for key in self.approvals if str(key) == wanted), None)
        if request_id is None or words[0] not in self.approvals[request_id]:
            raise WorkerError("This approval decision is unavailable.")
        if not self.control.send("approval", (request_id, words[0])):
            raise WorkerError("The worker input queue is full.")

    def halt(self, command):
        if self.control:
            labels = {"/pause": "task paused", "/stop-worker": "worker stopped", "/cancel": "task cancelled"}
            self.control.halt(labels[command])
            if command == "/cancel":
                self.followups.clear()
            self.output("control", f"{labels[command]} requested.")
        else:
            self.output("control", "No active Relay AI Studio worker.")

    def command(self, line):
        line = line.strip()
        if not line:
            return
        if not line.startswith("/"):
            if self.active:
                self.steer(line)
            else:
                self.start(line)
            return
        cmd, _, text = line.partition(" ")
        text = text.strip()
        if cmd == "/help":
            for item in HELP:
                self.output("help", item)
            self.output("help", "/send                 Submit the oldest saved follow-up")
        elif cmd == "/status":
            self.output("status", self.quotas())
            if self.active:
                self.output("status", f"Tier {self.tier if self.tier is not None else '?'} · "
                            f'{len(self.approvals)} approval(s) · {len(self.followups)} saved follow-up(s)')
            else:
                self.output("status", "Idle. No model activity.")
        elif cmd == "/agents":
            for worker in self.workers.values():
                self.output("agents", f'{worker["id"][:8]} · {worker["role"]} · {worker["provider"]} '
                            f'{worker["slug"]}/{worker["effort"]} · {worker["status"]}')
            if not self.workers:
                self.output("agents", "No worker in this terminal task.")
        elif cmd in ("/models", "/diff", "/plan"):
            items = self.info(cmd[1:], text, self.args)
            for item in items or ["No cached model data. Run ai-work status to update it."]:
                self.output(cmd[1:], item)
        elif cmd == "/model":
            self.args.model = None if text == "auto" else self.info("model", text)
            self.output("routing", f'Next selection · {self.args.model or "automatic"}')
        elif cmd == "/provider" and text in {"auto", "codex", "agy"}:
            self.args.provider = text
            self.output("routing", f"Next provider · {text}")
        elif cmd == "/history":
            for role, message in self.history:
                self.output(role, message)
        elif cmd == "/steer":
            self.steer(text)
        elif cmd == "/approve":
            self.approve(text)
        elif cmd in ("/pause", "/cancel", "/stop-worker"):
            self.halt(cmd)
        elif cmd in ("/resume", "/send"):
            if self.active:
                raise WorkerError("Wait for the current worker to stop.")
            if cmd == "/resume":
                self.start(resume=True)
            elif self.followups:
                self.start(self.followups.popleft())
            else:
                self.output("input", "No saved follow-up.")
        elif cmd == "/handoff":
            if self.handoff and not self.active:
                self.output("handoff", 'Set-Location -LiteralPath ' + powershell_command([self.handoff["cwd"]])[2:])
                argv = self.handoff["argv"][:]
                if self.handoff_conversation:
                    argv.extend(["--conversation", self.handoff_conversation])
                # Keep the command on one copyable line even with a long permission settings object.
                command = powershell_command(argv)
                if not self.contains_private(command) and not any(ord(c) < 32 for c in command):
                    self.input.clear()
                    print(command, flush=True)
                self.output("handoff", "Review the native request in Antigravity. Resume Relay AI Studio after closing it.")
            else:
                self.output("handoff", "No stopped Antigravity approval handoff in this terminal.")
        elif cmd == "/exit":
            self.exiting = True
            if self.active:
                self.halt("/pause")
        else:
            self.output("input", "Unknown or incomplete command. Use /help.")

    def run(self, initial=None):
        self.quota = self.info("quota")
        self.output("Relay AI", f"{os.getcwd()}\n/help for commands · /exit to close")
        self.output("quota", self.quotas())
        if initial:
            self.start(initial)
        while not self.exiting or self.active:
            try:
                self.drain()
                label = (f"approval {next(iter(self.approvals))}> " if self.approvals
                         else "relay [working]> " if self.active else "relay> ")
                if not self.exiting:
                    self.input.prompt(label)
                    available, line = self.input.poll()
                    if available and line is None:
                        self.exiting = True
                        if self.active and self.input.console:
                            self.halt("/pause")
                    elif available:
                        self.command(line)
                time.sleep(0.04)
            except KeyboardInterrupt:
                if self.active:
                    self.halt("/cancel")
                else:
                    self.exiting = True
            except (OSError, WorkerError, ValueError) as exc:
                self.output("input", str(exc))
        self.input.clear()
        return self.exit_code
