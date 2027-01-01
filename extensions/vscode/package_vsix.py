"""Package the compiled VS Code / Antigravity IDE extension into a standards-compliant .vsix archive."""
import json
import os
from pathlib import Path
import zipfile

EXT_ROOT = Path(__file__).resolve().parent
REPO_UI = EXT_ROOT.parent.parent / "src" / "relay_ai_studio" / "studio_ui"
SHARED_UI = Path(os.environ.get("RELAY_STUDIO_UI_DIR") or REPO_UI)
VERSION = json.loads((EXT_ROOT / "package.json").read_text(encoding="utf-8"))["version"]
OUT_VSIX = EXT_ROOT / f"relay-ai-studio-{VERSION}.vsix"

CONTENT_TYPES = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension=".json" ContentType="application/json"/>
  <Default Extension=".js" ContentType="application/javascript"/>
  <Default Extension=".map" ContentType="application/json"/>
  <Default Extension=".css" ContentType="text/css"/>
  <Default Extension=".html" ContentType="text/html"/>
  <Default Extension=".svg" ContentType="image/svg+xml"/>
  <Default Extension=".md" ContentType="text/markdown"/>
  <Default Extension=".vsixmanifest" ContentType="text/xml"/>
</Types>
"""

VSIX_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011" xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  <Metadata>
    <Identity Language="en-US" Id="relay-ai-studio" Version="{version}" Publisher="relay-ai"/>
    <DisplayName>Relay AI Studio</DisplayName>
    <Description xml:space="preserve">Local multi-provider AI development studio and orchestrator for Codex and Antigravity.</Description>
    <Tags>ai,orchestrator,relay,codex,antigravity,acp</Tags>
    <Categories>Other</Categories>
    <GalleryFlags>Public</GalleryFlags>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code"/>
  </Installation>
  <Dependencies/>
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
  </Assets>
</PackageManifest>
"""


def main():
    include_files = [
        EXT_ROOT / "package.json",
        *(EXT_ROOT / "out").rglob("*"),
        EXT_ROOT / "media" / "relay-icon.svg",
    ]
    with zipfile.ZipFile(OUT_VSIX, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("extension.vsixmanifest", VSIX_MANIFEST.format(version=VERSION))
        for path in include_files:
            if path.is_file():
                rel = path.relative_to(EXT_ROOT).as_posix()
                zf.write(path, f"extension/{rel}")
        for name in ("index.html", "app.js", "styles.css"):
            zf.write(SHARED_UI / name, f"extension/media/studio_ui/{name}")
    print(f"Packaged VSIX: {OUT_VSIX} ({OUT_VSIX.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
