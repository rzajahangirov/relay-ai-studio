"""Compile Kotlin against a local IntelliJ IDEA installation and package the Relay AI Studio plugin ZIP."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

PLUGIN_ROOT = Path(__file__).resolve().parent
REPO_UI = PLUGIN_ROOT.parent.parent / "src" / "relay_ai_studio" / "studio_ui"
SHARED_UI = Path(os.environ.get("RELAY_STUDIO_UI_DIR") or REPO_UI)
BUILD_DIR = PLUGIN_ROOT / "build"
DIST_DIR = PLUGIN_ROOT / "dist"
DESCRIPTOR = PLUGIN_ROOT / "src" / "main" / "resources" / "META-INF" / "plugin.xml"
VERSION = ET.parse(DESCRIPTOR).getroot().findtext("version")
JAR_PATH = DIST_DIR / f"relay-ai-studio-{VERSION}.jar"
ZIP_PATH = DIST_DIR / f"relay-ai-studio-intellij-{VERSION}.zip"


def discover_idea_home() -> Path:
    env_home = os.environ.get("IDEA_HOME")
    if env_home and Path(env_home).is_dir():
        return Path(env_home)
    roots = [Path(r"C:\Program Files\JetBrains"), Path("/Applications"), Path("/opt")]
    for root in roots:
        if not root.is_dir():
            continue
        for candidate in sorted(root.glob("IntelliJ IDEA*"), reverse=True):
            if (candidate / "lib").is_dir():
                return candidate
    raise SystemExit("Set IDEA_HOME to your local IntelliJ IDEA installation directory.")


def discover_java_exe(idea_home: Path) -> Path:
    java_home = os.environ.get("JAVA_HOME")
    exe_name = "java.exe" if os.name == "nt" else "java"
    if java_home and (Path(java_home) / "bin" / exe_name).is_file():
        return Path(java_home) / "bin" / exe_name
    jbr = idea_home / "jbr" / "bin" / exe_name
    if jbr.is_file():
        return jbr
    found = shutil.which("java")
    if found:
        return Path(found)
    raise SystemExit("JDK 21 or IntelliJ JBR not found. Set JAVA_HOME.")


def build(staging: Path) -> None:
    idea_home = discover_idea_home()
    java_exe = discover_java_exe(idea_home)
    classes = staging / "classes"
    classes.mkdir()
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    lib_dir = idea_home / "lib"
    jars = sorted(p.as_posix() for p in lib_dir.glob("*.jar"))
    jbr_lib = idea_home / "jbr" / "lib"
    if jbr_lib.is_dir():
        jars.extend(p.as_posix() for p in jbr_lib.glob("*.jar"))
    sep = ";" if os.name == "nt" else ":"
    classpath = sep.join(jars)

    kt_files = sorted(p.as_posix() for p in (PLUGIN_ROOT / "src" / "main" / "kotlin").rglob("*.kt"))
    argfile = staging / "kotlinc.args"
    args_content = [
        "-jvm-target", "21",
        "-classpath", f'"{classpath}"',
        "-d", f'"{classes.as_posix()}"',
        *[f'"{f}"' for f in kt_files],
    ]
    argfile.write_text("\n".join(args_content) + "\n", encoding="utf-8")

    kotlinc_lib = idea_home / "plugins" / "Kotlin" / "kotlinc" / "lib"
    compiler_cp = sep.join(str(p) for p in kotlinc_lib.glob("*.jar"))
    cmd = [
        str(java_exe),
        "-Xmx1024m",
        "-cp", compiler_cp,
        "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler",
        f"@{argfile}",
    ]
    print(f"Compiling Kotlin sources using {idea_home.name}...")
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.stdout:
        print(res.stdout)
    if res.stderr:
        print(res.stderr)
    if res.returncode != 0:
        raise SystemExit(f"kotlinc failed with code {res.returncode}")

    res_dir = PLUGIN_ROOT / "src" / "main" / "resources"
    with zipfile.ZipFile(JAR_PATH, "w", compression=zipfile.ZIP_DEFLATED) as jf:
        for f in classes.rglob("*"):
            if f.is_file():
                jf.write(f, f.relative_to(classes).as_posix())
        for f in res_dir.rglob("*"):
            if f.is_file():
                jf.write(f, f.relative_to(res_dir).as_posix())
        if SHARED_UI.is_dir():
            for f in SHARED_UI.rglob("*"):
                if f.is_file():
                    jf.write(f, "studio_ui/" + f.relative_to(SHARED_UI).as_posix())

    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(JAR_PATH, f"relay-ai-studio/lib/{JAR_PATH.name}")

    print(f"Built plugin JAR: {JAR_PATH} ({JAR_PATH.stat().st_size} bytes)")
    print(f"Built plugin ZIP: {ZIP_PATH} ({ZIP_PATH.stat().st_size} bytes)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.parse_args()
    BUILD_DIR.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="relay-build-", dir=BUILD_DIR) as temp:
        build(Path(temp))
