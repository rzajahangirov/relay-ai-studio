"""Exercise the shared panel in Chromium and capture fixture-based release screenshots."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile
from zipfile import ZipFile

REPO_ROOT = Path(__file__).resolve().parents[2]
SHARED_UI = Path(os.environ.get("RELAY_STUDIO_UI_DIR") or REPO_ROOT / "src" / "relay_ai_studio" / "studio_ui")
FIXTURE = r"""
const queries = new URLSearchParams(location.search);
const fileName = "relay-demo";
const helium = {provider: "agy", group: "agy-gemini", family: "gemini-helium",
  efforts: {low: "gemini-helium-low", medium: "gemini-helium-medium"}};
const windowSample = (remaining, reset, status = "CURRENT") => ({
  remaining, used: 100 - remaining, status, reset, expires_epoch: Date.now() / 1000 + 300,
});
const catalog = {
  models: [{provider: "agy", group: "agy-gemini", slug: "gemini-helium-low", efforts: ["low"]},
    {provider: "agy", group: "agy-gemini", slug: "gemini-helium-medium", efforts: ["medium"]}],
  model_families: [helium], effort_order: ["low", "medium"], weekly_reserve_percent: 15,
  quotas: {
    codex: {"5h": windowSample(73, "01 Jan 2027, 19:30 AZT"), weekly: windowSample(64, "04 Jan 2027, 09:00 AZT")},
    "agy-gemini": {"5h": windowSample(47, "01 Jan 2027, 20:15 AZT"), weekly: windowSample(80, "04 Jan 2027, 09:00 AZT")},
    "agy-claude": {"5h": windowSample(35, "01 Jan 2027, 14:00 AZT", "STALE")},
  },
  usage: Object.fromEntries(["codex", "agy-gemini", "agy-claude"].map((key) => [key, {
    revision: 1, last_updated: key === "agy-claude" ? "01 Jan 2027, 12:05 AZT" : "01 Jan 2027, 17:05 AZT",
  }])),
};
let session = {id: "example", title: "Add preview tests", provider_scope: "agy-gemini",
  model: "agy:gemini-helium-low:low", reasoning: "low", permission_mode: "ask",
  messages: [
    {role: "user", text: "Add a regression test for the preview panel when the workspace is empty."},
    {role: "assistant", text: "The preview now shows an empty state before any files are selected.\n\n**Verified**\n- The empty workspace shows the guidance message.\n- Adding a file opens the preview.",
     checks: ["2 focused tests passed"], tool_calls: [{kind: "test", text: "2 passed"}]},
  ]};
