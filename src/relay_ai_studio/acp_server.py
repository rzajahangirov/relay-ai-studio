"""Standards-compliant Agent Client Protocol (ACP v1) JSON-RPC 2.0 server over stdio."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sys
import threading
import urllib.parse
import uuid

from relay_ai_studio.processes import WorkerError
from relay_ai_studio.studio_core import (
    GitDiffManager,
    PERMISSION_MODES,
    SLASH_COMMANDS,
    STUDIO_VERSION,
    StudioEngine,
    SettingsManager,
    available_efforts,
)


ACP_PROTOCOL_VERSION = 1


def _uri_to_path(uri: str | None) -> str | None:
    if not uri or not isinstance(uri, str):
        return None
    if uri.startswith("file://"):
        parsed = urllib.parse.urlparse(uri)
        path = urllib.parse.unquote(parsed.path)
        if os.name == "nt" and path.startswith("/") and len(path) >= 3 and path[2] == ":":
            path = path[1:]
        return path
    return uri


class ACPServer:
    """Bidirectional ACP v1 JSON-RPC 2.0 server backed by StudioEngine (zero backend duplication)."""

    def __init__(self, cwd: Path | None = None, stdin=None, stdout=None, client_factory=None):
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._next_server_id = 1
        self._pending_client_calls: dict[str | int, tuple[threading.Event, dict]] = {}
        self._client_capabilities: dict = {}
        self._initialized = False
        self._prompt_threads: dict[str, threading.Thread] = {}
        self.engine = StudioEngine(cwd=cwd, client_factory=client_factory, event_callback=self._on_studio_event)

    def _write(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        with self._write_lock:
            self.stdout.write(line + "\n")
            self.stdout.flush()

    def _notify(self, method: str, params: dict) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def _send_session_update(self, session_id: str, update: dict) -> None:
        self._notify("session/update", {"sessionId": session_id, "update": update})

    def _call_client(self, method: str, params: dict, timeout: float = 300.0) -> dict | None:
        """Send a JSON-RPC request from agent -> client (e.g. session/request_permission) and await reply."""
        with self._pending_lock:
            req_id = f"relay-acp-{self._next_server_id}"
            self._next_server_id += 1
            ev = threading.Event()
            box: dict = {}
            self._pending_client_calls[req_id] = (ev, box)
        self._write({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        if not ev.wait(timeout=timeout):
            with self._pending_lock:
                self._pending_client_calls.pop(req_id, None)
            return None
        return box.get("response")

    def _available_models_payload(self, session: dict) -> dict:
        cat = self.engine.get_catalog(refresh=False)
        available = [
            {"modelId": "auto", "name": "Auto (Quota-Aware Routing)"},
            {"modelId": "codex", "name": "Codex Only (Auto)"},
            {"modelId": "agy-gemini", "name": "Antigravity Gemini Only (Auto)"},
            {"modelId": "agy-claude", "name": "Antigravity Claude Only (Auto)"},
        ]
        for item in cat["raw_models"]:
            mid = f'{item["provider"]}:{item["slug"]}:{item["effort"]}'
            available.append({
                "modelId": mid,
                "name": f'{item["provider"]} · {item["slug"]} ({item["effort"]})',
            })
        current = session.get("model") or session.get("provider_scope", "auto")
        return {"availableModels": available, "currentModelId": current}

    def _modes_payload(self, session: dict) -> dict:
        current = session.get("permission_mode", "ask")
        return {
            "currentModeId": current,
            "availableModes": [
                {"id": m["id"], "name": m["name"], "description": m["description"]}
                for m in PERMISSION_MODES if not m.get("requires_confirmation") or m["id"] == current
            ],
        }

    def _config_options_payload(self, session: dict) -> list[dict]:
        models_info = self._available_models_payload(session)
        model_opts = [{"value": m["modelId"], "name": m["name"]} for m in models_info["availableModels"]]
        catalog = self.engine.get_catalog(refresh=False)
        effort_opts = [{"value": "auto", "name": "Auto"}] + [
            {"value": e, "name": "XHigh" if e == "xhigh" else e.capitalize()}
            for e in available_efforts(catalog["raw_models"], session)
        ]
        modes = self._modes_payload(session)
        mode_opts = [{"value": m["id"], "name": m["name"], "description": m["description"]}
                     for m in modes["availableModes"]]
        return [
            {"id": "execution_mode", "name": "Relay Execution", "type": "select",
             "currentValue": session.get("execution_mode", "standard"),
             "options": [{"value": "standard", "name": "Standard"}, {"value": "supervisor", "name": "Supervisor"}]},
            {"id": "supervisor_model", "name": "Supervisor Model / Effort", "type": "select",
             "currentValue": (session.get("supervisor") or {}).get("model") or "unconfigured",
             "options": [{"value": "unconfigured", "name": "Select a Supervisor model"}] +
             [item for item in model_opts if item["value"].count(":") == 2]},
            {
                "id": "model",
                "name": "Model",
                "category": "model",
                "type": "select",
                "currentValue": models_info["currentModelId"],
                "options": model_opts,
            },
            {
                "id": "thought_level",
                "name": "Reasoning Effort",
                "category": "thought_level",
                "type": "select",
                "currentValue": session.get("reasoning") or "auto",
                "options": effort_opts,
            },
            {
                "id": "mode",
                "name": "Permission Mode",
                "category": "mode",
                "type": "select",
                "currentValue": modes["currentModeId"],
                "options": mode_opts,
            },
        ]

    def _emit_available_commands(self, session_id: str) -> None:
        cmds = [
            {
                "name": c["name"],
                "description": c["description"],
                "input": {"hint": c["usage"]},
            }
            for c in SLASH_COMMANDS
        ]
        self._send_session_update(session_id, {
            "sessionUpdate": "available_commands_update",
            "availableCommands": cmds,
        })

    def _on_studio_event(self, event: dict) -> None:
        sid = event.get("session_id")
        etype = event.get("type")
        if not sid:
            return
        if etype == "message_chunk":
            text = event.get("text", "")
            if text:
                suffix = "" if text.endswith("\n") else "\n"
                self._send_session_update(sid, {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": text + suffix},
                })
        elif etype == "plan_update":
            steps = event.get("steps") or []
            entries = [{"content": s, "priority": "medium", "status": "in_progress"} for s in steps]
            self._send_session_update(sid, {
                "sessionUpdate": "plan",
                "entries": entries,
            })
        elif etype == "supervisor_update":
            nodes = (event.get("plan") or {}).get("subtasks", [])
            self._send_session_update(sid, {"sessionUpdate": "plan", "entries": [
                {"content": n["assignment"], "priority": "medium",
                 "status": "completed" if n["status"] == "completed" else
                           "in_progress" if n["status"] == "running" else "pending"} for n in nodes]})
        elif etype == "tool_call":
            tc = event.get("tool_call") or {}
            kind_map = {"shell": "execute", "file": "edit", "tool": "other", "output": "execute"}
            self._send_session_update(sid, {
                "sessionUpdate": "tool_call",
                "toolCallId": tc.get("id") or uuid.uuid4().hex[:8],
                "title": tc.get("text", "Tool activity")[:200],
                "kind": kind_map.get(tc.get("kind"), "other"),
                "status": "completed",
                "content": [{"type": "content", "content": {"type": "text", "text": tc.get("text", "")}}],
            })
        elif etype == "worker_update":
            w = event.get("worker") or {}
            ev_name = event.get("event")
            if ev_name in {"worker-start", "worker-end"}:
                status = "in_progress" if ev_name == "worker-start" else (
                    "completed" if w.get("status") == "completed" else "failed"
                )
                self._send_session_update(sid, {
                    "sessionUpdate": "tool_call" if ev_name == "worker-start" else "tool_call_update",
                    "toolCallId": f"worker-{w.get('id', 'w')}",
                    "title": f'{w.get("role", "Worker")} · {w.get("provider")}:{w.get("slug")}/{w.get("effort")}',
                    "kind": "other",
                    "status": status,
                })
        elif etype == "diff_update":
            diff = event.get("diff") or {}
            for f in (diff.get("files") or [])[:12]:
                self._send_session_update(sid, {
                    "sessionUpdate": "tool_call",
                    "toolCallId": f"diff-{uuid.uuid4().hex[:8]}",
                    "title": f'File change: {f["path"]} (+{f["added"]} -{f["removed"]})',
                    "kind": "edit",
                    "status": "completed",
                    "locations": [{"path": f.get("abs_path") or f["path"]}],
                    "content": [{
                        "type": "diff",
                        "path": f.get("abs_path") or f["path"],
                        "oldText": "",
                        "newText": f.get("diff", ""),
                    }],
                })
        elif etype == "session_update":
            sess = event.get("session") or {}
            self._send_session_update(sid, {
                "sessionUpdate": "session_info_update",
                "title": sess.get("title"),
                "updatedAt": sess.get("updated"),
            })
        elif etype == "approval_request":
            # Forward real approval request to ACP client on a dedicated thread so event emitter never deadlocks
            threading.Thread(
                target=self._handle_acp_permission,
                args=(sid, event),
                daemon=True,
            ).start()

    def _handle_acp_permission(self, sid: str, event: dict) -> None:
        approval_id = event["approval_id"]
        choices = event.get("choices") or ["deny", "cancel"]
        option_meta = {
            "once": ("Approve once", "allow_once"),
            "session": ("Approve for session", "allow_always"),
            "deny": ("Deny", "reject_once"),
            "cancel": ("Cancel task", "reject_always"),
        }
        options = [
            {"optionId": c, "name": option_meta[c][0], "kind": option_meta[c][1]}
            for c in choices if c in option_meta
        ]
        reply = self._call_client("session/request_permission", {
            "sessionId": sid,
            "toolCall": {
                "toolCallId": f"approval-{approval_id}",
                "title": event.get("text", "Permission requested")[:240],
                "kind": "edit" if event.get("kind") == "workspace_write" else "execute",
                "status": "pending",
            },
            "options": options,
        })
        decision = "cancel"
        if isinstance(reply, dict):
            res = reply.get("result") or {}
            outcome = res.get("outcome") or {}
            if outcome.get("outcome") == "selected":
                picked = outcome.get("optionId")
                if picked in choices:
                    decision = picked
            elif outcome.get("outcome") == "cancelled":
                decision = "cancel"
        try:
            self.engine.resolve_approval(sid, approval_id, decision)
        except Exception:
            pass

    def _parse_prompt_blocks(self, blocks: list) -> tuple[str, list[dict]]:
        text_parts: list[str] = []
        attachments: list[dict] = []
        for blk in blocks:
            if not isinstance(blk, dict):
                continue
            btype = blk.get("type")
            if btype == "text":
                t = str(blk.get("text") or "")
                if t:
                    text_parts.append(t)
            elif btype == "image":
                mime = blk.get("mimeType") or blk.get("mime_type") or "image/png"
                if blk.get("data"):
                    attachments.append({
                        "name": blk.get("name") or "acp-image.png",
                        "mime_type": mime,
                        "data_base64": blk["data"],
                    })
                elif blk.get("uri"):
                    attachments.append({
                        "name": blk.get("name") or Path(_uri_to_path(blk["uri"]) or "image.png").name,
                        "mime_type": mime,
                        "path": _uri_to_path(blk["uri"]),
                    })
                else:
                    raise WorkerError("Image content block missing both data and uri.")
            elif btype == "resource":
                res = blk.get("resource") or {}
                uri = res.get("uri")
                mime = res.get("mimeType") or "text/plain"
                path = _uri_to_path(uri)
                if "blob" in res and res["blob"]:
                    attachments.append({
                        "name": Path(path).name if path else "resource.bin",
                        "mime_type": mime,
                        "data_base64": res["blob"],
                    })
                elif "text" in res and res["text"] is not None:
                    attachments.append({
                        "name": Path(path).name if path else "resource.txt",
                        "mime_type": mime,
                        "data_base64": base64.b64encode(str(res["text"]).encode("utf-8")).decode("ascii"),
                    })
                elif path:
                    attachments.append({"path": path, "mime_type": mime})
                else:
                    raise WorkerError("Embedded resource block has no content or uri.")
            elif btype == "resource_link":
                path = _uri_to_path(blk.get("uri"))
                if not path:
                    raise WorkerError("resource_link block missing uri.")
                attachments.append({
                    "path": path,
                    "name": blk.get("name") or Path(path).name,
                    "mime_type": blk.get("mimeType") or "",
                })
            else:
                raise WorkerError(
                    f"Unsupported ACP content block type '{btype}'. "
                    "Supported blocks: text, image, resource, resource_link."
                )
        return "\n".join(text_parts).strip(), attachments

    def handle_request(self, req_id, method: str, params: dict) -> None:
        try:
            if method == "initialize":
                self._initialized = True
                self._client_capabilities = params.get("clientCapabilities") or {}
                client_ver = params.get("protocolVersion", ACP_PROTOCOL_VERSION)
                negotiated = ACP_PROTOCOL_VERSION if isinstance(client_ver, int) else str(ACP_PROTOCOL_VERSION)
                result = {
                    "protocolVersion": negotiated,
                    "agentCapabilities": {
                        "loadSession": True,
                        "promptCapabilities": {
                            "image": True,
                            "audio": False,
                            "embeddedContext": True,
                        },
                        "sessionCapabilities": {
                            "resume": {},
                            "load": {},
                            "list": {},
                            "close": {},
                        },
                        "mcpCapabilities": {"http": False, "sse": False},
                    },
                    "agentInfo": {
                        "name": "Relay AI Studio",
                        "title": "Relay AI Studio",
                        "version": STUDIO_VERSION,
                    },
                    "authMethods": [
                        {
                            "id": "rza-local-subscriptions",
                            "name": "Existing Codex & Antigravity Local Logins",
                            "description": "Reuses existing authenticated local Codex and Antigravity CLI sessions.",
                        }
                    ],
                }
                self._write({"jsonrpc": "2.0", "id": req_id, "result": result})
                return

            if method == "authenticate":
                cat = self.engine.get_catalog(refresh=False)
                authenticated = any(value == "available" for value in cat["providers"].values())
                self._write({"jsonrpc": "2.0", "id": req_id,
                             "result": {"authenticated": authenticated, "providers": cat["providers"]}})
                return

            if method == "session/new":
                if params.get("cwd"):
                    self.engine.set_workspace(params["cwd"])
                session = self.engine.sessions.create(self.engine.root, self.engine.cwd, "New Session",
                                                      SettingsManager.get_settings(self.engine.root)["studio"])
                result = {
                    "sessionId": session["id"],
                    "models": self._available_models_payload(session),
                    "modes": self._modes_payload(session),
                    "configOptions": self._config_options_payload(session),
                }
                self._write({"jsonrpc": "2.0", "id": req_id, "result": result})
                self._emit_available_commands(session["id"])
                self.engine.queue_usage_refresh(session["id"])
                return

            if method in {"session/load", "session/resume"}:
                if params.get("cwd"):
                    self.engine.set_workspace(params["cwd"])
                sid = params.get("sessionId")
                session = self.engine.sessions.get(self.engine.root, sid) if sid else None
                if not session:
                    raise WorkerError(f"Session not found: {sid}")
                result = {
                    "sessionId": session["id"],
                    "models": self._available_models_payload(session),
                    "modes": self._modes_payload(session),
                    "configOptions": self._config_options_payload(session),
                }
                if method == "session/load":
                    for msg in session.get("messages", [])[-40:]:
                        upd_kind = "user_message_chunk" if msg.get("role") == "user" else "agent_message_chunk"
                        self._send_session_update(session["id"], {
                            "sessionUpdate": upd_kind,
                            "content": {"type": "text", "text": str(msg.get("text") or "")},
                        })
                self._write({"jsonrpc": "2.0", "id": req_id, "result": result})
                self._emit_available_commands(session["id"])
                self.engine.queue_usage_refresh(session["id"])
                return

            if method == "session/list":
                if params.get("cwd"):
                    self.engine.set_workspace(params["cwd"])
                items = self.engine.sessions.list(self.engine.root, include_archived=False)
                sessions = [
                    {
                        "sessionId": s["id"],
                        "cwd": str(self.engine.cwd),
                        "title": s["title"],
                        "updatedAt": s["updated"],
                    }
                    for s in items
                ]
                self._write({"jsonrpc": "2.0", "id": req_id, "result": {"sessions": sessions}})
                return

            if method == "session/close":
                sid = params.get("sessionId")
                if sid:
                    self.engine.cancel_session(sid)
                self._write({"jsonrpc": "2.0", "id": req_id, "result": {}})
                return

            if method == "session/set_mode":
                sid = params["sessionId"]
                mode_id = params["modeId"]
                session = self.engine.set_session_config(sid, {"permission_mode": mode_id})
                self._write({"jsonrpc": "2.0", "id": req_id, "result": {"configOptions": self._config_options_payload(session)}})
                self._send_session_update(sid, {"sessionUpdate": "current_mode_update", "currentModeId": mode_id})
                return

            if method == "session/set_model":
                sid = params["sessionId"]
                model_id = params["modelId"]
                updates = {"provider_scope": model_id, "model": None} if model_id in {
                    "auto", "codex", "agy", "agy-gemini", "agy-claude"
                } else {"model": model_id}
                session = self.engine.set_session_config(sid, updates)
                self._write({"jsonrpc": "2.0", "id": req_id, "result": {"configOptions": self._config_options_payload(session)}})
                self._send_session_update(sid, {"sessionUpdate": "config_option_update", "configOptions": self._config_options_payload(session)})
                return

            if method == "session/set_config_option":
                sid = params["sessionId"]
                cid = params["configId"]
                val = params["value"]
                if cid == "mode":
                    updates = {"permission_mode": val}
                elif cid == "thought_level":
                    updates = {"reasoning": val}
                elif cid == "execution_mode":
                    updates = {"execution_mode": val}
                elif cid == "supervisor_model":
                    updates = {"supervisor": {"model": None if val == "unconfigured" else val}}
                elif cid == "model":
                    updates = {"provider_scope": val, "model": None} if val in {
                        "auto", "codex", "agy", "agy-gemini", "agy-claude"
                    } else {"model": val}
                else:
                    raise WorkerError(f"Unknown config option: {cid}")
                session = self.engine.set_session_config(sid, updates)
                opts = self._config_options_payload(session)
                self._write({"jsonrpc": "2.0", "id": req_id, "result": {"configOptions": opts}})
                self._send_session_update(sid, {"sessionUpdate": "config_option_update", "configOptions": opts})
                return

            if method == "session/cancel":
                sid = params.get("sessionId")
                if sid:
                    self.engine.cancel_session(sid)
                if req_id is not None:
                    self._write({"jsonrpc": "2.0", "id": req_id, "result": {}})
                return

            if method == "session/prompt":
                sid = params["sessionId"]
                pending = self._prompt_threads.get(sid)
                if pending and pending.is_alive():
                    raise WorkerError("A prompt is already running in this ACP session.")
                blocks = params.get("prompt") or []
                prompt_text, attachments = self._parse_prompt_blocks(blocks)
                # Run prompt in background thread so stdio reader stays alive for session/cancel & permission replies!
                def run_prompt_bg():
                    try:
                        res = self.engine.run_prompt(
                            session_id=sid,
                            prompt_text=prompt_text,
                            attachments=attachments,
                            blocking=True,
                        )
                        stop = res.get("stop_reason", "end_turn")
                        if stop not in {"end_turn", "cancelled", "max_tokens", "max_turn_requests", "refusal"}:
                            stop = "refusal"
                        self._write({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": stop}})
                    except Exception as exc:
                        self._write({
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32000, "message": str(exc)},
                        })
                    finally:
                        self._prompt_threads.pop(sid, None)

                t = threading.Thread(target=run_prompt_bg, name=f"relay-acp-prompt-{sid[:8]}", daemon=True)
                self._prompt_threads[sid] = t
                t.start()
                return

            if req_id is not None:
                self._write({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                })
        except Exception as exc:
            if req_id is not None:
                self._write({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": str(exc)},
                })

    def serve(self) -> int:
        try:
            for line in self.stdin:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                # Route responses to agent-initiated client calls (e.g., session/request_permission)
                if "method" not in msg and "id" in msg:
                    rid = msg["id"]
                    with self._pending_lock:
                        waiter = self._pending_client_calls.pop(rid, None)
                    if waiter:
                        ev, box = waiter
                        box["response"] = msg
                        ev.set()
                    continue
                method = msg.get("method")
                if not method:
                    continue
                self.handle_request(msg.get("id"), method, msg.get("params") or {})
        finally:
            self.engine.shutdown()
            for t in list(self._prompt_threads.values()):
                t.join(timeout=2.0)
        return 0


def run_acp(argv: list[str] | None = None) -> int:
    cwd = None
    args = list(argv or [])
    if "--cwd" in args:
        idx = args.index("--cwd")
        if idx + 1 < len(args):
            cwd = Path(args[idx + 1])
    server = ACPServer(cwd=cwd)
    return server.serve()
