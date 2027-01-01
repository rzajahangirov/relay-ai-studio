"""Install or restore known Relay source files without touching login data or the launcher."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from datetime import datetime

from relay_ai_studio.processes import ProjectLock


FILES = (
    "orchestrator.py", "providers.py", "live_workers.py", "studio_core.py", "acp_server.py",
    "supervisor.py", "relay_state.py", "relay_worktree.py", "relay_cli.py",
    "studio_ui/index.html", "studio_ui/styles.css", "studio_ui/app.js",
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def replace(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        pending = Path(stream.name)
        with source.open("rb") as src:
            shutil.copyfileobj(src, stream)
    try:
        os.replace(pending, target)
    finally:
        pending.unlink(missing_ok=True)


def idle(install):
    stack = ExitStack()
    try:
        for directory in sorted((install / "runtime" / "projects").glob("*")):
            if directory.is_dir() and (directory / "task.lock").exists():
                stack.enter_context(ProjectLock(directory / "task.lock"))
        return stack
    except BaseException:
        stack.close()
        raise


def backup(install, destination):
    destination.mkdir(parents=True, exist_ok=False)
    manifest = {}
    for entry in FILES:
        source = install / entry
        if source.is_file():
            target = destination / "source" / entry
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            manifest[entry] = digest(target)
        else:
            manifest[entry] = None
    if (install / "config.json").is_file():
        shutil.copy2(install / "config.json", destination / "config.json")
    if (install / "runtime").is_dir():
        def ignore(directory, names):
            return {name for name in names if name.endswith((".lock", ".tmp", ".stop"))}
        shutil.copytree(install / "runtime", destination / "runtime", ignore=ignore)
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def restore_source(install, snapshot):
    manifest = json.loads((snapshot / "manifest.json").read_text(encoding="utf-8"))
    if set(manifest) != set(FILES):
        raise ValueError("Backup manifest does not match the Relay release file set.")
    for name, expected in manifest.items():
        if expected and digest(snapshot / "source" / name) != expected:
            raise ValueError(f"Backup file checksum mismatch: {name}")
    for name, expected in manifest.items():
        if expected:
            replace(snapshot / "source" / name, install / name)
        else:
            (install / name).unlink(missing_ok=True)


def deploy(install, staged, destination):
    if not all((staged / name).is_file() for name in FILES):
        raise ValueError("Staged release is incomplete.")
    with idle(install):
        backup(install, destination)
        try:
            for name in FILES:
                replace(staged / name, install / name)
            if any(digest(staged / name) != digest(install / name) for name in FILES):
                raise RuntimeError("Release asset verification failed.")
        except BaseException:
            restore_source(install, destination)
            raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "restore"))
    parser.add_argument("install_root", type=Path)
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    install = args.install_root.resolve(strict=True)
    expected = (Path(os.environ["LOCALAPPDATA"]) / "Relay AI").resolve()
    if install != expected:
        raise ValueError("Specify the registered %LOCALAPPDATA%/RelayAIStudio installation.")
    snapshot = args.snapshot.resolve()
    if snapshot.is_relative_to(install):
        raise ValueError("Keep the backup outside the live installation.")
    if args.action == "install":
        deploy(install, Path(__file__).resolve().parent, snapshot)
    else:
        with idle(install):
            restore_source(install, snapshot)
    print(f"Relay source {args.action} verified at {datetime.now().isoformat(timespec='seconds')}.")


if __name__ == "__main__":
    main()