const permissions = [
  {id: "read-only", name: "Read-only", description: "Inspect files and answer questions."},
  {id: "workspace", name: "Workspace Access", description: "Edit within the project sandbox."},
  {id: "ask", name: "Ask for Approval", description: "Ask before the workspace editing stage."},
  {id: "full-access", name: "Full Access", requires_confirmation: true, session_only: true,
    description: "Codex workspace sandbox without extra prompts.",
    unavailable_agy: "Antigravity Gemini/Claude cannot use Relay Full Access."},
];
const sent = [];
window.__rzaPreviewBridge = (packet) => {
  if (packet.kind !== "rpc") return;
  sent.push(packet);
  let result = {};
  switch (packet.method) {
    case "studio/initialize":
      result = {project_root: "C:/" + fileName, session, sessions: [], catalog,
        permission_modes: permissions, slash_commands: [{name: "help", description: "Display help"}],
        settings: {studio: {theme: queries.get("theme") || "dark"}}}; break;
    case "studio/catalog": result = catalog; break;
    case "studio/diff/get": result = {is_git: true, files: [], summary: "Working tree clean"}; break;
    case "studio/worker/list": result = {workers: []}; break;
    case "studio/session/list": result = {sessions: [session]}; break;
    case "studio/session/get": result = {session}; break;
    case "studio/session/new": result = {session: {...session, id: "other", messages: []}, sessions: [session]}; break;
    case "studio/session/draft": result = {draft_revision: (packet.params.draft_revision || 0) + 1}; break;
    case "studio/task/list": result = {tasks: []}; break;
    case "studio/memory/get": result = {enabled: false, entries: []}; break;
    case "studio/performance/get": result = {enabled: true, rows: [{provider: "codex", model: "fixture",
      effort: "medium", role: "Reviewer", category: "review", samples: 5, verified_completion_rate: 0.8,
      average_seconds: 12, test_passed: 4, test_failed: 1, corrections: 1}]}; break;
    case "studio/session/config": {
      const {reasoning, ...rest} = packet.params.updates;
      session = {...session, ...rest, reasoning, effort_auto: reasoning === null,
        model: Object.hasOwn(rest, "model") ? rest.model :
          reasoning === "medium" ? "agy:gemini-helium-medium:medium" : session.model};
      result = {session}; break;
    }
    case "studio/attachment/add": {
      const a = packet.params.attachment;
      result = {attachment: {name: a.name, size: 3, kind: "file", mime_type: a.mime_type}}; break;
    }
    case "studio/prompt": result = {local: true, message: "Fixture response"}; break;
  }
  queueMicrotask(() => window.__rzaReceiveHostMessage({kind: "rpcResult", id: packet.id, result}));
};
const byId = (id) => document.getElementById(id);
const waitUntil = async (condition) => {
  for (let i = 0; i < 50; i++) {
    if (condition()) return;
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  throw new Error("Timed out waiting for " + condition);
};
const check = (condition, detail) => { if (!condition) throw new Error(detail); };
const choose = (forId) => document.querySelector('[data-choice-for="' + forId + '"]');
async function exercise() {
  await waitUntil(() => byId("projectLabel").textContent.endsWith(fileName));
  if (queries.get("view") === "usage") {
    document.querySelector('[data-tab="usage"]').click();
    await waitUntil(() => byId("pane-usage").classList.contains("active") && byId("btnRefreshUsage"));
  }
  if (!queries.has("test")) return;

  choose("reasoningSelect").click();
  const dialog = byId("choiceDialog");
  check(dialog.open, "Effort picker did not open");
  const rect = dialog.getBoundingClientRect();
  check(rect.left >= 0 && rect.right <= innerWidth && rect.top >= 0 && rect.bottom <= innerHeight,
    "Picker clipped by panel bounds");
  const option = (value) => dialog.querySelector('[data-choice-value="' + value + '"]');
  check(option("medium") && !option("xhigh"), "Picker must contain only the verified family options");
  check(document.activeElement === option("low"), "Initial focus did not follow the selected effort");
  document.activeElement.dispatchEvent(new KeyboardEvent("keydown", {key: "ArrowDown", bubbles: true}));
  check(document.activeElement === option("medium"), "Arrow key did not move within the picker");
  option("medium").click();
  await waitUntil(() => choose("reasoningSelect").innerText.includes("Medium"));
  choose("reasoningSelect").click();
  option("").click();
  await waitUntil(() => choose("reasoningSelect").innerText.includes("Auto"));
  check(sent.some((packet) => packet.params.updates?.reasoning === null), "Auto did not clear reasoning");
  choose("permSelect").click();
  check(option("full-access").disabled, "Full Access must be unavailable");
  check(option("full-access").innerText.includes("Antigravity Gemini/Claude"), "Antigravity limit is missing");
  byId("choiceClose").click();
  await waitUntil(() => document.activeElement === choose("permSelect"));
  choose("modelSelect").click();
  option("scope:codex").click();
  await waitUntil(() => choose("modelSelect").innerText.includes("Codex only"));
  choose("permSelect").click();
  check(!option("full-access").disabled, "Full Access must be available for Codex");
  option("full-access").click();
  check(document.activeElement === byId("cancelFullAccess"), "Consent should focus Cancel");
  byId("cancelFullAccess").click();
  check(!sent.some((packet) => packet.params.updates?.permission_mode === "full-access"), "Cancelling saved Full Access");
  await waitUntil(() => document.activeElement === choose("permSelect"));
  choose("permSelect").click();
  option("full-access").click();
  byId("confirmFullAccess").click();
  await waitUntil(() => choose("permSelect").innerText.includes("Full Access"));
  check(sent.some((packet) => packet.params.updates?.confirm_full_access === true), "Explicit consent was not sent");
  check(byId("permissionState").innerText.includes("no active worker"), "Idle mode was presented as effective");

  const input = byId("promptInput");
  input.value = "First line\nSecond line";
  const multiline = new KeyboardEvent("keydown", {key: "Enter", shiftKey: true, bubbles: true, cancelable: true});
  check(input.dispatchEvent(multiline), "Shift+Enter was intercepted");
  const screenshot = new DataTransfer();
  screenshot.items.add(new File([new Uint8Array([137, 80, 78, 71])], "screenshot.png", {type: "image/png"}));
  input.dispatchEvent(new ClipboardEvent("paste", {clipboardData: screenshot, bubbles: true, cancelable: true}));
  const drop = new DataTransfer();
  drop.items.add(new File(["demo"], "fixture.txt", {type: "text/plain"}));
  byId("composerWrap").dispatchEvent(new DragEvent("drop", {dataTransfer: drop, bubbles: true, cancelable: true}));
  await waitUntil(() => byId("attachmentChips").innerText.includes("fixture.txt") &&
    byId("attachmentChips").innerText.includes("screenshot.png"));
  byId("btnSend").click();
  const prompt = sent.find((packet) => packet.method === "studio/prompt")?.params;
  check(prompt?.text === "First line\nSecond line" && prompt.attachments.length === 2,
    "Prompt did not preserve multiline and both attachments");
  window.__rzaReceiveHostMessage({kind: "event", event: {type: "worker_update", event: "worker-permission",
    session_id: "example", worker: {provider: "codex", slug: "gpt-6-luna", effort: "low", role: "Developer",
      permission: {status: "active", label: "Full Access · workspace sandbox"}}}});
  check(byId("permissionState").innerText.includes("Full Access · workspace sandbox"), "Confirmed effective mode is missing");
  byId("btnNewSession").click();
  check(!sent.some((packet) => packet.method === "studio/session/new"), "Conversation switched during active work");
  window.__rzaReceiveHostMessage({kind: "event", event: {type: "turn_complete", session_id: "example", local_command: true}});
  await waitUntil(() => byId("btnSend").textContent === "Send");
  input.value = "A separate draft";
  byId("btnNewSession").click();
  await waitUntil(() => byId("chatMessages").innerText.includes("Start a conversation"));
  check(!input.value && !byId("attachmentChips").innerText, "The new conversation inherited the previous draft");
  byId("btnHistory").click();
  await waitUntil(() => document.querySelector('[data-open-sess="example"]'));
  document.querySelector('[data-open-sess="example"]').click();
  await waitUntil(() => input.value === "A separate draft");
  document.querySelector('[data-tab="usage"]').click();
  await waitUntil(() => byId("btnRefreshUsage") && !byId("btnRefreshUsage").disabled);
  const lastRequests = sent.filter((packet) => packet.method === "studio/catalog").length;
  byId("btnRefreshUsage").click();
  await waitUntil(() => sent.filter((packet) => packet.method === "studio/catalog").length > lastRequests);
  check(byId("usageContainer").innerText.includes("STALE") && byId("usageContainer").innerText.includes("Last Updated"),
    "Usage freshness or timestamp missing");
  if (byId("modeSupervisor")) {
    document.querySelector('[data-tab="chat"]').click();
    check(byId("modeStandard").getAttribute("aria-pressed") === "true", "Standard must remain the default");
    byId("modeSupervisor").click();
    await waitUntil(() => byId("modeSupervisor").getAttribute("aria-pressed") === "true");
    choose("modelSelect").click();
    option("model:agy:gemini-helium").click();
    await waitUntil(() => choose("modelSelect").innerText.includes("gemini-helium"));
    check(sent.some(packet => packet.params.updates?.supervisor?.model === "agy:gemini-helium-medium:medium"),
      "Supervisor must persist its independent discovered model and effort");
    byId("optimizationProfile").value = "quality";
    byId("optimizationProfile").dispatchEvent(new Event("change"));
    await waitUntil(() => sent.some(packet => packet.params.updates?.supervisor?.profile === "quality"));
    check(document.documentElement.scrollWidth <= innerWidth, "Supervisor UI overflows this sidebar");
    document.querySelector('[data-tab="settings"]').click();
    await waitUntil(() => byId("crossProvider"));
    byId("crossProvider").checked = true;
    byId("saveSupervisorSettings").click();
    await waitUntil(() => byId("confirmDialog").open);
    byId("confirmDialog").close("cancel");
    check(!sent.some(packet => packet.params.updates?.allow_cross_provider), "Consent was saved without confirmation");
    if (byId("accountSettings")) {
      byId("nativeResume").checked = true;
      byId("crossProvider").checked = false;
      byId("saveSupervisorSettings").click();
      await waitUntil(() => sent.some(packet => packet.params.updates?.supervisor?.native_resume === true));
      await waitUntil(() => byId("memoryScope") && byId("refreshAccounts") && !byId("refreshAccounts").disabled);
      byId("memoryDisclosure").open = true;
      byId("memoryScope").value = "global";
      byId("memoryScope").dispatchEvent(new Event("change"));
      await waitUntil(() => !byId("memorySource"));
      byId("memoryText").value = "Prefer focused tests";
      byId("addMemory").click();
      await waitUntil(() => sent.some(packet => packet.method === "studio/memory/update" && packet.params.scope === "global"));
      await waitUntil(() => byId("performanceDisclosure")?.textContent.includes("80.0%"));
      const requests = sent.filter(packet => packet.method === "studio/catalog").length;
      byId("refreshAccounts").click();
      await waitUntil(() => sent.filter(packet => packet.method === "studio/catalog").length > requests);
      check(document.documentElement.scrollWidth <= innerWidth, "Settings overflows this sidebar");
    }
  }
  check(document.body.classList.contains("theme-" + (queries.get("theme") || "dark")), "Wrong theme");
  document.body.dataset.preview = "pass";
}
window.addEventListener("DOMContentLoaded", () => exercise().catch((error) => {
  document.body.dataset.preview = "fail";
  document.body.dataset.error = error.message;
}));
"""


def fixture_edition(temp, edition, before_vsix=None):
    dest = temp / edition
    dest.mkdir()
    for name in ("index.html", "app.js", "styles.css"):
        if edition == "before":
            vsix_path = before_vsix or next(sorted((ROOT / "extensions" / "vscode").glob("relay-ai-studio-*.vsix")), None)
            if vsix_path is None or not Path(vsix_path).is_file():
                raise FileNotFoundError("Pass --before-vsix <path-to-vsix> when capturing before/after screenshots.")
            with ZipFile(vsix_path) as archive:
                entry = next(item for item in archive.namelist() if item.endswith("/" + name))
                data = archive.read(entry)
        else:
            data = (SHARED_UI / name).read_bytes()
        if name == "index.html":
            data, count = re.subn(rb'(<script [^>]*src="app.js")',
                                   rb'<script src="fixture.js"></script>\1', data)
            assert count == 1, f"Could not attach fixture to {edition} UI"
        (dest / name).write_bytes(data)
    (dest / "fixture.js").write_text(FIXTURE, encoding="utf-8")
    return dest / "index.html"


def run_chrome(chrome, profile, page, *options, height=820):
    process = subprocess.run([str(chrome), "--headless", "--disable-gpu", "--no-first-run",
                              "--no-default-browser-check", "--disable-background-networking",
                              "--hide-scrollbars", "--force-device-scale-factor=1",
                              f"--window-size=540,{height}", "--virtual-time-budget=3500",
                              "--user-data-dir=" + str(profile), *options, page],
                             capture_output=True, timeout=35, check=True)
    return process.stdout.decode("utf-8", errors="replace")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--chrome", type=Path, default=Path(os.environ["ProgramFiles"]) /
                        "Google" / "Chrome" / "Application" / "chrome.exe")
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--before-vsix", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="relay-browser-", ignore_cleanup_errors=True) as name:
        temp = Path(name)
        after = fixture_edition(temp, "after")
        for width, theme in ((320, "dark"), (346, "light"), (400, "dark"), (720, "light")):
            narrow = temp / f"panel-{width}.html"
            narrow.write_text(f'<iframe width="{width}" height="725" src="after/index.html?test&amp;theme={theme}"></iframe>'
                              '<script>setInterval(() => { const body = document.querySelector("iframe").contentDocument.body;'
                              'if (body?.dataset.preview) { document.body.dataset.preview = body.dataset.preview;'
                              'document.body.dataset.error = body.dataset.error || ""; } }, 20)</script>', encoding="utf-8")
            dump = run_chrome(args.chrome, temp / f"profile-{width}", narrow.as_uri(), "--allow-file-access-from-files", "--dump-dom")
            assert 'data-preview="pass"' in dump, dump
            print(f"Chromium {width}px {theme}: picker, modes, consent, multiline, paste/drop, sessions, quota and Settings passed.")
        if args.screenshots:
            before = fixture_edition(temp, "before", args.before_vsix)
            args.screenshots.mkdir(parents=True, exist_ok=True)
            for edition, path in (("before", before), ("after", after)):
                for view, theme in (("chat", "dark"), ("usage", "light")):
                    target = (args.screenshots / f"relay-{edition}-{view}.png").resolve()
                    rendered = run_chrome(args.chrome, temp / f"profile-{edition}-{view}",
                                          path.as_uri() + f"?view={view}&theme={theme}",
                                          "--dump-dom", "--screenshot=" + str(target),
                                          height=1120 if view == "usage" else 820)
                    assert "data-error=" not in rendered, rendered
                    if view == "usage":
                        assert re.search(r'class="tab-pane active" id="pane-usage"', rendered), rendered
                    assert target.stat().st_size > 5000, target
                    print(target)


if __name__ == "__main__":
    main()
