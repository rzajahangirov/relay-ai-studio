"""Local provider streams, turn control, and approval transport."""
from collections import deque
import json
from pathlib import Path
import queue
import re
import threading
import time

from relay_ai_studio.processes import NO_LINE, WorkerError


POLL = 0.12
APPROVALS = {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}
DECISIONS = {"once": "accept", "session": "acceptForSession", "deny": "decline"}
UNSAFE = re.compile(
    r"\b(?:git\s+(?:push|commit|reset|clean)|remove-item|rm\s+-|del\s+|rmdir|"
    r"deploy|publish|format-volume|drop\s+(?:table|database)|truncate\s+table)\b", re.I)
AGY_PERMISSION = re.compile(
    r"(?:soft[- ]denied|permission (?:denied|required)|approval (?:unavailable|required)|"
    r"requires (?:your |user )?(?:approval|permission)|not approved|denied by (?:a |the )?permission)", re.I)


class LiveControl:
    def __init__(self, emit):
        self.emit = emit
        self.actions = queue.Queue(maxsize=24)
        self.stop = threading.Event()
        self.stop_reason = "task cancelled"
        self.notes = []

    def send(self, action, value):
        try:
            self.actions.put_nowait((action, value))
            return True
        except queue.Full:
            return False

    def halt(self, reason):
        self.stop_reason = reason
        self.stop.set()


def message_input(text, images=None):
    items = [{"type": "text", "text": text, "text_elements": []}]
    for img in (images or ()):
        if isinstance(img, str) and img:
            items.append({"type": "localImage", "path": img})
    return items


def path_allowed(value, root):
    if not value:
        return True
    try:
        path = Path(value)
        return path.is_absolute() and path.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def approval_choices(method, params, root, readonly):
    choices = ["deny", "cancel"]
    if method not in APPROVALS:
        return choices
    if method == "item/fileChange/requestApproval":
        allowed = not readonly and path_allowed(params.get("grantRoot"), root)
    else:
        command = params.get("command")
        actions = params.get("commandActions") or []
        read_actions = bool(actions) and all(isinstance(action, dict) and
            action.get("type") in {"read", "listFiles", "search"} and path_allowed(action.get("path"), root)
            for action in actions)
        allowed = ((not readonly or read_actions) and isinstance(command, str) and bool(command.strip())
                   and not UNSAFE.search(command) and path_allowed(params.get("cwd"), root)
                   and not params.get("networkApprovalContext") and not params.get("additionalPermissions"))
    if allowed:
        supported = params.get("availableDecisions")
        supported = supported if isinstance(supported, list) else ["accept", "acceptForSession", "decline", "cancel"]
        choices[:0] = [name for name in ("once", "session") if DECISIONS[name] in supported]
    return choices


