"""Local task journal, project memory and verified execution observations."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import re
import time
from uuid import uuid4

from relay_ai_studio.processes import ProjectLock, WorkerError


def safe_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,72}", value):
        raise WorkerError("Invalid Relay identifier.")
    return value


class TaskJournal:
    def __init__(self, directory):
        self.directory = directory

    def save(self, state):
        from relay_ai_studio.orchestrator import save

        owner = safe_id(state.get("studio_session_id") or "cli")
        folder = self.directory / "sessions" / owner / "tasks"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (safe_id(state["id"]) + ".json")
        save(path, state)

    def get(self, task_id=None, session_id=None, *, unfinished=False):
        candidates = self.list(session_id, full=True)
        if task_id is not None:
            safe_id(task_id)
            candidates = [state for state in candidates if state["id"] == task_id]
        if unfinished:
            candidates = [state for state in candidates if state["status"] != "completed"]
        return candidates[0] if candidates else None

    def list(self, session_id=None, *, full=False):
        from relay_ai_studio.orchestrator import load

        if session_id is not None:
            safe_id(session_id)
        tasks = {}
        current = self.directory / "task.json"
        old = sorted(self.directory.glob("task-*.json"))
        if session_id is None:
            modern = (self.directory / "sessions").glob("*/tasks/*.json")
        else:
            modern = (self.directory / "sessions" / session_id / "tasks").glob("*.json")
        for path in [*old, *modern, current]:
            state = load(path, None)
            if not isinstance(state, dict) or not state.get("id") or not state.get("status"):
                continue
            if session_id is not None and state.get("studio_session_id") != session_id:
                continue
            tasks[state["id"]] = state
        ordered = sorted(tasks.values(), key=lambda s: s.get("updated") or s.get("created") or "", reverse=True)
        if full:
            return ordered
        return [{k: s.get(k) for k in ("id", "status", "updated", "created", "studio_session_id",
                                        "execution_mode", "supervisor_status", "reason")}
                | {"task": s.get("task", "")[:180]} for s in ordered[:100]]


class ProjectMemory:
    """Project-only user facts and local observations with a bounded prompt selection."""

    def __init__(self, directory):
        self.directory = directory
        self.path = directory / "memory.json"

    def get(self):
        from relay_ai_studio.orchestrator import load

        return {"enabled": False, "entries": [], **(load(self.path, {}) or {})}

    def update(self, action, payload):
        from relay_ai_studio.orchestrator import private, save, SECRET_PATH

        self.directory.mkdir(parents=True, exist_ok=True)
        with ProjectLock(self.directory / "memory.lock"):
            state = self.get()
            entries = state["entries"]
            if action == "enable":
                state["enabled"] = payload.get("enabled") is True
            elif action in {"add", "edit"}:
                text = payload.get("text")
                source = payload.get("source", "user")
                if not isinstance(text, str) or not text.strip() or len(text) > 800 or private(text):
                    raise WorkerError("Memory requires safe project information of up to 800 characters.")
                if not isinstance(source, str) or len(source) > 180 or private(source) or SECRET_PATH.search(source):
                    raise WorkerError("Memory source may not identify a protected path.")
                identity = safe_id(payload["id"]) if action == "edit" else uuid4().hex
                old = next((entry for entry in entries if entry["id"] == identity), None)
                if action == "edit" and old is None:
                    raise WorkerError("Memory entry not found.")
                entry = {"id": identity, "text": text.strip(), "source": source, "confidence": "user-confirmed",
                         "persistent": payload.get("persistent") is True, "updated": time.time()}
                if old is not None:
                    entries[entries.index(old)] = entry
                elif len(entries) < 120:
                    entries.append(entry)
                else:
                    raise WorkerError("Project memory is full. Remove an entry before adding more.")
            elif action == "remove":
                identity = safe_id(payload.get("id"))
                state["entries"] = [entry for entry in entries if entry["id"] != identity]
            elif action == "clear":
                if payload.get("confirm") is not True:
                    raise WorkerError("Confirm clearing project memory.")
                state["entries"] = []
            else:
                raise WorkerError("Unsupported memory action.")
            save(self.path, state)
            return state

    def relevant(self, objective):
        state = self.get()
        if not state["enabled"]:
            return []
        terms = set(re.findall(r"[\w.-]{3,}", objective.lower()))
        ranked = []
        for entry in state["entries"]:
            match = len(terms.intersection(re.findall(r"[\w.-]{3,}", entry["text"].lower())))
            if match or entry.get("persistent"):
                ranked.append((match, entry.get("persistent", False), entry["updated"], entry))
        ranked.sort(key=lambda item: item[:3], reverse=True)
        return [{k: entry[k] for k in ("text", "source", "confidence")} for *_, entry in ranked[:4]]

    def observe(self, root):
        """Record detected manifest files only. Do not learn arbitrary model statements."""
        from relay_ai_studio.orchestrator import save

        signs = {"pyproject.toml": "Python project manifest", "package.json": "Node project manifest",
                 "Cargo.toml": "Rust project manifest", "go.mod": "Go module manifest",
                 "pom.xml": "Maven project manifest", "build.gradle": "Gradle project manifest"}
        with ProjectLock(self.directory / "memory.lock"):
            state = self.get()
            if not state["enabled"]:
                return
            by_id = {entry["id"]: entry for entry in state["entries"]}
            changed = False
            for name, category in signs.items():
                candidate = root / name
                key = hashlib.sha256(("manifest:" + name).encode()).hexdigest()[:24]
                if candidate.is_file() and not candidate.is_symlink() and key not in by_id and len(by_id) < 120:
                    by_id[key] = {"id": key, "text": f"{category} was detected.", "source": name,
                                  "confidence": "observed-file", "persistent": False, "updated": time.time()}
                    changed = True
            if changed:
                state["entries"] = list(by_id.values())
                save(self.path, state)


class Performance:
    """Local, consent-based aggregates. Keeps bounded daily counters and no prompt text."""

    def __init__(self, directory):
        self.directory = directory
        self.path = directory / "performance.json"

    def get(self):
        from relay_ai_studio.orchestrator import load

        return {"enabled": False, "days": {}, **(load(self.path, {}) or {})}

    def update(self, enabled=None, reset=False):
        from relay_ai_studio.orchestrator import save

        self.directory.mkdir(parents=True, exist_ok=True)
        with ProjectLock(self.directory / "performance.lock"):
            data = self.get()
            if enabled is not None:
                data["enabled"] = enabled is True
            if reset:
                data["days"] = {}
            save(self.path, data)
            return data

    def record(self, model, role, category, status, duration, verified=False):
        from relay_ai_studio.orchestrator import save

        with ProjectLock(self.directory / "performance.lock"):
            data = self.get()
            if not data["enabled"]:
                return
            label = re.sub(r"[^a-z0-9-]", "-", role.lower())[:40]
            key = f"{model.pin}|{label}|{category}"
            day = datetime.now(timezone.utc).date().isoformat()
            series = data["days"].setdefault(day, {})
            if key not in series and len(series) >= 120:
                return
            bucket = series.setdefault(key, {"count": 0, "seconds": 0, "outcomes": {}, "verified": 0})
            bucket["count"] += 1
            bucket["seconds"] += round(max(0, min(duration, 7200)), 2)
            outcome = status if status in {"completed", "failed", "quota", "timeout", "cancelled", "authentication",
                                            "permission", "provider failure", "changes_requested"} else "other"
            bucket["outcomes"][outcome] = bucket["outcomes"].get(outcome, 0) + 1
            bucket["verified"] += int(verified)
            data["days"] = dict(sorted(data["days"].items())[-30:])
            save(self.path, data)

    def hints(self, models):
        data = self.get()
        if not data["enabled"]:
            return {}
        allowed = {model.pin for model in models}
        seen = Counter()
        observations = {}
        now = datetime.now(timezone.utc).date()
        for day, series in data["days"].items():
            age = max(0, (now - datetime.fromisoformat(day).date()).days)
            weight = 0.5 ** (age / 7)
            for key, bucket in series.items():
                pin = key.split("|", 1)[0]
                if pin not in allowed:
                    continue
                seen[pin] += bucket["count"]
                sample = observations.setdefault(pin, [0.0, 0.0, 0.0])
                outcome = bucket["outcomes"]
                sample[0] += weight * bucket["verified"]
                sample[1] += weight * (outcome.get("failed", 0) + outcome.get("changes_requested", 0))
                sample[2] += weight * outcome.get("timeout", 0)
        return {pin: {"samples": seen[pin], "weighted_verified": round(a, 2),
                      "weighted_failed_or_review": round(b, 2), "weighted_timeouts": round(c, 2)}
                for pin, (a, b, c) in observations.items() if seen[pin] >= 5}
