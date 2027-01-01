const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const uiFile = path.join(process.env.RELAY_STUDIO_UI_DIR ||
  path.resolve(__dirname, "..", "..", "src", "relay_ai_studio", "studio_ui"), "app.js");
const elements = new Map();
function element() {
  return {
    classList: { contains: () => false, toggle() {}, add() {}, remove() {} },
    addEventListener() {}, querySelectorAll: () => [], style: {}, dataset: {}, value: "",
  };
}
const document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  },
  body: element(), querySelectorAll: () => [], addEventListener() {},
};
const messages = [];
const window = { addEventListener() {}, __rzaPreviewBridge: (message) => messages.push(message) };
const original = fs.readFileSync(uiFile, "utf8");
assert.match(original, /  boot\(\);\r?\n\}\)\(\);/);
const exposed = original.replace(/  boot\(\);\r?\n\}\)\(\);/, 
  "  window.test = { state, mergeUsage, bucketState, handleStudioEvent, refreshUsage, renderUsage };\n})();");
vm.runInNewContext(exposed, { window, document, console, setTimeout, clearTimeout, setInterval: () => 0 });

async function test() {
  const { state, mergeUsage, bucketState, handleStudioEvent, refreshUsage, renderUsage } = window.test;
  state.initialized = true;
  state.session = { id: "visible", provider_scope: "codex" };

  const windowSample = (remaining) => ({
    status: "CURRENT", remaining, used: 100 - remaining, expires_epoch: Date.now() / 1000 + 60,
  });
  mergeUsage({ usage: { codex: { revision: 5 } }, quotas: { codex: { "5h": windowSample(50) } } });
  handleStudioEvent({
    type: "quota_update", session_id: "other", usage: { codex: { revision: 8 } },
    quotas: { codex: { "5h": windowSample(47) } },
  });
  mergeUsage({ usage: { codex: { revision: 7 } }, quotas: { codex: { "5h": windowSample(49) } } });
  assert.equal(state.catalog.quotas.codex["5h"].remaining, 47);
  assert.equal(bucketState({ ...windowSample(50), reset_epoch: 1 }), "STALE");
  assert.equal(bucketState({ status: "UNAVAILABLE", remaining: null }), "UNAVAILABLE");
  assert.equal(bucketState({ ...windowSample(50), expires_epoch: 1 }), "STALE");

  handleStudioEvent({ type: "approval_request", session_id: "other", approval_id: 22, choices: ["once"] });
  assert.equal(state.pendingApprovals.size, 0);

  renderUsage();
  assert.match(document.getElementById("usageContainer").innerHTML, /53% used · 47% remaining/);
  const refresh = refreshUsage(true);
  const rpc = messages.find(({ method }) => method === "studio/catalog");
  assert.equal(JSON.stringify(rpc.params.providers), '["codex","agy"]');
  assert.equal(rpc.params.force, true);
  window.__rzaReceiveHostMessage({ kind: "rpcResult", id: rpc.id, result: {
    usage: { codex: { revision: 9, status: "STALE", error: "rate_limited" } },
    quotas: { codex: { "5h": { ...windowSample(47), status: "STALE" } } },
  } });
  await refresh;
  renderUsage();
  assert.match(document.getElementById("usageContainer").innerHTML, /STALE/);
  assert.match(document.getElementById("usageContainer").innerHTML, /rate-limited/);
  assert.doesNotMatch(document.getElementById("quotaStrip").innerHTML, />47%/);
  console.log("Studio UI checks passed: refresh scope, stale rendering, session isolation and event ordering.");
}

test().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
