"""Bridge explicit Supervisor CLI tasks to the same Studio engine and approvals."""
import queue
import sys

from relay_ai_studio.processes import WorkerError


def supervisor_cli(engine, session_id, prompt, task_id=None, terminal=None):
    session = engine.sessions.get(engine.root, session_id)
    if not session:
        raise WorkerError("Supervisor CLI requires an existing Relay session ID in this project.")
    if not task_id and session.get("execution_mode") != "supervisor":
        raise WorkerError("Select Supervisor in that session before starting a Supervisor CLI task.")
    events = queue.Queue()
    engine.event_callback = events.put_nowait
    engine.run_prompt(session_id, prompt, resume=task_id is not None, task_id=task_id, blocking=False)
    deferred_stop = False
    try:
        while True:
            if terminal:
                if terminal.stop.is_set() and not deferred_stop:
                    reason = terminal.stop_reason
                    if "pause" in reason:
                        try:
                            engine.supervisor_action(session_id, "pause")
                        except WorkerError:
                            engine.cancel_session(session_id)
                    else:
                        engine.cancel_session(session_id)
                    deferred_stop = True
                try:
                    action, value = terminal.actions.get_nowait()
                except queue.Empty:
                    pass
                else:
                    if action == "approval":
                        engine.resolve_approval(session_id, *value)
                    elif action == "steer":
                        engine.steer_worker(session_id, value)
            try:
                event = events.get(timeout=0.2)
            except queue.Empty:
                continue
            kind = event["type"]
            text = event.get("text") or ""
            if kind == "turn_complete":
                if not terminal and event.get("summary"):
                    print(event["summary"], flush=True)
                return 0 if event.get("stop_reason") == "end_turn" else 2
            if kind == "approval_request":
                if terminal:
                    terminal.emit("approval", text, {"approval_id": event["approval_id"], "choices": event["choices"]})
                    continue
                decision = "deny"
                if sys.stdin.isatty():
                    print(text, flush=True)
                    offered = "/".join(event["choices"])
                    response = input(f"Permission [{offered}]: ").strip().lower()
                    if response in event["choices"]:
                        decision = response
                engine.resolve_approval(session_id, event["approval_id"], decision)
                continue
            if kind == "worker_update" and terminal:
                terminal.emit(event["event"], text, {"worker": event["worker"]})
            elif kind in {"checkpoint", "error", "message_chunk", "supervisor_update", "worker_update"}:
                message = text or event.get("status")
                if message:
                    if terminal:
                        terminal.emit("worker" if kind == "message_chunk" else kind, message, {})
                    else:
                        print(message, flush=True)
    except (KeyboardInterrupt, EOFError):
        engine.cancel_session(session_id)
        return 2
    finally:
        engine.shutdown()
