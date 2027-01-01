"""Local task journal, project memory and verified execution observations."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
from pathlib import Path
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

    KINDS = ("stack", "architecture", "convention", "preference", "business-rule", "decision", "known-issue",
             "verified-solution", "completed-work", "pending-work", "note")

    def __init__(self, directory, root=None, scope="project"):
        self.directory = directory
        self.root = root
        self.scope = scope
        self.path = directory / "memory.json"

    def get(self):
        from relay_ai_studio.orchestrator import load

        return {"enabled": False, "entries": [], **(load(self.path, {}) or {})}

    def fingerprint(self, reference):
        from relay_ai_studio.orchestrator import SECRET_PATH

        if not self.root or not reference or SECRET_PATH.search(reference):
            return None
        root = self.root.resolve()
        component = Path(reference)
        path = (root / component).resolve()
        if component.is_absolute() or not path.is_relative_to(root) or not path.is_file() or (
                (root / component).is_symlink() or path.stat().st_size > 1_000_000):
            return None
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    @staticmethod
    def normalized(value):
        return " ".join(value.casefold().split())

    def view(self):
        state = self.get()
        items = [dict(entry) for entry in state["entries"]]
        topics = {}
        for item in items:
            item.setdefault("kind", "note")
            item.setdefault("topic", "")
            item.setdefault("verification", item.get("confidence", "user-confirmed"))
            item["status"] = "current"
            source_hash = item.get("source_hash")
            if source_hash:
                try:
                    unchanged = self.fingerprint(item.get("source")) == source_hash
                except OSError:
                    unchanged = False
                if not unchanged:
                    item["status"] = "outdated"
            topic = self.normalized(item["topic"])
            if topic and item["status"] == "current":
                topics.setdefault((item["kind"], topic), []).append(item)
        for group in topics.values():
            if len({self.normalized(item["text"]) for item in group}) > 1:
                for item in group:
                    item["status"] = "conflict"
        return {**state, "scope": self.scope, "entries": items}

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
                kind = payload.get("kind", "note")
                topic = payload.get("topic", "")
                if not isinstance(text, str) or not text.strip() or len(text) > 800 or private(text):
                    raise WorkerError("Memory requires safe project information of up to 800 characters.")
                if not isinstance(source, str) or len(source) > 180 or private(source) or SECRET_PATH.search(source):
                    raise WorkerError("Memory source may not identify a protected path.")
                if kind not in self.KINDS or not isinstance(topic, str) or len(topic) > 96 or private(topic):
                    raise WorkerError("Invalid memory category or topic.")
                if self.scope == "global" and (source != "user" or kind not in {"preference", "convention", "note"}):
                    raise WorkerError("Global memory accepts explicit user preferences and conventions, without project sources.")
                source_hash = self.fingerprint(source) if source != "user" else None
                if source != "user" and not source_hash:
                    raise WorkerError("Use an existing, safe project-relative source.")
                identity = safe_id(payload["id"]) if action == "edit" else uuid4().hex
                old = next((entry for entry in entries if entry["id"] == identity), None)
                if action == "edit" and old is None:
                    raise WorkerError("Memory entry not found.")
                duplicate = next((entry for entry in entries if entry["id"] != identity and
                                  entry.get("kind", "note") == kind and
                                  self.normalized(entry.get("topic", "")) == self.normalized(topic) and
                                  self.normalized(entry["text"]) == self.normalized(text)), None)
                entry = {"id": identity, "text": text.strip(), "source": source, "confidence": "user-confirmed",
                         "persistent": payload.get("persistent") is True, "updated": time.time(),
                         "created": old.get("created", old.get("updated", time.time())) if old else time.time(),
                         "kind": kind, "topic": topic.strip(), "verification": "user-confirmed", "source_hash": source_hash}
                if duplicate:
                    duplicate["persistent"] = duplicate.get("persistent") or entry["persistent"]
                    if old:
                        entries.remove(old)
                elif old is not None:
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
            return self.view()

    def relevant(self, objective):
        state = self.view()
        if not state["enabled"]:
            return []
        terms = set(re.findall(r"[\w.-]{3,}", objective.lower()))
        ranked = []
        for entry in state["entries"]:
            if entry["status"] != "current":
                continue
            match = len(terms.intersection(re.findall(r"[\w.-]{3,}", entry["text"].lower())))
            if match or entry.get("persistent"):
                ranked.append((match, entry.get("persistent", False), entry["updated"], entry))
        ranked.sort(key=lambda item: item[:3], reverse=True)
        return [{k: entry[k] for k in ("text", "source", "confidence", "kind")} for *_, entry in ranked[:4]]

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
            signs.update({"AGENTS.md": "Repository agent conventions file", ".editorconfig": "Editor conventions file",
                          "docs/architecture.md": "Architecture documentation file"})
            for name, category in signs.items():
                candidate = root / name
                key = hashlib.sha256(("manifest:" + name).encode()).hexdigest()[:24]
                mark = self.fingerprint(name)
                if mark and key not in by_id and len(by_id) < 120:
                    by_id[key] = {"id": key, "text": f"{category} was detected.", "source": name,
                                  "confidence": "observed-file", "verification": "observed-file",
                                  "kind": "architecture" if name.startswith("docs/") else
                                          "convention" if name in {"AGENTS.md", ".editorconfig"} else "stack",
                                  "source_hash": mark, "persistent": False, "updated": time.time(), "created": time.time()}
                    changed = True
            if changed:
                state["entries"] = list(by_id.values())
                save(self.path, state)

    def observe_task(self, state, plan):
        from relay_ai_studio.orchestrator import private, save

        if not self.get()["enabled"]:
            return
        checkpoint = state.get("supervisor_status")
        verified = checkpoint == "completed_verified"
        pending = checkpoint in {"partial", "blocked", "waiting_for_quota"}
        if not (verified or pending):
            return
        objective = state.get("task", "")[:300]
        if not objective or private(objective):
            return
        with ProjectLock(self.directory / "memory.lock"):
            saved = self.get()
            if not saved["enabled"]:
                return
            identity = "task-" + safe_id(state["id"])
            entries = [entry for entry in saved["entries"] if entry["id"] != identity]
            if len(entries) >= 120:
                return
            now = time.time()
            entries.append({"id": identity, "text": objective, "source": f"checkpoint:{state['id']}",
                            "kind": "completed-work" if verified else "pending-work", "topic": "",
                            "confidence": "observed" if verified else "checkpoint",
                            "verification": "test-evidence" if verified else "checkpoint",
                            "persistent": False, "created": now, "updated": now})
            save(self.path, {**saved, "entries": entries})


class Performance:
    """Local, consent-based aggregates. Keeps bounded daily counters and no prompt text."""

    def __init__(self, directory):
        self.directory = directory
        self.path = directory / "performance.json"

    def get(self):
        from relay_ai_studio.orchestrator import load

        return {"enabled": False, "days": {}, "feedback": {}, **(load(self.path, {}) or {})}

    def update(self, enabled=None, reset=False):
        from relay_ai_studio.orchestrator import save

        self.directory.mkdir(parents=True, exist_ok=True)
        with ProjectLock(self.directory / "performance.lock"):
            data = self.get()
            if enabled is not None:
                data["enabled"] = enabled is True
            if reset:
                data["days"] = {}
                data["feedback"] = {}
            save(self.path, data)
            return data

    def record(self, model, role, category, status, duration, verified=False, *, tests=(), corrections=0, tokens=None):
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
            bucket["test_passed"] = bucket.get("test_passed", 0) + sum(e.get("exit_code") == 0 for e in tests)
            bucket["test_failed"] = bucket.get("test_failed", 0) + sum(
                type(e.get("exit_code")) is int and e["exit_code"] != 0 for e in tests)
            bucket["corrections"] = bucket.get("corrections", 0) + max(0, min(corrections, 20))
            valid = {k: v for k, v in (tokens or {}).items()
                     if k in {"inputTokens", "cachedInputTokens", "outputTokens"} and type(v) is int and 0 <= v <= 10_000_000}
            if valid:
                sampled = bucket.setdefault("provider_last_samples", {"count": 0})
                sampled["count"] += 1
                for kind, count in valid.items():
                    sampled[kind] = sampled.get(kind, 0) + count
            data["days"] = dict(sorted(data["days"].items())[-30:])
            save(self.path, data)

    def feedback(self, task, model, rating):
        from relay_ai_studio.orchestrator import save

        task = safe_id(task)
        if rating not in {"helpful", "needs-work"}:
            raise WorkerError("Unknown model feedback rating.")
        with ProjectLock(self.directory / "performance.lock"):
            data = self.get()
            if not data["enabled"]:
                raise WorkerError("Enable local model statistics before providing feedback.")
            feedback = data["feedback"]
            feedback[task] = {"model": model.pin, "rating": rating, "timestamp": time.time()}
            data["feedback"] = dict(sorted(feedback.items(), key=lambda item: item[1]["timestamp"])[-240:])
            save(self.path, data)
            return data["feedback"][task]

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
                sample = observations.setdefault(pin, [0.0, 0.0, 0.0, 0])
                outcome = bucket["outcomes"]
                sample[0] += weight * bucket["verified"]
                sample[1] += weight * (outcome.get("failed", 0) + outcome.get("changes_requested", 0))
                sample[2] += weight * outcome.get("timeout", 0)
                sample[3] += outcome.get("completed", 0) + outcome.get("failed", 0) + outcome.get("changes_requested", 0)
        result = {}
        for pin, (verified, failures, timeouts, quality_samples) in observations.items():
            if seen[pin] < 5:
                continue
            operator = [f for f in data["feedback"].values() if f["model"] == pin and
                        time.time() - f["timestamp"] <= 30 * 86400]
            result[pin] = {"samples": seen[pin], "quality_samples": quality_samples,
                           "confidence": "cold-start" if quality_samples < 5 else "medium" if quality_samples < 15 else "higher",
                           "weighted_verified": round(verified, 2), "weighted_failed_or_review": round(failures, 2),
                           "weighted_timeouts": round(timeouts, 2),
                           "helpful_feedback": sum(f["rating"] == "helpful" for f in operator),
                           "needs_work_feedback": sum(f["rating"] == "needs-work" for f in operator)}
        return result

    def analytics(self):
        data = self.get()
        rows = {}
        for series in data["days"].values():
            for key, item in series.items():
                pin, role, category = key.split("|", 2)
                provider, model, effort = pin.split(":")
                row = rows.setdefault(key, {"provider": provider, "model": model, "effort": effort, "role": role,
                                           "category": category, "outcomes": {}, "samples": 0, "seconds": 0,
                                           "verified": 0, "test_passed": 0, "test_failed": 0, "corrections": 0,
                                           "provider_last_samples": {}})
                row["samples"] += item["count"]
                for field in ("seconds", "verified", "test_passed", "test_failed", "corrections"):
                    row[field] += item.get(field, 0)
                for key2, count in item["outcomes"].items():
                    row["outcomes"][key2] = row["outcomes"].get(key2, 0) + count
                for key2, count in item.get("provider_last_samples", {}).items():
                    target = row["provider_last_samples"]
                    target[key2] = target.get(key2, 0) + count
        for row in rows.values():
            quality = sum(row["outcomes"].get(key, 0) for key in ("completed", "failed", "changes_requested"))
            row["verified_completion_rate"] = round(row["verified"] / quality, 4) if quality else None
            row["average_seconds"] = round(row["seconds"] / row["samples"], 2)
        return {"enabled": data["enabled"], "rows": sorted(rows.values(), key=lambda row: -row["samples"])[:120],
                "feedback": data["feedback"]}
