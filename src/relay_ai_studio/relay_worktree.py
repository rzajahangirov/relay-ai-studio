"""Detached Relay-owned worktrees and compare-before-write integration."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
from uuid import uuid4

from relay_ai_studio.processes import WorkerError


MAX_BYTES = 32 * 1024 * 1024
IDENTIFIER = re.compile(r"^[a-f0-9]{32}$")


class IsolationUnavailable(WorkerError):
    pass


def regular(root, relative):
    from relay_ai_studio.orchestrator import SECRET_PATH

    rel = Path(relative)
    target = root / rel
    if rel.is_absolute() or rel.drive or not rel.parts or ".." in rel.parts or SECRET_PATH.search(relative):
        raise WorkerError("Isolated write includes a restricted path.")
    if not target.resolve().is_relative_to(root) or any(
            p.is_symlink() or getattr(p, "is_junction", lambda: False)()
            for p in (target, *target.parents) if p.is_relative_to(root)):
        raise WorkerError("Isolated write references a link or external path.")
    if target.exists() and (not target.is_file() or target.stat().st_nlink > 1):
        raise WorkerError("Isolated writes require regular, non-linked files.")
    return target


def content(path):
    if not path.is_file():
        return None
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise WorkerError("Isolated file exceeds the integration size limit.")
    return data


def digest(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def replace(path, data, mode=None):
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".relay-", delete=False) as output:
        pending = Path(output.name)
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
    try:
        if mode is not None:
            os.chmod(pending, mode)
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


@dataclass(frozen=True)
class Checkout:
    owner: str
    root: Path
    path: Path
    ledger: Path


class IsolatedWrites:
    def __init__(self, root, directory, task_id):
        from relay_ai_studio.relay_state import safe_id

        self.root = root.resolve()
        self.area = (directory / "worktrees" / safe_id(task_id)).resolve()
        if not self.area.is_relative_to(directory.resolve()) or self.area.is_relative_to(self.root):
            raise IsolationUnavailable("Relay cannot place isolated worktrees outside the main workspace.")

    def git(self, cwd, arguments):
        from relay_ai_studio.orchestrator import git

        hooks = self.area / "empty-hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        if hooks.is_symlink() or any(hooks.iterdir()):
            raise IsolationUnavailable("Relay's isolated Git hook directory is not empty.")
        return git(cwd, ["-c", f"core.hooksPath={hooks}", "-c", "core.fsmonitor=false",
                         "-c", "submodule.recurse=false", *arguments], seconds=45)

    def available(self, baseline, changed, permission, working_directory=None):
        if permission == "custom":
            raise IsolationUnavailable("Custom absolute deny paths cannot safely be translated to a detached worktree.")
        if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", str(baseline.get("head"))):
            raise IsolationUnavailable("A committed Git baseline is required for isolated writes.")
        if "protected" in changed.values():
            raise IsolationUnavailable("The workspace includes changes to a protected file.")
        working = working_directory or self.root
        relative_policies = (".codex/config.toml", ".codex/hooks.json", ".gemini/settings.json",
                             ".gemini/antigravity-cli/settings.json", ".agents/hooks.json", ".agents/agents.json",
                             ".antigravity/settings.json", ".agy/settings.json")
        for directory in (working, *working.parents):
            if directory == Path.home():
                break
            if any((directory / policy).is_file() for policy in relative_policies):
                raise IsolationUnavailable("Local provider rules must remain active in the original workspace.")
        if (self.root / ".gitmodules").exists():
            raise IsolationUnavailable("This repository has submodules and cannot be safely mirrored by Relay.")
        rc, _ = self.git(self.root, ["diff", "--cached", "--quiet"])
        if rc:
            raise IsolationUnavailable("A staged baseline cannot be reproduced without changing a worker's index.")
        code, config = self.git(self.root, ["config", "--get-regexp", r"^filter\..*\.(smudge|process|clean|required)$"])
        if code not in (0, 1):
            raise IsolationUnavailable("Git filter configuration could not be verified.")
        if config:
            rc, names = self.git(self.root, ["ls-files", "--", ".gitattributes", ":(glob)**/.gitattributes"])
            if rc or names.strip() or (self.root / ".gitattributes").exists():
                raise IsolationUnavailable("Checkout filters require the primary workspace for this repository.")

    def record(self, job, **fields):
        from relay_ai_studio.orchestrator import load, save

        current = load(job.ledger, {}) or {}
        current.update(fields)
        save(job.ledger, current)
        return current

    def prepare(self, node, baseline, changed):
        owner = uuid4().hex
        directory = self.area / owner
        directory.mkdir(parents=True)
        job = Checkout(owner, self.root, directory / "tree", directory / "worktree.json")
        self.record(job, owner=owner, node=node["id"], head=baseline["head"], index=baseline.get("index"),
                    root=str(self.root), status="preparing", baseline_changes=changed)
        code, _ = self.git(self.root, ["worktree", "add", "--detach", str(job.path), baseline["head"]])
        if code:
            self.record(job, status="setup_failed")
            raise IsolationUnavailable("Git could not create a detached worktree. Relay retained the setup record.")
        try:
            for name in changed:
                source = regular(self.root, name)
                data = content(source)
                if changed[name] != ("missing" if data is None else digest(data)):
                    raise WorkerError("Primary workspace changed while the baseline was being copied.")
                destination = regular(job.path, name)
                replace(destination, data, stat.S_IMODE(source.stat().st_mode) if data is not None else None)
            owned = {name: digest(content(regular(job.path, name))) for name in node["file_ownership"]}
            self.record(job, status="prepared", owned_before=owned)
            return job
        except (OSError, WorkerError):
            self.record(job, status="baseline_conflict")
            raise

    def load_job(self, owner):
        from relay_ai_studio.orchestrator import load

        if not isinstance(owner, str) or not IDENTIFIER.fullmatch(owner):
            raise WorkerError("Invalid isolated worker identifier.")
        directory = self.area / owner
        if directory.is_symlink() or not directory.resolve().is_relative_to(self.area):
            raise WorkerError("Isolated worktree ownership check failed.")
        job = Checkout(owner, self.root, directory / "tree", directory / "worktree.json")
        state = load(job.ledger, None)
        if not state or state.get("owner") != owner or state.get("root") != str(self.root):
            raise WorkerError("Isolated worktree ownership check failed.")
        if job.path.is_symlink() or not job.path.resolve().is_relative_to(directory):
            raise WorkerError("Isolated worktree path does not match its owner.")
        return job, state

    def changes(self, job, node, original, changed):
        from relay_ai_studio.orchestrator import git_state

        pinned = git_state(job.path)
        ledger = self.record(job)
        if pinned["head"] != ledger["head"] or pinned["index"] != ledger["index"]:
            raise WorkerError("An isolated worker changed Git HEAD or the Git index.")
        names = original.keys() | changed.keys()
        delta = sorted(name for name in names if original.get(name) != changed.get(name))
        owned = {os.path.normcase(name) for name in node["file_ownership"]}
        if not delta or any(os.path.normcase(name) not in owned or changed.get(name) == "protected" for name in delta):
            raise WorkerError("Isolated output has no owned edit or contains undeclared changes.")
        # File deletion is a separate Relay safety operation.
        if any(not regular(job.path, name).is_file() for name in delta):
            raise WorkerError("An isolated worker attempted a file deletion. Review the retained output.")
        code, _ = self.git(job.path, ["diff", "--check", "--no-ext-diff", "--no-textconv"])
        if code:
            raise WorkerError("Isolated Git diff check failed.")
        return delta

    def stage_patch(self, job, paths, changed):
        """Save validated bytes and the exact primary comparison point before integration."""
        entries = []
        total = 0
        _, ledger = self.load_job(job.owner)
        for index, name in enumerate(paths):
            before = content(regular(self.root, name))
            after = content(regular(job.path, name))
            key = next((p for p in ledger["owned_before"] if os.path.normcase(p) == os.path.normcase(name)), None)
            if key is None or digest(before) != ledger["owned_before"][key]:
                raise WorkerError("Primary file differs from the worker's original baseline.")
            total += len(before or b"") + len(after or b"")
            if total > MAX_BYTES:
                raise WorkerError("Isolated patch exceeds the aggregate integration size limit.")
            payload = job.ledger.parent / f"patch-{index}.bin"
            replace(payload, after)
            if before is not None:
                replace(job.ledger.parent / f"before-{index}.bin", before)
            entries.append({"path": name, "before": digest(before), "after": digest(after), "git_change": name in changed})
        self.record(job, status="patch_ready", files=entries)
        return entries

    def integrate(self, job, snapshot):
        from relay_ai_studio.orchestrator import git_state

        _, ledger = self.load_job(job.owner)
        if ledger["status"] not in {"patch_ready", "integrating"}:
            raise WorkerError("No valid isolated patch is available for integration.")
        current = git_state(self.root)
        if any(current[key] != ledger[key] for key in ("head", "index")):
            raise WorkerError("Primary Git state changed before integration.")
        before = snapshot()
        actions = []
        for index, entry in enumerate(ledger["files"]):
            path = regular(self.root, entry["path"])
            original = content(path)
            actual = digest(original)
            incoming = content(job.ledger.parent / f"patch-{index}.bin")
            if incoming is None or digest(incoming) != entry["after"]:
                raise WorkerError("Retained isolated patch failed its integrity check.")
            if actual != entry["before"] and (ledger["status"] != "integrating" or actual != entry["after"]):
                raise WorkerError("Primary file changed before integration. Isolated output was retained.")
            mode = stat.S_IMODE(path.stat().st_mode) if original is not None else None
            actions.append((path, original, incoming, mode))
        self.record(job, status="integrating")
        written = []
        try:
            for path, original, incoming, mode in actions:
                if content(path) != original:
                    raise WorkerError("Primary file changed while applying the isolated patch.")
                if original != incoming:
                    replace(path, incoming, mode)
                    written.append((path, original, incoming, mode))
            expected = dict(before)
            for entry in ledger["files"]:
                if entry["git_change"]:
                    expected[entry["path"]] = entry["after"]
                else:
                    expected.pop(entry["path"], None)
            if snapshot() != expected:
                raise WorkerError("Primary workspace changed unexpectedly during integration.")
            code, _ = self.git(self.root, ["diff", "--check", "--no-ext-diff", "--no-textconv"])
            if code:
                raise WorkerError("Integrated Git diff check failed.")
        except (OSError, WorkerError):
            for path, original, incoming, mode in reversed(written):
                try:
                    if content(path) == incoming:
                        replace(path, original, mode)
                except (OSError, WorkerError):
                    continue
            self.record(job, status="conflict")
            raise
        self.record(job, status="integrated")
        return [entry["path"] for entry in ledger["files"]]

    def cleanup(self, job):
        from relay_ai_studio.orchestrator import git_state
        from relay_ai_studio.supervisor import workspace_files

        _, ledger = self.load_job(job.owner)
        if ledger["status"] != "integrated":
            return False
        code, listing = self.git(self.root, ["worktree", "list", "--porcelain", "-z"])
        registered = {Path(os.fsdecode(field[9:])).resolve() for field in listing.split(b"\0")
                      if field.startswith(b"worktree ")}
        if code or job.path.resolve() not in registered:
            return False
        current = git_state(job.path)
        expected = dict(ledger["baseline_changes"])
        for entry in ledger["files"]:
            if entry["git_change"]:
                expected[entry["path"]] = entry["after"]
            else:
                expected.pop(entry["path"], None)
        if any(current[key] != ledger[key] for key in ("head", "index")) or workspace_files(job.path) != expected:
            self.record(job, cleanup_reason="Worktree changed after patch collection.")
            return False
        code, ignored = self.git(job.path, ["ls-files", "--others", "--ignored", "--exclude-standard", "-z"])
        if code or ignored:
            self.record(job, cleanup_reason="Worktree contains ignored files or Git could not verify its contents.")
            return False
        code, _ = self.git(self.root, ["worktree", "remove", "--force", str(job.path)])
        if not code:
            self.record(job, cleaned=True)
        return code == 0