class CodexTurn:
    def __init__(self, process, control, external_stop, root, readonly, schema, classify, *,
                 deny_escalation=False, expected_account=None, account_home=None, isolated=False):
        self.process, self.control, self.external_stop = process, control, external_stop
        self.root, self.readonly, self.schema, self.classify = root, readonly, schema, classify
        self.deny_escalation = deny_escalation or isolated
        self.isolated = isolated
        self.expected_account = expected_account
        self.account_home = account_home
        self.account_changed = False
        self.counter = 0
        self.thread = self.turn = None
        self.final = None
        self.errors = deque(maxlen=6)
        self.approvals = {}
        self.steers = {}
        self.completion = None
        self.stop_deadline = None
        self.streamed_chars = 0
        self.announced_items = set()
        self.file_items = {}
        self.message_lines = {}

    def emit(self, kind, text, **fields):
        self.control.emit(kind, text, fields)

    def send(self, payload):
        self.process.send(json.dumps(payload, ensure_ascii=True, separators=(",", ":")))

    def request(self, method, params):
        self.counter += 1
        self.send({"id": self.counter, "method": method, "params": params})
        return self.counter

    def response(self, request_id, result):
        self.send({"id": request_id, "result": result})

    def abort_reason(self):
        return self.control.stop_reason if self.control.stop.is_set() else "cancelled"

    def read(self, deadline):
        while time.monotonic() < deadline:
            if self.control.stop.is_set() or self.external_stop():
                if not self.turn:
                    raise WorkerError(self.abort_reason())
                if self.stop_deadline is None:
                    for approval in list(self.approvals):
                        self.resolve_approval(approval, "cancel")
                    self.request("turn/interrupt", {"threadId": self.thread, "turnId": self.turn})
                    self.stop_deadline = time.monotonic() + 2.0
                if time.monotonic() >= self.stop_deadline:
                    raise WorkerError(self.abort_reason())
            self.apply_actions()
            line = self.process.poll_line(POLL)
            if line is NO_LINE:
                continue
            if line is None:
                raise WorkerError(self.abort_reason() if self.stop_deadline else self.classify(
                    " ".join(self.errors) + " " + bytes(self.process.stderr).decode("utf-8", "replace")))
            return json.loads(line)
        if self.stop_deadline:
            raise WorkerError(self.abort_reason())
        raise WorkerError("timeout")

    def call(self, method, params, deadline):
        request_id = self.request(method, params)
        while True:
            event = self.read(deadline)
            if event.get("id") == request_id and "method" not in event:
                if "error" in event:
                    message = str(event["error"].get("message", "")) if isinstance(event["error"], dict) else ""
                    if method == "thread/resume" and re.search(r"not found|no rollout|unknown thread|not persisted",
                                                              message, re.I):
                        raise WorkerError("native thread unavailable")
                    self.emit("provider", f"{method}: {message or 'request rejected'}")
                    raise WorkerError(self.classify(message))
                return event.get("result", {})
            self.event(event)

    def apply_actions(self):
        if self.stop_deadline:
            return
        while True:
            try:
                action, value = self.control.actions.get_nowait()
            except queue.Empty:
                return
            if action == "steer" and self.turn and not self.completion:
                request_id = self.request("turn/steer", {"threadId": self.thread, "expectedTurnId": self.turn,
                                                         "input": message_input(value)})
                self.steers[request_id] = value
            elif action == "approval":
                self.resolve_approval(*value)
            else:
                self.emit("control", "Worker turn is not ready for this request.", unsent=value if action == "steer" else None)

    def resolve_approval(self, request_id, choice):
        pending = self.approvals.get(request_id)
        if pending is None or choice not in pending:
            self.emit("control", "This approval decision is unavailable.")
            return
        self.approvals.pop(request_id)
        self.response(request_id, {"decision": DECISIONS.get(choice, "cancel")})
        self.emit("approval-resolved", f"{request_id} · {choice}", approval_id=request_id)
        if choice == "cancel" and not self.control.stop.is_set():
            self.control.halt("task cancelled")

    def server_request(self, request_id, method, params):
        if method in APPROVALS:
            if self.deny_escalation:
                supported = params.get("availableDecisions")
                decision = "cancel" if isinstance(supported, list) and "decline" not in supported else "decline"
                self.response(request_id, {"decision": decision})
                scope = "isolated worktree" if self.isolated else "Full Access"
                raise WorkerError(f"Codex requested escalation outside the {scope} sandbox. Access was denied.")
            choices = approval_choices(method, params, self.root, self.readonly)
            self.approvals[request_id] = choices
            files = self.file_items.get(params.get("itemId"), [])
            action = (params.get("command") or ", ".join(files) or params.get("grantRoot") or
                      f'item {params.get("itemId", "?")}')
            reason = params.get("reason") or ""
            self.emit("approval", f"{method.split('/')[1]} · {action}\n{reason}".rstrip(),
                      approval_id=request_id, choices=choices)
        elif method == "item/permissions/requestApproval":
            self.response(request_id, {"permissions": {}, "scope": "turn"})
            self.emit("control", "Additional sandbox permissions were declined.")
        elif method == "item/tool/requestUserInput":
            self.response(request_id, {"answers": {}})
            self.emit("control", "Provider form input is unavailable. Send a follow-up message to answer.")
        else:
            self.send({"id": request_id, "error": {"code": -32601, "message": "Unsupported client request"}})

    def event(self, event):
        method, params = event.get("method"), event.get("params") or {}
        if method == "account/updated" and self.expected_account:
            from relay_ai_studio.orchestrator import invalidate_account
            invalidate_account("codex")
            self.emit("account-change", "Codex account metadata must be rechecked.")
            self.account_changed = True
            if self.turn:
                raise WorkerError("Codex reported an account change during execution. Refresh Accounts before resuming.")
        request_id = event.get("id")
        if method and request_id is not None:
            self.server_request(request_id, method, params)
            return
        if not method and request_id in self.steers:
            text = self.steers.pop(request_id)
            if "error" in event:
                self.emit("control", "Codex did not accept the steering message.", unsent=text)
            else:
                if len(self.control.notes) < 12:
                    self.control.notes.append(text)
                self.emit("control", "Codex accepted the steering message.")
            return
        if params.get("threadId") not in (None, self.thread):
            return
        if method in {"turn/started", "turn/completed"}:
            turn = params.get("turn") or {}
            if method == "turn/started":
                self.turn = turn.get("id")
                self.emit("turn", "Codex turn started.")
            else:
                self.completion = turn
                for item in turn.get("items", []):
                    if item.get("type") == "agentMessage" and self.final is None:
                        self.final = item.get("text")
            return
        if method == "serverRequest/resolved":
            resolved = params.get("requestId")
            if self.approvals.pop(resolved, None) is not None:
                self.emit("approval-resolved", f"{resolved} · resolved by Codex", approval_id=resolved)
        elif method == "thread/tokenUsage/updated":
            if self.turn and params.get("turnId") == self.turn and params.get("threadId") == self.thread:
                last = (params.get("tokenUsage") or {}).get("last") or {}
                usable = {key: last[key] for key in ("inputTokens", "cachedInputTokens", "outputTokens")
                          if type(last.get(key)) is int and 0 <= last[key] <= 10_000_000}
                if usable:
                    self.emit("turn-usage", "", tokens=usable, measurement="codex-last-sample")
        elif method == "account/rateLimits/updated":
            self.emit("quota", "", limits=params)
        elif method == "error":
            error = params.get("error") or {}
            self.errors.append(str(error.get("message", "")) if isinstance(error, dict) else "")
        elif method in {"item/started", "item/completed"}:
            self.item(params.get("item") or {}, method.endswith("/completed"))
        elif method == "item/agentMessage/delta":
            iid = params.get("itemId")
            text = params.get("delta")
            if not isinstance(text, str) or self.message_lines.get(iid) is False:
                return
            pending, streamed = self.message_lines.get(iid, ("", False))
            pending += text
            if not streamed and pending.lstrip().startswith(("{", chr(96) * 3)):
                self.message_lines[iid] = False
                return
            if "\n" in pending or len(pending) >= 240:
                complete, separator, tail = pending.rpartition("\n")
                if not separator:
                    complete, tail = pending, ""
                self.emit("worker", complete[:1200])
                self.message_lines[iid] = (tail, True)
            else:
                self.message_lines[iid] = (pending, streamed)
        elif method == "item/commandExecution/outputDelta" and self.streamed_chars < 4800:
            text = str(params.get("delta") or "")[:1000]
            if text.strip():
                self.streamed_chars += len(text)
                self.emit("output", text.rstrip())

    def item(self, item, completed):
        kind = item.get("type")
        if kind == "commandExecution":
            if not completed or item.get("id") not in self.announced_items:
                self.emit("shell", str(item.get("command") or "Command execution"))
                self.announced_items.add(item.get("id"))
            if completed:
                code = item.get("exitCode")
                duration = item.get("durationMs")
                if type(code) is int and isinstance(item.get("command"), str):
                    self.emit("execution-evidence", "", command=item["command"], exit_code=code)
                self.emit("shell", f'{item.get("status", "completed")}'
                          + (f" · exit {code}" if code is not None else "")
                          + (f" · {duration / 1000:.1f}s" if isinstance(duration, int) else ""))
        elif kind == "fileChange":
            changes = item.get("changes", [])[:12]
            if not completed:
                self.file_items[item.get("id")] = [str(change.get("path", "")) for change in changes]
            else:
                self.file_items.pop(item.get("id"), None)
                for change in changes:
                    change_kind = change.get("kind", {})
                    self.emit("file", f'{item.get("status", "completed")} · '
                              f'{change_kind.get("type", "change")} {change.get("path", "")}')
        elif kind in {"mcpToolCall", "dynamicToolCall"}:
            self.emit("tool", f'{item.get("tool", kind)} · {item.get("status", "completed" if completed else "started")}')
        elif kind == "agentMessage" and completed:
            self.final = item.get("text") or self.final
            progress = self.message_lines.pop(item.get("id"), None)
            if progress and progress[1]:
                if progress[0].strip():
                    self.emit("worker", progress[0])
            elif self.final and not self.final.lstrip().startswith(("{", chr(96) * 3)):
                self.emit("worker", self.final)
        elif kind == "plan" and completed and item.get("text"):
            self.emit("plan", item["text"])

    def run(self, model, cwd, prompt, seconds, parse, images=None, *, persist_native=False, native_thread=None):
        deadline = time.monotonic() + seconds
        try:
            self.call("initialize", {"clientInfo": {"name": "relay-ai-studio", "version": "2.0"},
                                     "capabilities": {"experimentalApi": True}}, deadline)
            self.send({"method": "initialized", "params": {}})
            self.confirm_account(deadline)
            persist = bool(persist_native and self.expected_account and self.readonly and self.deny_escalation)
            params = {"cwd": str(cwd), "model": model.slug,
                "permissions": "relay-orchestrator", "ephemeral": not persist, "allowProviderModelFallback": False,
                "runtimeWorkspaceRoots": [str(self.root if self.isolated else cwd)],
                "serviceTier": "default", "approvalsReviewer": "user"}
            if self.deny_escalation:
                params["approvalPolicy"] = "never"
            replied_natively = False
            if persist and isinstance(native_thread, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", native_thread):
                resume = {key: value for key, value in params.items()
                          if key not in {"ephemeral", "allowProviderModelFallback"}}
                resume.update(threadId=native_thread, excludeTurns=True)
                try:
                    reply = self.call("thread/resume", resume, deadline)
                    replied_natively = True
                except WorkerError as exc:
                    if str(exc) != "native thread unavailable":
                        raise
                    self.emit("provider", "Native thread unavailable. Starting with Relay portable context.")
            if not replied_natively:
                reply = self.call("thread/start", params, deadline)
            self.thread = reply["thread"]["id"]
            profile = reply.get("activePermissionProfile") or {}
            if profile.get("id") != "relay-orchestrator" or reply.get("model") != model.slug:
                raise WorkerError("Codex did not confirm the requested model and permission profile.")
            if reply.get("approvalsReviewer") != "user":
                raise WorkerError("Codex did not confirm interactive human review.")
            sandbox = reply.get("sandbox") or {}
            if sandbox.get("type") not in {"readOnly", "workspaceWrite"} or sandbox.get("networkAccess") or (
                    self.readonly and sandbox.get("type") != "readOnly"):
                raise WorkerError("Codex did not confirm the requested sandbox restrictions.")
            if self.deny_escalation:
                if reply.get("approvalPolicy") != "never":
                    raise WorkerError(
                        "Codex did not confirm the requested no-escalation policy for isolated writes."
                        if self.isolated else "Codex did not permit Full Access."
                    )
                if not self.readonly and sandbox.get("type") != "workspaceWrite":
                    raise WorkerError("Codex policy limits this workspace to Read-only.")
                if sandbox["type"] == "workspaceWrite" and sandbox.get("networkAccess") is not False:
                    raise WorkerError("Codex did not confirm that worker network access is disabled.")
            if persist or self.isolated:
                reported_cwd = reply.get("cwd")
                if not reported_cwd or Path(reported_cwd).resolve() != Path(cwd).resolve():
                    raise WorkerError("Codex did not confirm the requested thread workspace.")
            if persist:
                if replied_natively and self.thread != native_thread:
                    raise WorkerError("Codex returned a different native thread.")
                if not re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", self.thread):
                    raise WorkerError("Codex returned an invalid native thread identifier.")
                self.emit("native-thread", "Existing native thread resumed." if replied_natively else
                          "Persistent Codex thread opened.", thread_id=self.thread, resumed=replied_natively)
            label = "Read-only" if sandbox["type"] == "readOnly" else "Workspace Access"
            if self.isolated and not self.readonly:
                label = "Workspace Access · isolated worktree"
            elif self.deny_escalation and not self.readonly:
                label = "Full Access · workspace sandbox"
            self.emit("permission", label, permission={
                "status": "active", "label": label, "provider": "codex",
                "sandbox": sandbox["type"], "approval_policy": reply.get("approvalPolicy"),
            })
            self.emit("provider", f'Codex approval policy · {reply.get("approvalPolicy", "server default")}')
            if self.account_changed:
                self.confirm_account(deadline)
            result = self.call("turn/start", {"threadId": self.thread, "cwd": str(cwd),
                "input": message_input(prompt, images), "model": model.slug, "effort": model.effort,
                "outputSchema": self.schema}, deadline)
            self.turn = result["turn"]["id"]
            while self.completion is None:
                self.event(self.read(deadline))
            if self.control.stop.is_set() or self.external_stop():
                raise WorkerError(self.abort_reason())
            if self.completion.get("status") != "completed" or not self.final:
                error = self.completion.get("error") or {}
                raise WorkerError(self.classify(" ".join(self.errors) + " " + str(error.get("message", ""))))
            return parse(self.final, self.root)
        finally:
            for request_id in list(self.approvals):
                self.emit("approval-resolved", f"{request_id} · worker closed", approval_id=request_id)
            for text in self.steers.values():
                self.emit("control", "Worker closed before acknowledging the steering message.", unsent=text)
            if self.thread:
                try:
                    self.request("thread/unsubscribe", {"threadId": self.thread})
                except OSError:
                    pass

    def confirm_account(self, deadline):
        if not self.expected_account:
            return
        from relay_ai_studio.orchestrator import invalidate_account
        from relay_ai_studio.providers import account_fingerprint, codex_identity

        account = codex_identity(self.call("account/read", {"refreshToken": False}, deadline))
        if account.get("type") != "chatgpt" or account_fingerprint(account, self.account_home) != self.expected_account:
            invalidate_account("codex")
            self.emit("account-change", "Codex account changed.")
            raise WorkerError("Codex account changed. Refresh provider metadata before resuming.")
        self.account_changed = False


def agy_turn(process, control, external_stop, prompt, seconds, parse, root, classify):
    process.send(prompt)
    process.process.stdin.close()
    deadline = time.monotonic() + seconds
    output_tail = []
    envelope = None
    conversation = None
    permission = None
    updates = set()
    while time.monotonic() < deadline:
        if control.stop.is_set() or external_stop():
            raise WorkerError(control.stop_reason if control.stop.is_set() else "cancelled")
        try:
            action, value = control.actions.get_nowait()
        except queue.Empty:
            pass
        else:
            if action == "steer":
                control.emit("control", "Antigravity cannot steer this headless turn.", {"unsent": value})
        stderr = bytes(process.stderr).decode("utf-8", "replace")
        if (match := AGY_PERMISSION.search(stderr)):
            permission = stderr[max(0, match.start() - 100):match.end() + 220].strip()
        line = process.poll_line(POLL)
        if line is NO_LINE:
            continue
        if line is None:
            break
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        kind = event.get("event")
        if kind == "init":
            initial = event.get("init", {})
            conversation = event.get("conversation_id")
            control.emit("provider", f'Antigravity permission mode · {initial.get("permission_mode", "default")}', {})
            mode = initial.get("permission_mode")
            label = f"Antigravity · {mode}" if mode else "Antigravity · sandbox requested; native mode unreported"
            control.emit("permission", label, {"permission": {
                "status": "active" if mode else "pending", "label": label, "provider": "agy",
            }})
        elif kind == "step_update":
            step = event.get("step_update") or {}
            label, state = step.get("step_type") or "step", step.get("state") or ""
            index = step.get("step_index")
            identity = (index, label, state)
            if label not in {"user_input", "agent_response", "thinking", "model_thought"} and identity not in updates:
                updates.add(identity)
                detail = step.get("tool_name") or step.get("file_path") or step.get("path") or ""
                control.emit("tool", f'{label} · {state}' + (f" · {detail}" if detail else ""), {})
            error = step.get("error")
            if isinstance(error, (str, dict)) and AGY_PERMISSION.search(str(error)):
                permission = str(error)[:360]
        elif kind == "result":
            if envelope is not None:
                raise WorkerError("Unexpected additional Antigravity turn.")
            envelope = event.get("result") or {}
            output_tail.append(str(envelope.get("error") or ""))
            conversation = conversation or envelope.get("conversation_id")
    else:
        raise WorkerError("timeout")
    stderr = bytes(process.stderr).decode("utf-8", "replace")
    if permission or AGY_PERMISSION.search(stderr):
        control.emit("handoff", permission or "Antigravity could not obtain permission in headless mode.",
                     {"conversation": conversation})
        raise WorkerError("Antigravity approval blocked · use /handoff for an interactive session.")
    while process.process.poll() is None and time.monotonic() < deadline:
        if control.stop.is_set() or external_stop():
            raise WorkerError(control.stop_reason if control.stop.is_set() else "cancelled")
        time.sleep(0.05)
    if process.process.poll() is None:
        raise WorkerError("timeout")
    if process.process.poll() or not envelope or envelope.get("status") != "SUCCESS":
        raise WorkerError(classify(" ".join(output_tail) + " " + stderr))
    response = envelope.get("response", "")
    if isinstance(response, dict) and response.get("type") == "text":
        response = response.get("text", "")
    return parse(response, root)
