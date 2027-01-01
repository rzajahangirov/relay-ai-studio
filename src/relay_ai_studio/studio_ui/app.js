(function () {
  "use strict";

  // Unified host RPC bridge (VS Code / Antigravity IDE Webview, IntelliJ JCEF, or Preview)
  const vscodeApi = typeof acquireVsCodeApi === "function" ? acquireVsCodeApi() : null;
  let nextRpcId = 1;
  const pendingRpc = new Map();

  function hostPost(envelope) {
    if (vscodeApi) {
      vscodeApi.postMessage(envelope);
    } else if (typeof window.__rzaIntelliJSend === "function") {
      window.__rzaIntelliJSend(JSON.stringify(envelope));
    } else if (typeof window.__rzaPreviewBridge === "function") {
      window.__rzaPreviewBridge(envelope);
    }
  }

  function rpc(method, params) {
    const id = nextRpcId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pendingRpc.delete(id);
        reject(new Error("Request timed out: " + method));
      }, 60000);
      pendingRpc.set(id, { resolve, reject, timer });
      hostPost({ kind: "rpc", id, method, params: params || {} });
    });
  }

  function hostAction(action, payload) {
    hostPost({ kind: "hostAction", action, payload: payload || {} });
  }

  window.__rzaReceiveHostMessage = function (msg) {
    if (typeof msg === "string") {
      try { msg = JSON.parse(msg); } catch { return; }
    }
    if (!msg || typeof msg !== "object") return;
    if (msg.kind === "rpcResult" && pendingRpc.has(msg.id)) {
      const { resolve, reject, timer } = pendingRpc.get(msg.id);
      pendingRpc.delete(msg.id);
      clearTimeout(timer);
      if (msg.error) reject(new Error(msg.error));
      else resolve(msg.result);
    } else if (msg.kind === "event") {
      handleStudioEvent(msg.event);
    } else if (msg.kind === "ideContext") {
      state.ideContext = { ...state.ideContext, ...(msg.context || {}) };
      renderContextChips();
    } else if (msg.kind === "attachedFile") {
      if (msg.path) addPathAttachment(msg.path);
    } else if (msg.kind === "theme") {
      applyTheme(msg.theme || "auto", msg.palette);
    } else if (msg.kind === "backendRestart") {
      state.initialized = false;
      state.activeTurn = null;
      state.pendingApprovals.clear();
      el.btnSend.textContent = "Send";
      el.btnStop.style.display = "none";
      renderApprovals();
      boot();
    } else if (msg.kind === "prefillPrompt") {
      if (msg.text) {
        el.promptInput.value = msg.text;
        el.promptInput.focus();
      }
    }
  };

  window.addEventListener("message", (ev) => {
    window.__rzaReceiveHostMessage(ev.data);
  });

  // State
  const state = {
    initialized: false,
    projectRoot: "",
    session: null,
    sessions: [],
    catalog: { models: [], raw_models: [], quotas: {}, usage: {}, providers: {}, weekly_reserve_percent: 15 },
    usageLoading: false,
    usageError: "",
    queuedUsage: null,
    followups: new Map(),
    drafts: new Map(),
    changingSession: false,
    attachmentLoads: 0,
    permissionModes: [],
    supervisor: null,
    checkpoints: [],
    selectedTask: null,
    slashCommands: [],
    settings: null,
    diff: { is_git: false, files: [], total_added: 0, total_removed: 0, summary: "" },
    workers: [],
    pendingAttachments: [],
    pendingApprovals: new Map(),
    activeTurn: null,
    ideContext: { active_file: null, selection: null, terminal_output: null, include_active: false, include_selection: false, terminal_permitted: false },
    popup: { mode: null, items: [], selectedIndex: 0 },
    theme: "auto",
  };

  const el = {
    projectLabel: document.getElementById("projectLabel"),
    quotaStrip: document.getElementById("quotaStrip"),
    diffBadge: document.getElementById("diffBadge"),
    agentsBadge: document.getElementById("agentsBadge"),
    chatMessages: document.getElementById("chatMessages"),
    approvalHost: document.getElementById("approvalHost"),
    composerWrap: document.getElementById("composerWrap"),
    composerAlert: document.getElementById("composerAlert"),
    contextChips: document.getElementById("contextChips"),
    attachmentChips: document.getElementById("attachmentChips"),
    promptInput: document.getElementById("promptInput"),
    popupMenu: document.getElementById("popupMenu"),
    modelSelect: document.getElementById("modelSelect"),
    reasoningSelect: document.getElementById("reasoningSelect"),
    permSelect: document.getElementById("permSelect"),
    permissionState: document.getElementById("permissionState"),
    btnSend: document.getElementById("btnSend"),
    btnStop: document.getElementById("btnStop"),
    btnAttach: document.getElementById("btnAttach"),
    btnAddActiveFile: document.getElementById("btnAddActiveFile"),
    hiddenFileInput: document.getElementById("hiddenFileInput"),
    diffContainer: document.getElementById("diffContainer"),
    agentsContainer: document.getElementById("agentsContainer"),
    usageContainer: document.getElementById("usageContainer"),
    settingsContainer: document.getElementById("settingsContainer"),
    historyDrawer: document.getElementById("historyDrawer"),
    historySearch: document.getElementById("historySearch"),
    chkArchived: document.getElementById("chkArchived"),
    historyList: document.getElementById("historyList"),
    composerBusy: document.getElementById("composerBusy"),
    choiceDialog: document.getElementById("choiceDialog"),
    choiceTitle: document.getElementById("choiceTitle"),
    choiceOptions: document.getElementById("choiceOptions"),
  };

  function esc(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function highlightCode(code, lang) {
    let out = esc(code);
    const l = (lang || "").toLowerCase();
    if (l === "diff") {
      return out.split("\n").map((ln) => {
        if (ln.startsWith("+")) return '<span style="color:var(--relay-ok)">' + ln + "</span>";
        if (ln.startsWith("-")) return '<span style="color:var(--relay-err)">' + ln + "</span>";
        return ln;
      }).join("\n");
    }
    // Lightweight safe token highlighting
    out = out.replace(/(\/\/[^\n]*|#[^\n]*)/g, '<span class="tok-cmt">$1</span>');
    out = out.replace(/(&quot;(?:\\.|[^&])*?&quot;|&#39;[^']*?&#39;|'[^'\n]*')/g, '<span class="tok-str">$1</span>');
    out = out.replace(/\b(def|class|return|import|from|async|await|const|let|var|function|if|else|elif|for|while|try|catch|except|finally|public|private|val|fun|interface|type|export|new|true|false|null|None|True|False)\b/g, '<span class="tok-kw">$1</span>');
    out = out.replace(/\b(\d+(?:\.\d+)?)\b/g, '<span class="tok-num">$1</span>');
    return out;
  }

  function renderMarkdown(md) {
    const src = String(md || "");
    const blocks = [];
    const textWithPlaceholders = src.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
      const idx = blocks.length;
      const cleanCode = code.replace(/\n$/, "");
      blocks.push(
        `<div class="code-block"><div class="code-header"><span>${esc(lang || "text")}</span>` +
        `<button class="btn btn-sm copy-code-btn" data-code="${esc(encodeURIComponent(cleanCode))}">Copy</button></div>` +
        `<pre><code>${highlightCode(cleanCode, lang)}</code></pre></div>`
      );
      return `@@CODEBLOCK_${idx}@@`;
    });

    const lines = textWithPlaceholders.split("\n");
    let html = "";
    let inUl = false;
    let inTable = false;

    const inline = (s) => {
      let r = esc(s);
      r = r.replace(/`([^`]+)`/g, "<code>$1</code>");
      r = r.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      r = r.replace(/\*([^*]+)\*/g, "<em>$1</em>");
      return r;
    };

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (/^@@CODEBLOCK_(\d+)@@$/.test(line.trim())) {
        if (inUl) { html += "</ul>"; inUl = false; }
        if (inTable) { html += "</tbody></table>"; inTable = false; }
        const idx = Number(line.trim().match(/\d+/)[0]);
        html += blocks[idx];
        continue;
      }
      if (/^\|(.+)\|$/.test(line.trim())) {
        if (inUl) { html += "</ul>"; inUl = false; }
        const cells = line.trim().slice(1, -1).split("|").map((c) => c.trim());
        if (!inTable) {
          html += "<table><thead><tr>" + cells.map((c) => `<th>${inline(c)}</th>`).join("") + "</tr></thead><tbody>";
          inTable = true;
          if (lines[i + 1] && /^\|[\s:-]+\|$/.test(lines[i + 1].trim())) i++;
        } else {
          html += "<tr>" + cells.map((c) => `<td>${inline(c)}</td>`).join("") + "</tr>";
        }
        continue;
      } else if (inTable) {
        html += "</tbody></table>";
        inTable = false;
      }

      const hm = line.match(/^(#{1,3})\s+(.+)$/);
      if (hm) {
        if (inUl) { html += "</ul>"; inUl = false; }
        html += `<h${hm[1].length}>${inline(hm[2])}</h${hm[1].length}>`;
      } else if (/^\s*[-*•]\s+(.+)$/.test(line)) {
        if (!inUl) { html += "<ul>"; inUl = true; }
        html += `<li>${inline(line.replace(/^\s*[-*•]\s+/, ""))}</li>`;
      } else if (/^>\s*(.*)$/.test(line)) {
        if (inUl) { html += "</ul>"; inUl = false; }
        html += `<blockquote>${inline(line.replace(/^>\s*/, ""))}</blockquote>`;
      } else if (line.trim() === "---") {
        if (inUl) { html += "</ul>"; inUl = false; }
        html += "<hr style='border:none;border-top:1px solid var(--relay-border);margin:6px 0;'/>";
      } else if (line.trim() === "") {
        if (inUl) { html += "</ul>"; inUl = false; }
      } else {
        if (inUl) { html += "</ul>"; inUl = false; }
        html += `<p>${inline(line)}</p>`;
      }
    }
    if (inUl) html += "</ul>";
    if (inTable) html += "</tbody></table>";
    return html;
  }

  function showAlert(text, kind) {
    if (!text) {
      el.composerAlert.innerHTML = "";
      return;
    }
    el.composerAlert.innerHTML =
      `<div class="alert-banner ${kind || "err"}"><span>${esc(text)}</span>` +
      `<button class="chip-x" id="dismissAlert" title="Dismiss">×</button></div>`;
    const btn = document.getElementById("dismissAlert");
    if (btn) btn.onclick = () => showAlert("");
  }

  function confirmAction(message) {
    const dialog = document.getElementById("confirmDialog");
    if (dialog.open) return Promise.resolve(false);
    document.getElementById("confirmTitle").textContent = message;
    dialog.returnValue = "";
    return new Promise((resolve) => {
      dialog.addEventListener("close", () => resolve(dialog.returnValue === "confirm"), { once: true });
      dialog.showModal();
    });
  }

  function applyTheme(mode, palette) {
    state.theme = mode || "auto";
    document.body.classList.remove("theme-light", "theme-dark");
    if (mode === "light") document.body.classList.add("theme-light");
    else if (mode === "dark") document.body.classList.add("theme-dark");
    if (palette && typeof palette === "object") {
      Object.entries(palette).forEach(([k, v]) => {
        if (k.startsWith("--relay-")) document.documentElement.style.setProperty(k, v);
      });
    }
  }

  function switchTab(tab) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      const active = b.dataset.tab === tab;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", String(active));
      b.setAttribute("aria-controls", "pane-" + b.dataset.tab);
      b.tabIndex = active ? 0 : -1;
    });
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === "pane-" + tab));
    if (tab === "diff") refreshDiff();
    if (tab === "agents") { refreshWorkers(); refreshCheckpoints(); }
    if (tab === "usage") {
      renderUsage();
      refreshUsage(false);
    }
    if (tab === "settings") renderSettings();
  }

  // Rendering functions
  const quotaGroups = [
    ["codex", "Codex", "ChatGPT subscription"],
    ["agy-gemini", "Gemini", "Antigravity"],
    ["agy-claude", "Claude / GPT", "Antigravity shared quota"],
  ];
  const quotaErrors = {
    rate_limited: "The provider rate-limited usage checks. A refresh will be available after the backoff.",
    authentication: "Provider sign-in is unavailable. Check the installed provider CLI.",
    timeout: "The provider usage request timed out.",
    usage_unavailable: "The provider did not supply current usage.",
  };

  function bucketState(bucket, now = Date.now() / 1000) {
    if (!bucket || typeof bucket.remaining !== "number") return "UNAVAILABLE";
    return bucket.status === "CURRENT" &&
      (!bucket.expires_epoch || now < bucket.expires_epoch) && (!bucket.reset_epoch || now < bucket.reset_epoch)
      ? "CURRENT" : "STALE";
  }

  function mergeUsage(incoming) {
    const old = state.catalog;
    const replaceCatalog = Array.isArray(incoming.models) && (incoming.fetched_epoch || 0) >= (old.fetched_epoch || 0);
    const merged = { ...old, ...(replaceCatalog ? incoming : {}), quotas: { ...old.quotas }, usage: { ...old.usage } };
    for (const [group, info] of Object.entries(incoming.usage || {})) {
      if ((info.revision || 0) < (merged.usage[group]?.revision || 0)) continue;
      merged.usage[group] = info;
      merged.quotas[group] = incoming.quotas?.[group] || {};
    }
    state.catalog = merged;
  }

  function selectedUsageProviders() {
    const selected = state.session?.model?.split(":")[0] || state.session?.provider_scope;
    return selected === "codex" ? ["codex"] : selected?.startsWith("agy") ? ["agy"] : ["codex", "agy"];
  }

  async function refreshUsage(force, providers = ["codex", "agy"]) {
    if (!state.initialized) return;
    if (state.usageLoading) {
      if (force) state.queuedUsage = [...new Set([...(state.queuedUsage || []), ...providers])];
      return;
    }
    state.usageLoading = true;
    state.usageError = "";
    renderUsageIfOpen();
    try {
      mergeUsage(await rpc("studio/catalog", { refresh: true, force, providers }));
      renderSelectors();
    } catch (error) {
      state.usageError = error.message;
    } finally {
      state.usageLoading = false;
      renderQuotaStrip();
      renderUsageIfOpen();
      renderAccounts();
      if (state.queuedUsage) {
        const next = state.queuedUsage;
        state.queuedUsage = null;
        refreshUsage(true, next);
      }
    }
  }

  function renderUsageIfOpen() {
    if (document.getElementById("pane-usage").classList.contains("active")) renderUsage();
  }

  function renderQuotaStrip() {
    el.quotaStrip.innerHTML = quotaGroups.map(([key, label]) => {
      const q = (state.catalog.quotas || {})[key] || {};
      const states = [bucketState(q["5h"]), bucketState(q.weekly)];
      const h5 = states[0] === "CURRENT" ? q["5h"].remaining : null;
      const wk = states[1] === "CURRENT" ? q.weekly.remaining : null;
      const minVal = [h5, wk].filter((v) => v !== null);
      const low = minVal.length ? Math.min(...minVal) : null;
      const dotCls = low === null ? "unknown" : low <= 15 ? "low" : low <= 35 ? "warn" : "";
      const txt = minVal.length ? `${h5 !== null ? Math.round(h5) + "%" : "—"}/${wk !== null ? Math.round(wk) + "%" : "—"}`
        : states.includes("STALE") ? "STALE" : "UNAVAILABLE";
      return `<button class="quota-pill" data-quota-tab="1" title="${label} remaining (5h / weekly)">` +
        `<span class="quota-dot ${dotCls}"></span><span>${label}</span><strong>${txt}</strong></button>`;
    }).join("");
    el.quotaStrip.querySelectorAll("[data-quota-tab]").forEach((b) => {
      b.onclick = () => switchTab("usage");
    });
  }

  function renderSelectors() {
    const session = state.session || {};
    const supervised = session.execution_mode === "supervisor";
    const config = session.supervisor || {};
    const s = supervised ? { ...session, model: config.model, reasoning: null, effort_auto: false,
      provider_scope: config.model?.split(":")[0] || "auto" } : session;
    document.getElementById("modeStandard").setAttribute("aria-pressed", String(!supervised));
    document.getElementById("modeSupervisor").setAttribute("aria-pressed", String(supervised));
    for (const id of ["modeStandard", "modeSupervisor"]) document.getElementById(id).disabled = !state.session || !!state.activeTurn;
    const profile = document.getElementById("optimizationProfile");
    profile.hidden = !supervised;
    profile.value = config.profile || "balanced";
    profile.disabled = !!state.activeTurn || !!state.configSaving;
    const scope = s.provider_scope || "auto";
    const families = state.catalog.model_families || (state.catalog.models || []).map((m) => ({
      ...m, family: m.slug, efforts: Object.fromEntries(m.efforts.map((effort) => [effort, m.slug])),
    }));
    const [provider, slug, modelEffort] = (s.model || "").split(":");
    const selected = families.find((family) => family.provider === provider &&
      (family.family === slug || Object.values(family.efforts).includes(slug)));
    let mHtml = supervised ? '<option value="" disabled>Select model</option>' : `<optgroup label="Routing Modes">
      <option value="scope:auto">Auto routing</option>
      <option value="scope:codex">Codex only</option>
      <option value="scope:agy">Antigravity only</option>
      <option value="scope:agy-gemini">Gemini only</option>
      <option value="scope:agy-claude">Claude only</option>
    </optgroup>`;
    [["agy-gemini", "Antigravity Gemini"], ["agy-claude", "Antigravity Claude"], ["codex", "Codex"]].forEach(([g, label]) => {
      const group = families.filter((m) => m.group === g);
      if (!group.length) return;
      mHtml += `<optgroup label="${label}">` + group.map((m) => {
        const val = `model:${m.provider}:${m.family}`;
        return `<option value="${esc(val)}">${esc(m.family)}</option>`;
      }).join("") + "</optgroup>";
    });
    if (s.model && !selected) {
      mHtml += `<option value="unavailable" disabled>${esc(slug)} (unavailable)</option>`;
    }
    el.modelSelect.innerHTML = mHtml;
    el.modelSelect.value = selected ? `model:${selected.provider}:${selected.family}`
      : s.model ? "unavailable" : supervised ? "" : `scope:${scope}`;

    const eligible = selected ? [selected] : s.model ? []
      : families.filter((m) => ["auto", m.provider, m.group].includes(scope));
    const verified = new Set(eligible.flatMap((m) => Object.keys(m.efforts)));
    const order = state.catalog.effort_order || ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"];
    const efforts = order.filter((effort) => verified.has(effort));
    const savedEffort = s.effort_auto ? "" : s.reasoning || modelEffort || "";
    const effortLabel = (value) => value === "xhigh" ? "XHigh" : value[0].toUpperCase() + value.slice(1);
    el.reasoningSelect.innerHTML = (supervised ? "" : `<option value="">Auto</option>`) +
      efforts.map((e) => `<option value="${esc(e)}">${esc(effortLabel(e))}</option>`).join("") +
      (savedEffort && !verified.has(savedEffort) ? `<option value="unavailable" disabled>${esc(savedEffort)} (unavailable)</option>` : "");
    el.reasoningSelect.value = savedEffort && !verified.has(savedEffort) ? "unavailable" : savedEffort;
    el.reasoningSelect.disabled = !efforts.length || supervised && !selected;
    const modeOption = (pm) => {
      const denied = pm.unavailable_agy && (scope.startsWith("agy") || provider === "agy");
      return `<option value="${esc(pm.id)}" data-description="${esc(denied ? pm.unavailable_agy : pm.description || "")}" ${denied || pm.available === false ? "disabled" : ""}>${esc(pm.name)}</option>`;
    };
    const modes = state.permissionModes || [];
    el.permSelect.innerHTML = modes.filter((mode) => !mode.advanced).map(modeOption).join("") +
      `<optgroup label="Advanced">${modes.filter((mode) => mode.advanced).map(modeOption).join("")}</optgroup>`;
    el.permSelect.value = s.permission_mode || "ask";
    document.querySelectorAll("[data-choice-for]").forEach((button) => {
      const select = document.getElementById(button.dataset.choiceFor);
      const label = select.selectedOptions[0]?.label || "Unavailable";
      const control = supervised && select !== el.permSelect ? "Supervisor " + button.dataset.label : button.dataset.label;
      button.innerHTML = `<small>${esc(control)}</small><span>${esc(label)}</span>`;
      button.title = `${control}: ${label}`;
      button.disabled = !state.session || state.configSaving || select.disabled || supervised && !!state.activeTurn;
    });
    renderComposerStatus();
  }

  let choiceTrigger = null;
  function closeChoices() {
    const trigger = choiceTrigger;
    choiceTrigger = null;
    if (el.choiceDialog.open) el.choiceDialog.close();
    trigger?.setAttribute("aria-expanded", "false");
    trigger?.focus();
  }

  function positionChoices() {
    if (!choiceTrigger || !el.choiceDialog.open) return;
    const anchor = choiceTrigger.getBoundingClientRect();
    const width = Math.min(340, window.innerWidth - 16);
    const above = anchor.top - 8;
    const below = window.innerHeight - anchor.bottom - 8;
    const openAbove = above >= below;
    Object.assign(el.choiceDialog.style, {
      width: `${width}px`, left: `${Math.max(8, Math.min(anchor.left, window.innerWidth - width - 8))}px`,
      maxHeight: `${Math.max(60, Math.min(window.innerHeight - 16, Math.max(above, below) - 4))}px`,
    });
    const height = el.choiceDialog.getBoundingClientRect().height;
    el.choiceDialog.style.top = `${Math.max(8, Math.min(openAbove ? anchor.top - height - 5 : anchor.bottom + 5, window.innerHeight - height - 8))}px`;
  }

  function openChoices(button) {
    const select = document.getElementById(button.dataset.choiceFor);
    if (el.choiceDialog.open || select.disabled) return;
    choiceTrigger = button;
    button.setAttribute("aria-expanded", "true");
    el.choiceTitle.textContent = button.dataset.label;
    const optionHtml = (option) => `<button type="button" class="choice-option ${option.selected ? "chosen" : ""}"
      data-choice-value="${esc(option.value)}" ${option.disabled ? "disabled" : ""}
      aria-pressed="${option.selected}">
      ${esc(option.label)}${option.dataset.description ? `<small>${esc(option.dataset.description)}</small>` : ""}</button>`;
    el.choiceOptions.innerHTML = Array.from(select.children).map((item) => item.tagName === "OPTGROUP"
      ? `<div class="choice-group">${esc(item.label)}</div>${Array.from(item.children).map(optionHtml).join("")}`
      : optionHtml(item)).join("");
    el.choiceOptions.querySelectorAll("[data-choice-value]").forEach((option) => {
      option.onclick = () => {
        const next = option.dataset.choiceValue;
        const mode = state.permissionModes.find((entry) => entry.id === next);
        if (select === el.permSelect && mode?.requires_confirmation && select.value !== next) {
          confirmFullAccess();
          return;
        }
        closeChoices();
        if (select.value !== next) {
          select.value = next;
          select.dispatchEvent(new Event("change"));
        }
      };
    });
    el.choiceDialog.showModal();
    positionChoices();
    (el.choiceOptions.querySelector(".chosen:not(:disabled)") ||
      el.choiceOptions.querySelector(".choice-option:not(:disabled)"))?.focus();
  }

  function confirmFullAccess() {
    const sessionId = state.session?.id;
    el.choiceTitle.textContent = "Confirm Full Access for this chat";
    el.choiceOptions.innerHTML = `<div class="permission-confirmation">
      <p>Codex can modify or remove project files and run local terminal commands, builds and tests without another approval prompt. Use this only in a workspace you trust.</p>
      <p>Protected paths, network restrictions and approval gates for remote or sensitive actions stay in effect.</p>
      <div class="header-actions">
        <button type="button" class="btn" id="cancelFullAccess">Cancel</button>
        <button type="button" class="btn btn-primary" id="confirmFullAccess">Enable for this chat</button>
      </div></div>`;
    document.getElementById("cancelFullAccess").onclick = closeChoices;
    document.getElementById("confirmFullAccess").onclick = () => {
      closeChoices();
      if (state.session?.id === sessionId) {
        saveSelection({ permission_mode: "full-access", confirm_full_access: true });
      }
    };
    positionChoices();
    document.getElementById("cancelFullAccess").focus();
  }

  function renderContextChips() {
    const chips = [];
    if (state.ideContext.active_file) {
      const active = state.ideContext.include_active;
      chips.push(
        `<span class="chip" style="${active ? "border-color:var(--relay-accent);background:var(--relay-accent-soft)" : ""}">` +
        `<span class="chip-name" title="${esc(state.ideContext.active_file)}">@active: ${esc(state.ideContext.active_file.split(/[\\/]/).pop())}</span>` +
        `<button class="chip-x" data-toggle-ctx="include_active">${active ? "✓" : "+"}</button></span>`
      );
    }
    if (state.ideContext.selection) {
      const sel = state.ideContext.include_selection;
      chips.push(
        `<span class="chip" style="${sel ? "border-color:var(--relay-accent);background:var(--relay-accent-soft)" : ""}">` +
        `<span class="chip-name">@selection (${state.ideContext.selection.split("\n").length} lines)</span>` +
        `<button class="chip-x" data-toggle-ctx="include_selection">${sel ? "✓" : "+"}</button></span>`
      );
    }
    if (state.ideContext.terminal_output) {
      const term = state.ideContext.terminal_permitted;
      chips.push(
        `<span class="chip" style="${term ? "border-color:var(--relay-accent);background:var(--relay-accent-soft)" : ""}">` +
        `<span class="chip-name">@terminal ${term ? "(permitted)" : "(click + to allow)"}</span>` +
        `<button class="chip-x" data-toggle-ctx="terminal_permitted">${term ? "✓" : "+"}</button></span>`
      );
    }
    el.contextChips.innerHTML = chips.join("");
    el.contextChips.querySelectorAll("[data-toggle-ctx]").forEach((btn) => {
      btn.onclick = () => {
        const key = btn.dataset.toggleCtx;
        state.ideContext[key] = !state.ideContext[key];
        renderContextChips();
      };
    });
  }

  function renderAttachmentChips() {
    el.attachmentChips.innerHTML = state.pendingAttachments.map((att, idx) => {
      const thumb = att.preview_data_url ? `<img class="thumb" src="${att.preview_data_url}" alt="" />` : "";
      const meta = att.kind === "folder" ? `${att.size} items` : `${Math.max(1, Math.round((att.size || 0) / 1024))} KB`;
      return `<span class="chip" title="${esc(att.name)} (${esc(att.mime_type)})">${thumb}` +
        `<span class="chip-name">${esc(att.name)}</span><span class="muted">${esc(meta)}</span>` +
        `<button class="chip-x" data-rm-att="${idx}" title="Remove attachment">×</button></span>`;
    }).join("");
    el.attachmentChips.querySelectorAll("[data-rm-att]").forEach((btn) => {
      btn.onclick = async () => {
        const idx = Number(btn.dataset.rmAtt);
        const removed = state.pendingAttachments.splice(idx, 1)[0];
        renderAttachmentChips();
        if (removed && removed.stored_path && state.session) {
          try { await rpc("studio/attachment/remove", { session_id: state.session.id, stored_path: removed.stored_path }); } catch {}
        }
        scheduleDraft();
      };
    });
  }

  function renderChat() {
    const msgs = (state.session && state.session.messages) || [];
    const chatId = state.session?.id;
    const oldScroll = el.chatMessages.scrollTop;
    const atEnd = state.renderedChat !== chatId ||
      el.chatMessages.scrollHeight - oldScroll - el.chatMessages.clientHeight <= 72;
    state.renderedChat = chatId;
    renderComposerStatus();
    if (!msgs.length && !state.activeTurn) {
      el.chatMessages.innerHTML =
        `<div class="empty-state">
          <h3>Start a conversation</h3>
          <div>Ask about your code or describe the change you want.</div>
        </div>`;
      return;
    }

    let html = msgs.map((m) => renderMessageHtml(m)).join("");
    if (state.supervisor?.plan) html += supervisorProgress(state.supervisor, false);
    if (state.activeTurn) {
      html += renderActiveTurnHtml(state.activeTurn);
    }
    el.chatMessages.innerHTML = html;
    el.chatMessages.querySelectorAll(".copy-code-btn").forEach((btn) => {
      btn.onclick = () => {
        const raw = decodeURIComponent(btn.dataset.code || "");
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(raw).catch(() => {});
        }
        hostAction("copyText", { text: raw });
        btn.textContent = "Copied";
        setTimeout(() => { btn.textContent = "Copy"; }, 1200);
      };
    });
    el.chatMessages.scrollTop = atEnd ? el.chatMessages.scrollHeight : oldScroll;
  }

  function renderMessageHtml(m) {
    const roleLabel = m.role === "user" ? "You" : "Relay";
    const attHtml = (m.attachments && m.attachments.length)
      ? `<div class="chip-row">${m.attachments.map((a) => `<span class="chip"><span class="chip-name">${esc(a.name)}</span><span class="muted">${esc(a.mime_type || a.kind)}</span></span>`).join("")}</div>`
      : "";
    const planHtml = (m.plan && m.plan.length)
      ? `<details class="activity-details" open><summary>Plan (${m.plan.length} steps)</summary>${m.plan.map((s, i) => `<div class="activity-line">${i + 1}. ${esc(s)}</div>`).join("")}</details>`
      : "";
    const toolHtml = (m.tool_calls && m.tool_calls.length)
      ? `<details class="activity-details"><summary>Agent activity (${m.tool_calls.length} events)</summary>${m.tool_calls.map((t) => `<div class="activity-line">[${esc(t.kind)}] ${esc(t.text)}</div>`).join("")}</details>`
      : "";
    const checksHtml = (m.checks && m.checks.length)
      ? `<div class="muted"><strong>Checks:</strong> ${m.checks.map(esc).join(" · ")}</div>`
      : "";
    return `<article class="msg ${esc(m.role)}">
      <div class="msg-head"><span class="msg-role">${roleLabel}</span><span>${esc((m.timestamp || "").replace("T", " ").replace("+00:00", " UTC"))}</span></div>
      ${attHtml}
      ${planHtml}
      ${toolHtml}
      <div class="msg-body">${renderMarkdown(m.text)}</div>
      ${checksHtml}
    </article>`;
  }

  function renderActiveTurnHtml(turn) {
    const workerBadge = turn.worker
      ? `<span class="status-pill running">${esc(turn.worker.role)} · ${esc(turn.worker.provider)}:${esc(turn.worker.slug)}/${esc(turn.worker.effort)}</span>`
      : `<span class="status-pill running">Working...</span>`;
    const planHtml = turn.plan.length
      ? `<details class="activity-details" open><summary>Execution Plan</summary>${turn.plan.map((s, i) => `<div class="activity-line">${i + 1}. ${esc(s)}</div>`).join("")}</details>`
      : "";
    const toolsHtml = turn.tools.length
      ? `<details class="activity-details" open><summary>Live Activity (${turn.tools.length})</summary>${turn.tools.slice(-10).map((t) => `<div class="activity-line">[${esc(t.kind)}] ${esc(t.text)}</div>`).join("")}</details>`
      : "";
    return `<article class="msg assistant">
      <div class="msg-head"><span class="msg-role">Relay</span>${workerBadge}</div>
      ${planHtml}
      ${toolsHtml}
      <div class="msg-body">${renderMarkdown(turn.text || "_Waiting for worker response..._")}</div>
    </article>`;
  }

  function renderApprovals() {
    const items = Array.from(state.pendingApprovals.values());
    if (!items.length) {
      el.approvalHost.innerHTML = "";
      return;
    }
    const labels = { once: "Approve Once", session: "Approve for Session", deny: "Deny", cancel: "Cancel" };
    el.approvalHost.innerHTML = items.map((ap) => {
      const btns = (ap.choices || ["deny", "cancel"]).map((ch) => {
        const cls = ch === "once" || ch === "session" ? "btn-ok" : "btn-danger";
        return `<button class="btn btn-sm ${cls}" data-ap-id="${esc(ap.approval_id)}" data-ap-choice="${esc(ch)}">${labels[ch] || ch}</button>`;
      }).join("");
      return `<div class="approval-card">
        <div class="card-title"><span>Permission Approval Required</span><span class="muted">#${esc(ap.approval_id)}</span></div>
        <div style="white-space:pre-wrap;font-family:var(--relay-mono);font-size:11px;">${esc(ap.text)}</div>
        <div class="approval-actions">${btns}</div>
      </div>`;
    }).join("");
    el.approvalHost.querySelectorAll("[data-ap-id]").forEach((btn) => {
      btn.onclick = async () => {
        const id = btn.dataset.apId;
        const choice = btn.dataset.apChoice;
        try {
          await rpc("studio/approval/respond", { session_id: state.session.id, approval_id: id, choice });
          state.pendingApprovals.delete(id);
          renderApprovals();
        } catch (err) {
          showAlert(err.message);
        }
      };
    });
  }

  function renderDiff() {
    const d = state.diff || { files: [] };
    const count = (d.files || []).length;
    el.diffBadge.textContent = String(count);
    el.diffBadge.style.display = count > 0 ? "inline-flex" : "none";
    const reviewed = state.session?.reviewed_revisions || {};

    let html = `<div class="header-row">
      <div><strong>Code Review</strong> <span class="muted">${esc(d.summary || "")}</span></div>
      <button class="btn btn-sm" id="btnRefreshDiff">Refresh Diff</button>
    </div>`;

    if (!count) {
      html += `<div class="card"><span class="muted">${esc(d.summary || "No uncommitted workspace changes.")}</span></div>`;
    } else {
      html += d.files.map((f) => {
        const isRev = reviewed[f.path] === f.revision;
        const hunksHtml = (f.hunks || []).map((h) => {
          const linesHtml = (h.lines || []).map((ln) => {
            const cls = ln.startsWith("+") ? "add" : ln.startsWith("-") ? "del" : "";
            return `<div class="diff-line ${cls}">${esc(ln)}</div>`;
          }).join("");
          const revertHunkBtn = f.status !== "untracked"
            ? `<button class="btn btn-sm btn-danger" data-revert-hunk="${esc(f.path)}" data-hunk-idx="${h.index}">Revert Hunk</button>`
            : "";
          return `<div class="diff-hunk">
            <div class="diff-hunk-head"><span>${esc(h.header)}</span>${revertHunkBtn}</div>
            <div class="diff-code">${linesHtml}</div>
          </div>`;
        }).join("");

        return `<div class="diff-file">
          <div class="diff-file-head">
            <div style="display:flex;align-items:center;gap:6px;min-width:0;">
              <span class="status-pill">${esc(f.status)}</span>
              <strong style="font-family:var(--relay-mono);font-size:11.5px;overflow:hidden;text-overflow:ellipsis;">${esc(f.path)}</strong>
              <span class="diff-counts"><span class="count-add">+${f.added}</span><span class="count-del">-${f.removed}</span></span>
            </div>
            <div class="header-actions">
              <button class="btn btn-sm" data-open-file="${esc(f.abs_path)}">Open</button>
              <button class="btn btn-sm" data-ide-diff="${esc(f.path)}">IDE Diff</button>
              <button class="btn btn-sm ${isRev ? "btn-ok" : ""}" data-review-file="${esc(f.path)}" data-reviewed="${isRev ? "0" : "1"}">${isRev ? "Accepted ✓" : "Accept"}</button>
              <button class="btn btn-sm btn-danger" data-revert-file="${esc(f.path)}">Revert</button>
            </div>
          </div>
          ${hunksHtml}
        </div>`;
      }).join("");
    }
    el.diffContainer.innerHTML = html;
    const refBtn = document.getElementById("btnRefreshDiff");
    if (refBtn) refBtn.onclick = refreshDiff;
    el.diffContainer.querySelectorAll("[data-open-file]").forEach((b) => {
      b.onclick = () => hostAction("openFile", { path: b.dataset.openFile });
    });
    el.diffContainer.querySelectorAll("[data-ide-diff]").forEach((b) => {
      b.onclick = () => hostAction("openDiff", { path: b.dataset.ideDiff });
    });
    el.diffContainer.querySelectorAll("[data-review-file]").forEach((b) => {
      b.onclick = async () => {
        try {
        const path = b.dataset.reviewFile;
        const res = await rpc("studio/diff/mark_reviewed", {
          session_id: state.session.id,
          path, revision: d.files.find((file) => file.path === path)?.revision,
          reviewed: b.dataset.reviewed === "1",
        });
        state.session.reviewed_files = res.reviewed_files;
        state.session.reviewed_revisions = res.reviewed_revisions;
        renderDiff();
        } catch (err) { showAlert(err.message); }
      };
    });
    el.diffContainer.querySelectorAll("[data-revert-file]").forEach((b) => {
      b.onclick = async () => {
        const path = b.dataset.revertFile;
        if (!await confirmAction(`Revert all unstaged changes to ${path}? An untracked file will be removed.`)) return;
        try {
          const res = await rpc("studio/diff/revert_file", {
            path, confirm: true, revision: d.files.find((file) => file.path === path)?.revision });
          state.diff = res.diff;
          renderDiff();
        } catch (err) { showAlert(err.message); }
      };
    });
    el.diffContainer.querySelectorAll("[data-revert-hunk]").forEach((b) => {
      b.onclick = async () => {
        const path = b.dataset.revertHunk;
        if (!await confirmAction(`Revert this displayed hunk in ${path}?`)) return;
        try {
          const res = await rpc("studio/diff/revert_hunk", {
            path, confirm: true, revision: d.files.find((file) => file.path === path)?.revision,
            hunk_index: Number(b.dataset.hunkIdx),
          });
          state.diff = res.diff;
          renderDiff();
        } catch (err) { showAlert(err.message); }
      };
    });
  }

  function renderAgents() {
    const active = (state.workers || []).filter((w) => w.active);
    el.agentsBadge.textContent = String(active.length);
    el.agentsBadge.style.display = active.length > 0 ? "inline-flex" : "none";

    let html = `<div class="header-row">
      <strong>Active & Recent Workers</strong>
      <div class="header-actions">
        <button class="btn btn-sm" id="btnRefreshAgents">Refresh</button>
        ${state.activeTurn ? `<button class="btn btn-sm btn-danger" id="btnCancelAll">Cancel Task</button>` : ""}
      </div>
    </div>`;
    if (state.checkpoints.length || state.supervisor?.plan || state.session?.execution_mode === "supervisor") {
      html += `<div class="card"><strong>Execution checkpoints</strong><div class="supervisor-controls">
        <select class="compact-select" id="supervisorTaskPicker" aria-label="Checkpoint">
        <option value="">Select checkpoint</option>
        ${state.checkpoints.map((task) => `<option value="${esc(task.id)}" ${task.id === state.selectedTask ? "selected" : ""}>
          ${esc(task.status)} · ${esc(task.task.slice(0, 52))}</option>`).join("")}
        </select>
        ${state.selectedTask && !state.activeTurn && state.checkpoints.find((t) => t.id === state.selectedTask)?.status !== "completed"
          ? '<button class="btn btn-sm" id="resumeCheckpoint">Resume checkpoint</button>' : ""}
        ${state.activeTurn && state.supervisor ? '<button class="btn btn-sm" id="pauseSupervisor">Pause at safe point</button>' : ""}
        ${!state.activeTurn && state.supervisor?.plan && state.checkpoints.some((task) => task.id === state.selectedTask && task.status === "completed")
          ? '<button class="btn btn-sm" data-feedback="helpful">Helpful</button><button class="btn btn-sm" data-feedback="needs-work">Needs work</button>' : ""}
        </div>${state.supervisor?.plan ? supervisorProgress(state.supervisor, true) : ""}</div>`;
    }

    if (state.activeTurn) {
      html += `<div class="card">
        <div class="card-title"><span>Live Worker Control</span><span class="status-pill running">Active</span></div>
        <div class="header-row">
          <input id="steerInput" class="compact-input" placeholder="Send steering instruction to active worker..." style="flex:1" />
          <button class="btn btn-sm btn-primary" id="btnSteer">Steer</button>
          <button class="btn btn-sm btn-danger" id="btnStopWorker">Stop Worker</button>
        </div>
      </div>`;
    }

    if (!state.workers.length) {
      html += `<div class="card"><span class="muted">Idle — no active background AI workers. Workers start only when you send a task and clean up automatically on completion or cancellation.</span></div>`;
    } else {
      html += state.workers.map((w) => {
        const cls = w.status === "running" || w.status === "starting" ? "running" : (w.status === "completed" ? "" : "error");
        return `<div class="card">
          <div class="card-title">
            <span>${esc(w.role || "Worker")} · ${esc(w.stage || "")}</span>
            <span class="status-pill ${cls}">${esc(w.status)}</span>
          </div>
          <div class="muted">${esc(w.provider)} · <strong>${esc(w.slug)}</strong> · reasoning: <strong>${esc(w.effort)}</strong>${w.worker_pid ? ` · PID ${w.worker_pid}` : ""}</div>
          ${w.task ? `<div style="font-size:11.5px;">Task: ${esc(w.task.slice(0, 200))}</div>` : ""}
          <div class="muted">Started: ${esc(w.started || "")}${w.finished ? ` · Finished: ${esc(w.finished)}` : ""}</div>
          ${w.duration_seconds != null ? `<div class="muted">Duration ${esc(w.duration_seconds)}s</div>` : ""}
          ${w.permission?.label ? `<div class="muted">${esc(w.permission.label)}</div>` : ""}
          ${state.supervisor && state.activeTurn && (w.status === "starting" || w.status === "running")
            ? `<button class="btn btn-sm btn-danger" data-stop-agent="${esc(w.id)}">Stop agent</button>` : ""}
          ${w.result?.summary ? `<details><summary>Agent output</summary><p>${esc(w.result.summary)}</p></details>` : ""}
        </div>`;
      }).join("");
    }
    el.agentsContainer.innerHTML = html;
    const picker = document.getElementById("supervisorTaskPicker");
    if (picker) picker.onchange = () => openCheckpoint(picker.value);
    document.getElementById("resumeCheckpoint")?.addEventListener("click", resumeCheckpoint);
    document.getElementById("pauseSupervisor")?.addEventListener("click", () => controlSupervisor("pause"));
    el.agentsContainer.querySelectorAll("[data-feedback]").forEach((button) => {
      button.onclick = async () => {
        try {
          await rpc("studio/performance/feedback", {
            session_id: state.session.id, task_id: state.selectedTask, rating: button.dataset.feedback,
          });
          showAlert("Feedback saved.", "info");
        } catch (error) { showAlert(error.message); }
      };
    });
    el.agentsContainer.querySelectorAll("[data-stop-agent]").forEach((button) => {
      button.onclick = () => controlSupervisor("stop", button.dataset.stopAgent);
    });
    el.agentsContainer.querySelectorAll("[data-retry-node]").forEach((button) => {
      button.onclick = () => updateNode(button.dataset.retryNode, { retry: true });
    });
    el.agentsContainer.querySelectorAll("[data-reassign-node]").forEach((select) => {
      select.onchange = () => updateNode(select.dataset.reassignNode, { model: select.value });
    });
    const ref = document.getElementById("btnRefreshAgents");
    if (ref) ref.onclick = refreshWorkers;
    const cancelBtn = document.getElementById("btnCancelAll");
    if (cancelBtn) cancelBtn.onclick = cancelActiveTurn;
    const stopBtn = document.getElementById("btnStopWorker");
    if (stopBtn) stopBtn.onclick = () => rpc("studio/worker/stop", { session_id: state.session.id }).catch((e) => showAlert(e.message));
    const steerBtn = document.getElementById("btnSteer");
    if (steerBtn) steerBtn.onclick = async () => {
      const inp = document.getElementById("steerInput");
      if (!inp || !inp.value.trim()) return;
      try {
        await rpc("studio/worker/steer", { session_id: state.session.id, text: inp.value.trim() });
        inp.value = "";
      } catch (e) { showAlert(e.message); }
    };
  }

  function supervisorProgress(entry, controls) {
    const plan = entry.plan;
    const nodes = plan.subtasks || [];
    const done = nodes.filter((node) => node.status === "completed").length;
    const models = state.catalog.raw_models || [];
    const editable = controls && !state.activeTurn && state.checkpoints.some(
      (t) => t.id === state.selectedTask && t.status !== "completed");
    return `<details class="activity-details" open>
      <summary>Execution plan · ${done}/${nodes.length} completed · ${esc(entry.status || "")}</summary>
      <div class="muted">Supervisor ${esc(plan.supervisor_provider || "")} ${esc(plan.supervisor_model || "")}
       / ${esc(plan.supervisor_effort || "")} · ${esc(plan.execution_profile || "")}</div>
      ${entry.remaining ? `<div class="muted">Remaining · ${esc(entry.remaining.total)} calls ·
        ${esc(entry.remaining.supervisor)} Supervisor · ${esc(entry.remaining.workers)} workers</div>` : ""}
      ${plan.isolation_notice ? `<p class="muted">${esc(plan.isolation_notice)}</p>` : ""}
      ${(plan.acceptance_criteria || []).length ? `<ul>${plan.acceptance_criteria.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
      ${nodes.map((n) => `<div class="supervisor-step">
        <strong>${esc(n.assigned_role)}</strong> · ${esc(n.status)}
        <div>${esc(n.assignment)}</div><div class="muted">${esc(n.selected_provider)}:${esc(n.selected_model)}
        / ${esc(n.selected_effort)} · ${esc(n.access)}</div>
        ${n.dependencies?.length ? `<div class="muted">Depends on ${esc(n.dependencies.join(", "))}</div>` : ""}
        ${n.worktree ? `<div class="muted">Worktree · ${esc(n.worktree.status || "")}
          ${n.worktree.path ? `<code>${esc(n.worktree.path)}</code>` : ""}</div>` : ""}
        ${n.result_summary ? `<details><summary>Subtask output</summary>
          <div>${esc(n.result_summary)}</div></details>` : ""}
        ${(n.completion_evidence || []).map((e) => `<div class="muted">
          ${e.kind === "git" ? `Git diff check ${e.diff_check ? "passed" : "failed"} · ${esc(e.changed_paths.join(", "))}` :
            `${esc(e.command)} · exit ${esc(e.exit_code)}`}</div>`).join("")}
        ${editable && ["queued", "failed", "blocked"].includes(n.status) ? `<div class="supervisor-controls">
          ${n.status !== "queued" ? `<button class="btn btn-sm" data-retry-node="${esc(n.id)}">Retry subtask</button>` : ""}
          <select class="compact-select" data-reassign-node="${esc(n.id)}" aria-label="Reassign model">
            <option value="">Reassign model</option>
            ${models.filter((m) => m.provider === plan.supervisor_provider ||
              state.session?.allow_cross_provider && state.session.supervisor?.providers?.includes(m.provider))
              .filter((m) => !n.required_capabilities?.includes("terminal") || m.provider === "codex").map((m) => {
              const pin = `${m.provider}:${m.slug}:${m.effort}`;
              return `<option value="${esc(pin)}">${esc(pin)}</option>`;
            }).join("")}
          </select></div>` : ""}
        </div>`).join("")}
      ${(plan.decisions || []).at(-1)?.summary ? `<div>${esc(plan.decisions.at(-1).summary)}</div>` : ""}
      </details>`;
  }

  async function refreshCheckpoints() {
    if (!state.session) return;
    const sid = state.session.id;
    try {
      const result = await rpc("studio/task/list", { session_id: sid });
      if (state.session?.id !== sid) return;
      state.checkpoints = result.tasks || [];
      renderAgents();
    } catch (error) { showAlert(error.message); }
  }

  async function openCheckpoint(taskId) {
    state.selectedTask = taskId || null;
    if (!taskId) { if (!state.activeTurn) state.supervisor = null; renderAgents(); return; }
    try {
      const task = await rpc("studio/task/get", { session_id: state.session.id, task_id: taskId });
      if (state.selectedTask !== taskId) return;
      state.supervisor = task.plan ? { plan: task.plan, status: task.supervisor_status, remaining: task.remaining_budget,
        task_id: task.id } : null;
      renderAgents();
    } catch (error) { showAlert(error.message); }
  }

  async function resumeCheckpoint() {
    if (!state.session || !state.selectedTask || state.activeTurn) return;
    const turn = beginTurn(state.session.id);
    try {
      await rpc("studio/prompt", { session_id: turn.sessionId, resume: true, task_id: state.selectedTask, blocking: false });
      renderAgents();
    } catch (error) {
      state.activeTurn = null;
      el.btnSend.textContent = "Send";
      el.btnStop.style.display = "none";
      renderSelectors();
      showAlert(error.message);
    }
  }

  async function controlSupervisor(action, value) {
    try {
      await rpc("studio/supervisor/control", { session_id: state.session.id, action, value });
      if (action === "pause") showAlert("Pause requested. Current workers can finish before pausing.", "info");
    } catch (error) { showAlert(error.message); }
  }

  async function updateNode(subtaskId, updates) {
    try {
      await rpc("studio/task/edit", { session_id: state.session.id, task_id: state.selectedTask, subtask_id: subtaskId, updates });
      await openCheckpoint(state.selectedTask);
    } catch (error) { showAlert(error.message); }
  }

  function renderUsage() {
    const cat = state.catalog || {};
    const reserveDraft = document.getElementById("reserveInput")?.value;
    const fmt = (value) => typeof value === "number" ? `${value.toFixed(1).replace(/\.0$/, "")}%` : "—";
    let html = `<div class="header-row">
      <div><strong>Usage and Quota</strong><div class="muted">Times shown in Asia/Baku</div></div>
      <button class="btn btn-sm" id="btnRefreshUsage" ${state.usageLoading ? "disabled" : ""}>
      ${state.usageLoading ? "Refreshing…" : "Refresh Usage"}</button>
    </div>${state.usageError ? `<div role="status" class="muted">${esc(state.usageError)}</div>` : ""}`;

    html += quotaGroups.map(([key, title, source]) => {
      const g = (cat.quotas || {})[key] || {};
      const info = cat.usage?.[key] || {};
      const states = Object.values(g).map((b) => bucketState(b));
      const status = states.includes("STALE") ? "STALE" : states.includes("CURRENT") ? "CURRENT" : "UNAVAILABLE";
      const renderBar = (winKey, label) => {
        const b = g[winKey] || {};
        const val = typeof b.remaining === "number" ? b.remaining : null;
        const status = bucketState(b);
        const pct = val !== null ? Math.max(0, Math.min(100, val)) : 0;
        const cls = val === null ? "" : val <= 15 ? "low" : val <= 35 ? "warn" : "";
        return `<div class="meter-row">
          <div class="meter-label">
            <span>${esc(label)}</span><span class="usage-state" data-state="${status}">${status}</span>
          </div>
          <div class="usage-amounts">${val !== null ? `${fmt(b.used)} used · ${fmt(val)} remaining${status === "STALE" ? " (last reported)" : ""}` : "Usage unavailable"}</div>
          ${status === "CURRENT" ? `<div class="meter-track"><div class="meter-fill ${cls}" style="width:${pct}%"></div></div>` : ""}
          <div class="muted usage-times">Reset Time ${esc(b.reset || "not reported")}${typeof b.manual_remaining === "number"
            ? ` · Manual routing value ${fmt(b.manual_remaining)}` : ""}</div>
        </div>`;
      };
      return `<div class="card usage-card">
        <div class="card-title"><div>${title}<div class="muted usage-times">${source}</div></div><span class="usage-state" data-state="${status}">${status}</span></div>
        <div class="muted usage-times">Last Updated ${esc(info.last_updated || "unknown")}</div>
        ${info.error ? `<div class="muted">${esc(quotaErrors[info.error] || quotaErrors.usage_unavailable)}</div>` : ""}
        ${renderBar("5h", "5-Hour Window")}
        ${renderBar("weekly", "Weekly Window")}
        ${Object.keys(g).filter((key) => !["5h", "weekly"].includes(key)).map((key) => renderBar(key, g[key].label || key)).join("")}
      </div>`;
    }).join("");

    html += `<div class="card">
      <div class="card-title"><span>Weekly Quota Reserve</span></div>
      <div class="muted">Non-critical tiers stop using a quota bucket when weekly remaining drops to or below this reserve.</div>
      <div class="header-row">
        <input type="number" id="reserveInput" class="compact-input" min="0" max="50" value="${esc(reserveDraft ?? cat.weekly_reserve_percent ?? 15)}" style="width:80px;" />
        <span class="muted">%</span>
        <button class="btn btn-sm btn-primary" id="btnSaveReserve">Save Reserve</button>
      </div>
    </div>`;

    el.usageContainer.innerHTML = html;
    document.getElementById("btnRefreshUsage").onclick = () => refreshUsage(true);
    document.getElementById("btnSaveReserve").onclick = async () => {
      const v = parseInt(document.getElementById("reserveInput").value, 10);
      try {
        state.settings = await rpc("studio/settings/update", { settings: { weekly_reserve_percent: v } });
        state.catalog.weekly_reserve_percent = v;
        renderUsage();
      } catch (e) { showAlert(e.message); }
    };
  }

  function renderSettings() {
    const st = state.settings;
    if (!st) {
      el.settingsContainer.innerHTML = `<div class="card"><span class="muted">Loading settings...</span></div>`;
      return;
    }
    const sp = st.studio || {};
    const skills = (st.extensions && st.extensions.skills) || [];
    const mcps = (st.extensions && st.extensions.mcp_servers) || [];
    el.settingsContainer.innerHTML = `
      <div class="card">
        <div class="card-title"><span>Providers & Backend</span></div>
        <div class="muted">Codex: <code>${esc((st.paths || {}).codex || "not configured")}</code></div>
        <div class="muted">Antigravity: <code>${esc((st.paths || {}).agy || "not configured")}</code></div>
        <div class="muted">Git: <code>${esc(st.git_path || "auto")}</code></div>
      </div>
      <div class="card" id="accountSettings"></div>

      <div class="card">
        <div class="card-title"><span>Execution, Routing & Limits</span></div>
        <div class="form-grid">
          <div class="field"><label>Default Provider Scope</label>
            <select id="setDefProv" class="compact-select">
              <option value="auto">Auto</option>
              <option value="codex">Codex Only</option>
              <option value="agy-gemini">Antigravity Gemini Only</option>
              <option value="agy-claude">Antigravity Claude Only</option>
            </select>
          </div>
          <div class="field"><label>Default Permission Mode</label>
            <select id="setDefPerm" class="compact-select">
              ${(state.permissionModes || []).filter((pm) => !pm.session_only && pm.available !== false).map((pm) => `<option value="${esc(pm.id)}">${esc(pm.name)}</option>`).join("")}
            </select>
          </div>
          <div class="field"><label>Max Invocations per Task (1-18)</label>
            <input id="setMaxInv" type="number" class="compact-input" min="1" max="18" value="${esc(st.max_invocations)}" />
          </div>
          <div class="field"><label>Worker Timeout Seconds (10-3600)</label>
            <input id="setTimeout" type="number" class="compact-input" min="10" max="3600" value="${esc(st.timeout_seconds)}" />
          </div>
          <div class="field"><label>Quota Cache Seconds (120-3600)</label>
            <input id="setCacheSec" type="number" class="compact-input" min="120" max="3600" value="${esc(st.quota_cache_seconds)}" />
          </div>
          <div class="field"><label>Custom deny paths (literal, project-relative, comma-separated)</label>
            <input id="setDenyGlobs" class="compact-input" value="${esc(((sp.custom_rules || {}).deny_paths || []).join(", "))}" placeholder="e.g. infra/settings.yml" />
          </div>
          <div class="field"><label>Theme Preference</label>
            <select id="setTheme" class="compact-select">
              <option value="auto">Follow IDE Theme</option>
              <option value="dark">Dark</option>
              <option value="light">Light</option>
            </select>
          </div>
        </div>
        <div class="header-actions" style="margin-top:6px;">
          <button class="btn btn-primary btn-sm" id="btnSaveSettings">Save Settings</button>
          <button class="btn btn-sm" id="btnClearCache">Clear Local Cache Safely</button>
        </div>
      </div>

      <div class="card" id="supervisorSettings"></div>
      <div class="card" id="projectMemory"></div>

      <div class="card">
        <div class="card-title"><span>Installed Skills (${skills.length}) & MCP Servers (${mcps.length})</span></div>
        <div class="muted">Read-only inspection. Remote MCP connectors stay disabled inside isolated Relay AI Studio workers for safety.</div>
        <div class="chip-row">${skills.map((s) => `<span class="chip">${esc(s.name)} <span class="muted">${esc(s.scope)}</span></span>`).join("") || '<span class="muted">No skills detected.</span>'}</div>
        <div class="chip-row">${mcps.map((m) => `<span class="chip">MCP: ${esc(m.name)} <span class="muted">${esc(m.source)}</span></span>`).join("") || '<span class="muted">No MCP servers detected.</span>'}</div>
      </div>
    `;
    document.getElementById("setDefProv").value = sp.default_provider || "auto";
    document.getElementById("setDefPerm").value = sp.default_permission_mode || "ask";
    document.getElementById("setTheme").value = sp.theme || "auto";
    renderSupervisorSettings();
    renderProjectMemory();
    renderAccounts();

    document.getElementById("btnSaveSettings").onclick = async () => {
      try {
        const denyRaw = document.getElementById("setDenyGlobs").value;
        const deny_paths = denyRaw.split(",").map((s) => s.trim()).filter(Boolean);
        const theme = document.getElementById("setTheme").value;
        state.settings = await rpc("studio/settings/update", {
          settings: {
            max_invocations: parseInt(document.getElementById("setMaxInv").value, 10),
            timeout_seconds: parseInt(document.getElementById("setTimeout").value, 10),
            quota_cache_seconds: parseInt(document.getElementById("setCacheSec").value, 10),
            studio: {
              default_provider: document.getElementById("setDefProv").value,
              default_permission_mode: document.getElementById("setDefPerm").value,
              custom_rules: { allow_paths: [], deny_paths },
              theme,
            },
          },
        });
        applyTheme(theme);
        showAlert("Settings saved.", "info");
      } catch (e) { showAlert(e.message); }
    };
    document.getElementById("btnClearCache").onclick = async () => {
      try {
        const res = await rpc("studio/cache/clear", {});
        showAlert(res.note || "Cache cleared.", "info");
      } catch (e) { showAlert(e.message); }
    };
  }

  const budgetFields = [
    ["total", "Total model calls", 6, 2, 24], ["supervisor", "Supervisor calls", 3, 1, 10],
    ["workers", "Worker calls", 4, 1, 18], ["parallel", "Concurrent workers", 2, 1, 4],
    ["corrections", "Correction cycles", 1, 0, 4], ["replans", "Replanning cycles", 1, 0, 4],
    ["worker_timeout", "Worker timeout (seconds)", 240, 10, 3600], ["overall_timeout", "Task timeout (seconds)", 900, 20, 7200],
    ["reserve", "Extra weekly reserve (%)", 0, 0, 50],
  ];

  function renderSupervisorSettings() {
    const target = document.getElementById("supervisorSettings");
    if (!target) return;
    const session = state.session || {};
    const settings = session.supervisor || {};
    const prefs = state.settings?.studio || {};
    const defaultModel = prefs.default_supervisor?.model || "";
    const modelOptions = (state.catalog.raw_models || []).map(
      (m) => `${m.provider}:${m.slug}:${m.effort}`).map((pin) =>
      `<option value="${esc(pin)}" ${pin === defaultModel ? "selected" : ""}>${esc(pin)}</option>`).join("");
    target.innerHTML = `<strong>Supervisor and provider consent</strong>
      <p class="muted">Allowed providers may receive the task objective, relevant file references and dependency summaries.
      Editor selections, attachment excerpts and stored conversation context stay with the original Supervisor provider.</p>
      <label class="supervisor-setting"><input type="checkbox" id="crossProvider" ${session.allow_cross_provider ? "checked" : ""}>
        Allow cross-provider continuation</label>
      ${["codex", "agy"].map((p) => `<label class="supervisor-setting">
        <input type="checkbox" data-allow-provider="${p}" ${settings.providers?.includes(p) ? "checked" : ""}>
        Allow ${p === "codex" ? "Codex" : "Antigravity"} workers</label>`).join("")}
      <label class="supervisor-setting"><input type="checkbox" id="nativeResume" ${settings.native_resume ? "checked" : ""}>
        Keep compatible read-only Codex threads for native resume</label>
      <p class="muted">Other work uses Relay checkpoints. Native threads are stored by Codex and require the same account, model and workspace.</p>
      <details><summary>Supervisor budget</summary>${budgetFields.map(([key, label, initial, min, max]) =>
        `<label class="supervisor-setting">${label} <input type="number" class="compact-input" data-budget="${key}"
          min="${min}" max="${max}" value="${esc(settings.limits?.[key] ?? initial)}"></label>`).join("")}</details>
      <button type="button" class="btn btn-sm" id="saveSupervisorSettings" ${state.activeTurn ? "disabled" : ""}>Save session settings</button>
      <details><summary>Defaults for new chats</summary>
        <label class="supervisor-setting">Execution mode <select id="defaultExecution" class="compact-select">
          <option value="standard">Standard</option><option value="supervisor" ${prefs.default_execution_mode === "supervisor" ? "selected" : ""}>Supervisor</option></select></label>
        <label class="supervisor-setting">Supervisor pin <select id="defaultSupervisorModel" class="compact-select">
          <option value="">Select a model</option>${modelOptions}</select></label>
        <button type="button" class="btn btn-sm" id="saveSupervisorDefaults">Save defaults</button>
      </details>`;
    document.getElementById("saveSupervisorSettings").onclick = async () => {
      const cross = document.getElementById("crossProvider").checked;
      if (cross && !session.allow_cross_provider &&
          !await confirmAction("Allow the selected providers to receive bounded task context from this workspace?")) return;
      const providers = Array.from(target.querySelectorAll("[data-allow-provider]:checked")).map((input) => input.dataset.allowProvider);
      const limits = Object.fromEntries(Array.from(target.querySelectorAll("[data-budget]")).map(
        (input) => [input.dataset.budget, input.valueAsNumber]));
      await saveSelection({ allow_cross_provider: cross,
        supervisor: { providers, limits, native_resume: document.getElementById("nativeResume").checked } });
    };
    document.getElementById("saveSupervisorDefaults").onclick = async () => {
      try {
        state.settings = await rpc("studio/settings/update", { settings: { studio: {
          default_execution_mode: document.getElementById("defaultExecution").value,
          default_supervisor: { model: document.getElementById("defaultSupervisorModel").value || null },
        } } });
        showAlert("Defaults saved.", "info");
      } catch (error) { showAlert(error.message); }
    };
  }

  function renderAccounts() {
    const target = document.getElementById("accountSettings");
    if (!target) return;
    target.innerHTML = `<div class="card-title"><span>Accounts</span>
      <button class="btn btn-sm" id="refreshAccounts" ${state.usageLoading ? "disabled" : ""}>Refresh Accounts</button></div>
      ${[["codex", "Codex"], ["agy", "Antigravity"]].map(([provider, label]) => {
        const account = state.catalog.accounts?.[provider];
        const status = state.catalog.providers?.[provider] || "Status unavailable";
        return `<div class="supervisor-step"><strong>${label}</strong> · ${esc(status)}
          <div class="muted">${account?.identity === "verified" ? `Active profile ${esc(account.label)}` :
            account?.identity === "previous observation" ? "Account verification pending" : "Account identity unavailable"}
          ${account?.checked_at ? ` · Checked ${esc(account.checked_at)}` : ""}</div>
          <div class="muted">${provider === "agy" ? "The installed CLI does not expose a supported machine-readable account ID. " : ""}
          Manage authentication in the provider CLI with <code>${provider} login</code>. Quota details are in Usage.</div></div>`;
      }).join("")}
      ${state.usageError ? `<p class="muted">${esc(state.usageError)}</p>` : ""}`;
    const refresh = document.getElementById("refreshAccounts");
    if (refresh) refresh.onclick = () => refreshUsage(true);
  }

  let memoryScope = "project";

  async function renderProjectMemory() {
    const target = document.getElementById("projectMemory");
    if (!target) return;
    try {
      const scope = memoryScope;
      const [memory, performance] = await Promise.all([
        rpc("studio/memory/get", { scope }), rpc("studio/performance/get"),
      ]);
      if (!target.isConnected || scope !== memoryScope) return;
      const kinds = scope === "global" ? ["note", "preference", "convention"] :
        ["note", "stack", "architecture", "convention", "preference", "business-rule", "decision",
          "known-issue", "verified-solution", "completed-work", "pending-work"];
      target.innerHTML = `<details id="memoryDisclosure" ${target.querySelector("#memoryDisclosure")?.open ? "open" : ""}>
        <summary>Memory</summary>
        <label class="supervisor-setting">Scope <select class="compact-select" id="memoryScope">
          <option value="project">Project</option><option value="global" ${scope === "global" ? "selected" : ""}>Global</option>
        </select></label>
        <label class="supervisor-setting"><input type="checkbox" id="enableMemory" ${memory.enabled ? "checked" : ""}> Enable this scope</label>
        <label class="supervisor-setting">Category <select class="compact-select" id="memoryCategory">
          ${kinds.map((kind) => `<option value="${kind}">${kind}</option>`).join("")}</select></label>
        <input class="compact-input" id="memoryTopic" maxlength="96" aria-label="Topic" placeholder="Topic (optional)" />
        ${scope === "project" ? '<input class="compact-input" id="memorySource" maxlength="180" aria-label="Source path" placeholder="Project-relative source (optional)" />' : ""}
        <textarea class="prompt-box" id="memoryText" maxlength="800" aria-label="Memory note" placeholder="Memory note"></textarea>
        <label class="supervisor-setting"><input type="checkbox" id="keepMemory"> Persistent</label>
        <div class="supervisor-controls"><button class="btn btn-sm" id="addMemory">Save note</button>
          <button class="btn btn-sm" id="clearMemory">Clear memory</button></div>
        ${(memory.entries || []).map((entry) => `<div class="supervisor-step">
           <p>${esc(entry.text)}</p>
           <div class="muted">${esc(entry.kind || "note")} · ${esc(entry.status || "")} ·
             ${esc(entry.verification || "")} · ${esc(entry.source || "user")}
             ${entry.updated ? ` · ${esc(new Date(entry.updated * 1000).toLocaleString())}` : ""}
             ${entry.persistent ? " · Persistent" : ""}</div>
           <button class="btn btn-sm" data-edit-memory="${esc(entry.id)}">Edit</button>
           <button class="btn btn-sm" data-remove-memory="${esc(entry.id)}">Remove</button></div>`).join("")}
        </details><details id="performanceDisclosure" ${target.querySelector("#performanceDisclosure")?.open ? "open" : ""}>
        <summary>Performance Analytics</summary>
        <label class="supervisor-setting"><input type="checkbox" id="enablePerformance" ${performance.enabled ? "checked" : ""}>
          Collect local model statistics</label>
        ${(performance.rows || []).map((row) => `<div class="supervisor-step">
          <strong>${esc(row.provider)} · ${esc(row.model)} / ${esc(row.effort)}</strong>
          <div class="muted">${esc(row.role)} · ${esc(row.category)} · ${esc(row.samples)} samples</div>
          <div>Verified completion ${row.verified_completion_rate == null ? "unmeasured" : (row.verified_completion_rate * 100).toFixed(1) + "%"}
            · ${esc(row.average_seconds)}s average</div>
          <div class="muted">Observed tests: ${esc(row.test_passed)} passed, ${esc(row.test_failed)} failed
            · Corrections: ${esc(row.corrections)}
            ${Object.entries(row.outcomes || {}).map(([name, count]) => ` · ${esc(name)}: ${esc(count)}`).join("")}</div>
          ${row.provider_last_samples?.count ? `<div class="muted">Provider-reported last samples:
            ${Object.entries(row.provider_last_samples).map(([name, count]) => `${esc(name)} ${esc(count)}`).join(" · ")}</div>` : ""}
          </div>`).join("") || '<p class="muted">No measured outcomes yet.</p>'}
        <button class="btn btn-sm" id="resetPerformance">Reset statistics</button></details>`;
      let editing = null;
      const update = async (method, params) => {
        try { await rpc(method, params); await renderProjectMemory(); } catch (error) { showAlert(error.message); }
      };
      const note = document.getElementById("memoryText");
      const persistent = document.getElementById("keepMemory");
      const source = document.getElementById("memorySource");
      const category = document.getElementById("memoryCategory");
      const topic = document.getElementById("memoryTopic");
      const updateMemory = (params) => update("studio/memory/update", { scope, ...params });
      document.getElementById("memoryScope").onchange = (event) => {
        memoryScope = event.target.value;
        renderProjectMemory();
      };
      document.getElementById("enableMemory").onchange = (e) => updateMemory({ action: "enable", enabled: e.target.checked });
      document.getElementById("addMemory").onclick = () => updateMemory({
        action: editing ? "edit" : "add", id: editing, text: note.value, persistent: persistent.checked,
        kind: category.value, topic: topic.value, source: source?.value.trim() || "user",
      });
      document.getElementById("clearMemory").onclick = async () => {
        if (await confirmAction(`Clear the saved notes in ${scope} memory?`)) updateMemory({ action: "clear", confirm: true });
      };
      target.querySelectorAll("[data-edit-memory]").forEach((button) => { button.onclick = () => {
        const entry = memory.entries.find((item) => item.id === button.dataset.editMemory);
        editing = entry.id;
        note.value = entry.text;
        persistent.checked = entry.persistent;
        category.value = entry.kind || "note";
        topic.value = entry.topic || "";
        if (source) source.value = entry.source && !entry.source.includes(":") && entry.source !== "user" ? entry.source : "";
        note.focus();
      }; });
      target.querySelectorAll("[data-remove-memory]").forEach((button) => {
        button.onclick = () => updateMemory({ action: "remove", id: button.dataset.removeMemory });
      });
      document.getElementById("enablePerformance").onchange = (e) =>
        update("studio/performance/update", { enabled: e.target.checked });
      document.getElementById("resetPerformance").onclick = async () => {
        if (await confirmAction("Reset local model statistics for this project?"))
          update("studio/performance/update", { reset: true, confirm: true });
      };
    } catch (error) { showAlert(error.message); }
  }

  function renderHistory() {
    const q = el.historySearch.value.trim().toLowerCase();
    const showArch = el.chkArchived.checked;
    const list = (state.sessions || []).filter((s) => {
      if (s.archived && !showArch) return false;
      if (q && !String(s.title || "").toLowerCase().includes(q) && !String(s.id).toLowerCase().includes(q)) return false;
      return true;
    });
    el.historyList.innerHTML = list.map((s) => {
      const isCur = state.session && state.session.id === s.id;
      return `<div class="session-item ${isCur ? "active" : ""}" data-open-sess="${esc(s.id)}">
        <div class="header-row">
          <strong style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(s.title)}</strong>
          <span class="muted">${s.message_count} msgs</span>
        </div>
        <div class="muted">${esc((s.updated || "").replace("T", " ").slice(0, 19))} ${s.archived ? "· archived" : ""} ${s.checkpoint_count ? `· ${s.checkpoint_count} cp` : ""}</div>
        <div class="header-actions">
          <button class="btn btn-sm" data-rename-sess="${esc(s.id)}">Rename</button>
          <button class="btn btn-sm" data-export-sess="${esc(s.id)}">Export</button>
          <button class="btn btn-sm" data-arch-sess="${esc(s.id)}" data-arch-val="${s.archived ? "0" : "1"}">${s.archived ? "Restore" : "Archive"}</button>
          <button class="btn btn-sm btn-danger" data-del-sess="${esc(s.id)}">Delete</button>
        </div>
      </div>`;
    }).join("") || `<div class="muted">No conversations found.</div>`;

    el.historyList.querySelectorAll("[data-open-sess]").forEach((card) => {
      card.onclick = async (ev) => {
        if (ev.target.closest("button")) return;
        if (await changeConversation("studio/session/get", { session_id: card.dataset.openSess })) {
          closeHistory();
          switchTab("chat");
        }
      };
    });
    el.historyList.querySelectorAll("[data-rename-sess]").forEach((btn) => {
      btn.onclick = async () => {
        const title = window.prompt("Rename conversation:");
        if (!title || !title.trim()) return;
        const res = await rpc("studio/session/rename", { session_id: btn.dataset.renameSess, title: title.trim() });
        state.sessions = res.sessions;
        if (state.session && state.session.id === res.session.id) state.session = res.session;
        renderHistory();
      };
    });
    el.historyList.querySelectorAll("[data-export-sess]").forEach((btn) => {
      btn.onclick = async () => {
        const res = await rpc("studio/session/export", { session_id: btn.dataset.exportSess, format: "markdown" });
        showAlert(`Exported conversation to ${res.path}`, "info");
      };
    });
    el.historyList.querySelectorAll("[data-arch-sess]").forEach((btn) => {
      btn.onclick = async () => {
        const res = await rpc("studio/session/archive", { session_id: btn.dataset.archSess, archived: btn.dataset.archVal === "1" });
        state.sessions = res.sessions;
        renderHistory();
      };
    });
    el.historyList.querySelectorAll("[data-del-sess]").forEach((btn) => {
      btn.onclick = async () => {
        if (!await confirmAction("Move this conversation to local Trash? Attachments are retained.")) return;
        const res = await rpc("studio/session/delete", { session_id: btn.dataset.delSess, confirm: true });
        state.sessions = res.sessions;
        if (state.session && state.session.id === btn.dataset.delSess) {
          const created = await rpc("studio/session/new", { title: "New Session" });
          selectConversation(created.session);
          state.sessions = created.sessions;
          state.drafts.delete(btn.dataset.delSess);
        }
        renderHistory();
      };
    });
  }

  function openHistory() {
    el.historyDrawer.classList.add("open");
    el.historySearch.focus();
    rpc("studio/session/list", { include_archived: true, query: el.historySearch.value }).then((r) => {
      state.sessions = r.sessions;
      renderHistory();
    }).catch(() => {});
  }
  function closeHistory() {
    el.historyDrawer.classList.remove("open");
    document.getElementById("btnHistory").focus();
  }

  // Slash & @mention popups
  function positionPopup() {
    if (!state.popup.mode || !state.popup.items.length) return;
    const anchor = el.promptInput.getBoundingClientRect();
    const width = Math.min(anchor.width, window.innerWidth - 16);
    const above = anchor.top - 8;
    const below = window.innerHeight - anchor.bottom - 8;
    const openAbove = above >= below;
    Object.assign(el.popupMenu.style, {
      width: `${width}px`, left: `${Math.max(8, Math.min(anchor.left, window.innerWidth - width - 8))}px`,
      maxHeight: `${Math.max(48, Math.min(250, Math.max(above, below) - 4))}px`,
    });
    const height = el.popupMenu.getBoundingClientRect().height;
    el.popupMenu.style.top = `${Math.max(8, Math.min(openAbove ? anchor.top - height - 5 : anchor.bottom + 5, window.innerHeight - height - 8))}px`;
  }

  function renderPopup() {
    if (!state.popup.mode || !state.popup.items.length) {
      el.popupMenu.classList.remove("open");
      el.popupMenu.innerHTML = "";
      el.promptInput.setAttribute("aria-expanded", "false");
      el.promptInput.removeAttribute("aria-activedescendant");
      return;
    }
    el.popupMenu.classList.add("open");
    el.popupMenu.innerHTML = state.popup.items.map((it, idx) => {
      const sel = idx === state.popup.selectedIndex ? "selected" : "";
      const title = state.popup.mode === "slash" ? "/" + it.name : it.label;
      const cat = state.popup.mode === "slash" ? it.category : it.kind;
      return `<div class="popup-item ${sel}" data-pop-idx="${idx}" id="prompt-suggestion-${idx}" role="option"
        aria-selected="${idx === state.popup.selectedIndex}">
        <div class="popup-main"><span class="popup-title">${esc(title)}</span><span class="popup-desc">${esc(it.description || "")}</span></div>
        <span class="popup-cat">${esc(cat || "")}</span>
      </div>`;
    }).join("");
    el.popupMenu.querySelectorAll("[data-pop-idx]").forEach((row) => {
      row.onclick = () => acceptPopupItem(Number(row.dataset.popIdx));
    });
    el.promptInput.setAttribute("aria-expanded", "true");
    el.promptInput.setAttribute("aria-activedescendant", "prompt-suggestion-" + state.popup.selectedIndex);
    positionPopup();
    el.popupMenu.querySelector(".selected")?.scrollIntoView({ block: "nearest" });
  }

  function acceptPopupItem(idx) {
    const it = state.popup.items[idx];
    if (!it) return;
    if (state.popup.mode === "slash") {
      el.promptInput.value = "/" + it.name + " ";
    } else if (state.popup.mode === "mention") {
      if (it.id === "@active-file") state.ideContext.include_active = true;
      if (it.id === "@selection") state.ideContext.include_selection = true;
      renderContextChips();
      const val = el.promptInput.value;
      const cursor = el.promptInput.selectionStart;
      const inserted = val.slice(0, cursor).replace(/@[a-zA-Z0-9_./\\-]*$/, (it.id.startsWith("@") ? it.id : "@" + it.id) + " ");
      el.promptInput.value = inserted + val.slice(cursor);
      el.promptInput.setSelectionRange(inserted.length, inserted.length);
    }
    state.popup = { mode: null, items: [], selectedIndex: 0 };
    renderPopup();
    resizePrompt();
    el.promptInput.focus();
  }

  let suggestionsRevision = 0;
  async function updatePopupFromInput() {
    const revision = ++suggestionsRevision;
    resizePrompt();
    const val = el.promptInput.value;
    const cursor = el.promptInput.selectionStart;
    if (val.startsWith("/") && !val.includes(" ") && !val.includes("\n")) {
      const q = val.slice(1).toLowerCase();
      const items = (state.slashCommands || []).filter((c) => !q || c.name.includes(q) || c.description.toLowerCase().includes(q));
      state.popup = { mode: "slash", items, selectedIndex: 0 };
      renderPopup();
      return;
    }
    const m = val.slice(0, cursor).match(/(?:^|\s)@([a-zA-Z0-9_./\\-]*)$/);
    if (m) {
      try {
        const res = await rpc("studio/context/search", { query: m[1], limit: 15 });
        if (revision !== suggestionsRevision || val !== el.promptInput.value || cursor !== el.promptInput.selectionStart) return;
        state.popup = { mode: "mention", items: res.items || [], selectedIndex: 0 };
        renderPopup();
      } catch {}
      return;
    }
    state.popup = { mode: null, items: [], selectedIndex: 0 };
    renderPopup();
  }

  // Attachments
  function resizePrompt() {
    el.promptInput.style.height = "auto";
    el.promptInput.style.height = `${el.promptInput.scrollHeight + 2}px`;
  }

  function renderComposerStatus() {
    el.composerBusy.textContent = state.attachmentLoads ? "Attaching…" : state.activeTurn ? "Working" : "";
    el.btnSend.disabled = !state.session || state.configSaving || state.changingSession || state.attachmentLoads > 0;
    const selected = state.permissionModes.find((mode) => mode.id === state.session?.permission_mode);
    const worker = state.activeTurn?.worker;
    const supervised = state.session?.execution_mode === "supervisor";
    const pin = supervised ? state.session?.supervisor?.model : state.session?.model;
    const scope = supervised ? pin?.split(":")[0] || "auto" : state.session?.provider_scope || "auto";
    const blocked = selected?.unavailable_agy &&
      (scope.startsWith("agy") || pin?.startsWith("agy:"));
    const display = worker?.permission;
    let status = display?.status || "idle";
    let text = display ? `Effective: ${display.label}` : "Effective: no active worker";
    if (blocked && !worker) {
      status = "blocked";
      text = selected.unavailable_agy;
    } else if (selected?.requires_confirmation && !worker) {
      text += " · Codex only";
    }
    el.permissionState.dataset.status = status;
    el.permissionState.textContent = state.session ? text : "";
  }

  function selectConversation(session) {
    const previous = state.session?.id;
    if (previous && previous !== session.id) {
      if (el.promptInput.value || state.pendingAttachments.length) {
        state.drafts.set(previous, { text: el.promptInput.value, attachments: state.pendingAttachments });
      } else {
        state.drafts.delete(previous);
      }
      const draft = state.drafts.get(session.id);
      el.promptInput.value = draft?.text || session.draft || "";
      state.pendingAttachments = draft?.attachments || session.draft_attachments || [];
      state.popup = { mode: null, items: [], selectedIndex: 0 };
      renderPopup();
      resizePrompt();
      showAlert("");
    }
    state.session = session;
    draftRevisions.set(session.id, session.draft_revision || 0);
    if (previous !== session.id) {
      state.supervisor = null;
      state.selectedTask = null;
      if (session.followups?.length) state.followups.set(session.id, session.followups);
    }
    renderSelectors();
    renderAttachmentChips();
    renderChat();
  }

  async function changeConversation(method, params) {
    if (state.activeTurn || state.attachmentLoads) {
      showAlert("Finish or stop the current task and let attachments finish before switching conversations.", "info");
      return false;
    }
    if (state.changingSession) return false;
    state.changingSession = true;
    renderComposerStatus();
    try {
      await flushDraft();
      const result = await rpc(method, params);
      selectConversation(result.session);
      if (result.sessions) state.sessions = result.sessions;
      return true;
    } catch (err) {
      showAlert(err.message);
      return false;
    } finally {
      state.changingSession = false;
      renderComposerStatus();
    }
  }

  async function addAttachment(payload) {
    if (!state.session) return;
    if (state.pendingAttachments.length + state.attachmentLoads >= 12) {
      showAlert("Attach up to 12 items per message.");
      return;
    }
    const sessionId = state.session.id;
    state.attachmentLoads++;
    renderComposerStatus();
    try {
      const res = await rpc("studio/attachment/add", {
        session_id: sessionId,
        attachment: await payload(),
      });
      if (state.session?.id === sessionId) {
        state.pendingAttachments.push(res.attachment);
        renderAttachmentChips();
        scheduleDraft();
        showAlert("");
      } else if (res.attachment?.stored_path) {
        rpc("studio/attachment/remove", { session_id: sessionId, stored_path: res.attachment.stored_path }).catch(() => {});
      }
    } catch (err) {
      if (state.session?.id === sessionId) showAlert(err.message, "err");
    } finally {
      state.attachmentLoads--;
      renderComposerStatus();
    }
  }

  function addBlobAttachment(file) {
    return addAttachment(() => new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve({ name: file.name || "pasted-image.png", mime_type: file.type || "",
        data_url: String(reader.result || "") });
      reader.onerror = () => reject(new Error("Could not read the attachment."));
      reader.readAsDataURL(file);
    }));
  }

  function addPathAttachment(filePath) {
    return addAttachment(() => ({ path: filePath }));
  }

  // Sending prompts & live events
  function queueFollowup(sessionId, text) {
    const pending = state.followups.get(sessionId) || [];
    if (pending.length >= 4) throw new Error("The follow-up queue is full.");
    pending.push(text);
    state.followups.set(sessionId, pending);
    scheduleDraft();
    showAlert("Follow-up saved. Review it in the composer when the current turn ends.", "info");
  }

  function restoreFollowup(sessionId) {
    const pending = state.followups.get(sessionId);
    if (!pending?.length || el.promptInput.value.trim() || state.session?.id !== sessionId) return;
    el.promptInput.value = pending.shift();
    if (!pending.length) state.followups.delete(sessionId);
    scheduleDraft();
  }

  let draftTimer;
  const draftRevisions = new Map();
  let previousDraft = Promise.resolve();
  function flushDraft() {
    clearTimeout(draftTimer);
    if (!state.session) return previousDraft;
    const sid = state.session.id;
    const draft = el.promptInput.value;
    const followups = [...(state.followups.get(sid) || [])];
    const attachments = state.pendingAttachments.filter((file) => file.stored_path).map(
      ({ stored_path, name, kind, size, mime_type }) => ({ stored_path, name, kind, size, mime_type }));
    previousDraft = previousDraft.catch(() => {}).then(async () => {
      const result = await rpc("studio/session/draft", { session_id: sid, text: draft, followups, attachments,
        draft_revision: draftRevisions.get(sid) || 0 });
      if (Number.isInteger(result.draft_revision)) draftRevisions.set(sid, result.draft_revision);
    }).catch((error) => showAlert(error.message));
    return previousDraft;
  }
  function scheduleDraft() {
    clearTimeout(draftTimer);
    draftTimer = setTimeout(flushDraft, 350);
  }

  function beginTurn(sessionId) {
    const turn = { text: "", tools: [], plan: [], worker: null, sessionId, providers: new Set() };
    state.activeTurn = turn;
    el.btnStop.style.display = "inline-flex";
    el.btnSend.textContent = "Steer";
    renderSelectors();
    return turn;
  }

  async function sendPrompt() {
    if (!state.session) return;
    if (state.attachmentLoads || state.changingSession || state.configSaving) return;
    if (!state.activeTurn && state.session.execution_mode === "supervisor" && !state.session.supervisor?.model) {
      showAlert("Select a Supervisor model and effort before sending.");
      return;
    }
    const text = el.promptInput.value.trim();
    if (!text && !state.pendingAttachments.length) return;
    if (state.activeTurn) {
      if (!text || state.pendingAttachments.length) {
        showAlert("Send text to steer the worker. Attachments are kept for the next turn.", "info");
        return;
      }
      try {
        const result = await rpc("studio/worker/steer", { session_id: state.session.id, text });
        if (result.followup) queueFollowup(state.session.id, text);
        else showAlert("Steering message queued for the active Codex turn.", "info");
        el.promptInput.value = "";
      } catch (e) { showAlert(e.message); }
      scheduleDraft();
      return;
    }
    showAlert("");
    const attachments = state.pendingAttachments.slice();
    const context = {};
    if (state.ideContext.include_active && state.ideContext.active_file) context.active_file = state.ideContext.active_file;
    if (state.ideContext.include_selection && state.ideContext.selection) context.selection = state.ideContext.selection;
    if (state.ideContext.terminal_permitted && state.ideContext.terminal_output) {
      context.terminal_output = state.ideContext.terminal_output;
      context.terminal_permitted = true;
    }

    el.promptInput.value = "";
    resizePrompt();
    state.pendingAttachments = [];
    renderAttachmentChips();
    state.popup = { mode: null, items: [], selectedIndex: 0 };
    renderPopup();

    const turn = beginTurn(state.session.id);
    renderChat();

    try {
      const res = await rpc("studio/prompt", {
        session_id: turn.sessionId,
        text,
        attachments,
        context,
        blocking: false,
      });
      scheduleDraft();
      if (res && res.local && state.activeTurn === turn) {
        if (res.new_session) {
          selectConversation(res.new_session);
        }
        if (res.attachment) {
          state.pendingAttachments.push(res.attachment);
          renderAttachmentChips();
        }
        if (res.ui_action) handleUiAction(res.ui_action);
      }
    } catch (err) {
      if (state.activeTurn === turn) {
        state.activeTurn = null;
        el.btnStop.style.display = "none";
        el.btnSend.textContent = "Send";
      }
      if (state.session?.id === turn.sessionId) {
        if (!el.promptInput.value.trim()) el.promptInput.value = text;
        resizePrompt();
        state.pendingAttachments.unshift(...attachments);
        renderAttachmentChips();
        scheduleDraft();
      }
      showAlert(err.message, "err");
      renderChat();
    }
  }

  function handleUiAction(action) {
    if (!action) return;
    if (action.startsWith("open_tab:")) switchTab(action.split(":")[1]);
    else if (action === "open_history") openHistory();
    else if (action === "open_attach_picker") el.btnAttach.click();
  }

  async function cancelActiveTurn() {
    if (!state.session) return;
    try { await rpc("studio/cancel", { session_id: state.session.id }); } catch (e) { showAlert(e.message); }
  }

  function handleStudioEvent(ev) {
    if (!ev) return;
    if (ev.type === "account_update") {
      delete state.catalog.accounts?.codex;
      delete state.catalog.usage?.codex;
      delete state.catalog.quotas?.codex;
      renderQuotaStrip();
      renderUsageIfOpen();
      renderAccounts();
      return;
    }
    if (ev.type === "quota_update" && ev.usage) {
      mergeUsage(ev);
      renderQuotaStrip();
      renderUsageIfOpen();
      renderAccounts();
      return;
    }
    if (!state.session || (ev.session_id && ev.session_id !== state.session.id)) return;
    if (ev.type === "supervisor_update") {
      state.supervisor = ev;
      state.selectedTask = ev.task_id;
      renderChat();
      renderAgents();
    } else if (ev.type === "message_chunk") {
      if (state.activeTurn) {
        state.activeTurn.text = ev.final ? ev.text : (state.activeTurn.text ? state.activeTurn.text + "\n" + ev.text : ev.text);
        renderChat();
      }
    } else if (ev.type === "tool_call" && ev.tool_call) {
      if (state.activeTurn) {
        state.activeTurn.tools.push(ev.tool_call);
        renderChat();
      }
    } else if (ev.type === "plan_update") {
      if (state.activeTurn) {
        state.activeTurn.plan = ev.steps || [];
        renderChat();
      }
    } else if (ev.type === "worker_update" && ev.worker) {
      if (!state.activeTurn && ["worker-start", "worker-state"].includes(ev.event)) beginTurn(state.session.id);
      if (state.activeTurn) {
        state.activeTurn.worker = ev.worker;
        if (ev.worker.provider) state.activeTurn.providers.add(ev.worker.provider);
      }
      refreshWorkers();
      renderChat();
    } else if (ev.type === "approval_request") {
      if (!state.activeTurn) beginTurn(state.session.id);
      state.pendingApprovals.set(String(ev.approval_id), ev);
      renderApprovals();
      renderComposerStatus();
    } else if (ev.type === "approval_resolved") {
      state.pendingApprovals.delete(String(ev.approval_id));
      renderApprovals();
    } else if (ev.type === "followup_queued" && ev.text) {
      try { queueFollowup(state.session.id, ev.text); } catch (e) { showAlert(e.message); }
    } else if (ev.type === "error" || ev.type === "checkpoint") {
      showAlert(ev.text || "The task could not complete.", "err");
    } else if (ev.type === "diff_update" && ev.diff) {
      state.diff = ev.diff;
      renderDiff();
    } else if (ev.type === "turn_complete") {
      const finished = state.activeTurn;
      const sessionId = state.session.id;
      state.activeTurn = null;
      state.pendingApprovals.clear();
      el.btnStop.style.display = "none";
      el.btnSend.textContent = "Send";
      renderApprovals();
      if (ev.new_session) {
        selectConversation(ev.new_session);
      }
      if (ev.attachment) {
        state.pendingAttachments.push(ev.attachment);
        renderAttachmentChips();
      }
      if (ev.ui_action) handleUiAction(ev.ui_action);
      if (!ev.new_session) {
        rpc("studio/session/get", { session_id: sessionId }).then((r) => {
          if (state.session?.id !== sessionId) return;
          state.session = r.session;
          renderSelectors();
          renderChat();
        }).catch(() => renderChat());
      }
      if (!ev.local_command) {
        const used = [...(finished?.providers || [])];
        refreshUsage(true, used.length ? used : selectedUsageProviders());
      }
      restoreFollowup(sessionId);
      refreshWorkers();
      if (state.session?.execution_mode === "supervisor") refreshCheckpoints();
    }
  }

  async function refreshDiff() {
    try {
      state.diff = await rpc("studio/diff/get", {});
      renderDiff();
    } catch {}
  }

  async function refreshWorkers() {
    try {
      const r = await rpc("studio/worker/list", { session_id: state.session ? state.session.id : null });
      state.workers = r.workers || [];
      renderAgents();
    } catch {}
  }

  // Wire UI listeners
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.onclick = () => switchTab(b.dataset.tab);
    b.onkeydown = (event) => {
      const tabs = Array.from(document.querySelectorAll(".tab-btn"));
      const index = tabs.indexOf(b);
      const next = { ArrowLeft: (index - 1 + tabs.length) % tabs.length, ArrowRight: (index + 1) % tabs.length,
        Home: 0, End: tabs.length - 1 }[event.key];
      if (next !== undefined) {
        event.preventDefault();
        switchTab(tabs[next].dataset.tab);
        tabs[next].focus();
      }
    };
  });

  document.getElementById("btnNewSession").onclick = async () => {
    if (await changeConversation("studio/session/new", { title: "New Session" })) {
      switchTab("chat");
      el.promptInput.focus();
    }
  };

  document.getElementById("btnHistory").onclick = openHistory;
  document.getElementById("btnCloseHistory").onclick = closeHistory;
  el.historyDrawer.onclick = (ev) => { if (ev.target === el.historyDrawer) closeHistory(); };
  el.historySearch.oninput = renderHistory;
  el.chkArchived.onchange = renderHistory;

  document.getElementById("btnTheme").onclick = () => {
    const next = document.body.classList.contains("theme-light") ? "dark" : "light";
    applyTheme(next);
    if (state.initialized) {
      rpc("studio/settings/update", { settings: { studio: { theme: next } } }).then((data) => {
        state.settings = data;
      }).catch((err) => showAlert(err.message));
    }
  };

  async function saveSelection(updates, refresh = false) {
    if (!state.session || state.configSaving) return;
    const sessionId = state.session.id;
    const trigger = document.activeElement?.closest("[data-choice-for]");
    state.configSaving = true;
    renderSelectors();
    try {
      const r = await rpc("studio/session/config", { session_id: sessionId, updates });
      if (state.session?.id === sessionId) {
        state.session = r.session;
        if (refresh) refreshUsage(true, selectedUsageProviders());
      }
    } catch (err) {
      showAlert(err.message);
    } finally {
      state.configSaving = false;
      renderSelectors();
      if (trigger && document.activeElement === document.body) trigger.focus();
    }
  }

  el.modelSelect.onchange = () => {
    const val = el.modelSelect.value;
    if (state.session?.execution_mode === "supervisor") {
      const [, provider, family] = val.split(":");
      const model = (state.catalog.model_families || []).find((m) => m.provider === provider && m.family === family);
      if (!model) return;
      const effort = ["medium", "low", ...Object.keys(model.efforts)].find((e) => model.efforts[e]);
      saveSelection({ supervisor: { model: `${provider}:${model.efforts[effort]}:${effort}` } }, true);
      return;
    }
    if (val.startsWith("scope:")) saveSelection({ provider_scope: val.slice(6), model: null }, true);
    else if (val.startsWith("model:")) saveSelection({ model: val.slice(6), reasoning: null }, true);
  };
  el.reasoningSelect.onchange = () => {
    if (state.session?.execution_mode === "supervisor") {
      const [, provider, family] = el.modelSelect.value.split(":");
      const effort = el.reasoningSelect.value;
      const model = (state.catalog.model_families || []).find((m) => m.provider === provider && m.family === family);
      if (model?.efforts[effort]) saveSelection({ supervisor: { model: `${provider}:${model.efforts[effort]}:${effort}` } });
    } else saveSelection({ reasoning: el.reasoningSelect.value || null });
  };
  document.getElementById("modeStandard").onclick = () => saveSelection({ execution_mode: "standard" });
  document.getElementById("modeSupervisor").onclick = () => saveSelection({ execution_mode: "supervisor" });
  document.getElementById("optimizationProfile").onchange = (event) =>
    saveSelection({ supervisor: { profile: event.target.value } });
  el.permSelect.onchange = () => saveSelection({ permission_mode: el.permSelect.value });

  document.querySelectorAll("[data-choice-for]").forEach((button) => {
    button.onclick = () => openChoices(button);
  });
  document.getElementById("choiceClose").onclick = closeChoices;
  el.choiceDialog.addEventListener("click", (event) => {
    if (event.target === el.choiceDialog) closeChoices();
  });
  el.choiceDialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    closeChoices();
  });
  el.choiceDialog.addEventListener("keydown", (event) => {
    if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
    const items = Array.from(el.choiceOptions.querySelectorAll("button:not(:disabled)"));
    if (!items.length) return;
    const focused = items.indexOf(document.activeElement);
    const index = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 :
      focused === -1 ? (event.key === "ArrowUp" ? items.length - 1 : 0) :
      (focused + (event.key === "ArrowUp" ? -1 : 1) + items.length) % items.length;
    event.preventDefault();
    items[index].focus();
  });
  window.addEventListener("resize", () => {
    positionChoices();
    positionPopup();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && el.historyDrawer.classList.contains("open")) closeHistory();
  });

  el.btnSend.onclick = sendPrompt;
  el.btnStop.onclick = cancelActiveTurn;

  el.btnAttach.onclick = () => {
    if (vscodeApi || typeof window.__rzaIntelliJSend === "function") {
      hostAction("pickAttachment", {});
    } else {
      el.hiddenFileInput.click();
    }
  };
  el.hiddenFileInput.onchange = () => {
    Array.from(el.hiddenFileInput.files || []).forEach(addBlobAttachment);
    el.hiddenFileInput.value = "";
  };

  el.btnAddActiveFile.onclick = () => {
    hostAction("requestIdeContext", {});
    state.ideContext.include_active = true;
    if (state.ideContext.selection) state.ideContext.include_selection = true;
    renderContextChips();
  };

  // Drag & drop + Clipboard image paste
  el.composerWrap.addEventListener("dragover", (e) => {
    if (!Array.from(e.dataTransfer?.types || []).includes("Files")) return;
    e.preventDefault();
    el.composerWrap.classList.add("drag-over");
  });
  el.composerWrap.addEventListener("dragleave", (e) => {
    if (!e.relatedTarget || !el.composerWrap.contains(e.relatedTarget)) el.composerWrap.classList.remove("drag-over");
  });
  el.composerWrap.addEventListener("drop", (e) => {
    e.preventDefault();
    el.composerWrap.classList.remove("drag-over");
    Array.from(e.dataTransfer.files || []).forEach(addBlobAttachment);
  });

  el.promptInput.addEventListener("paste", (e) => {
    const items = (e.clipboardData && e.clipboardData.items) || [];
    for (const item of items) {
      if (item.kind === "file") {
        const file = item.getAsFile();
        if (file) {
          e.preventDefault();
          addBlobAttachment(file);
        }
      }
    }
  });

  el.promptInput.addEventListener("input", () => { updatePopupFromInput(); scheduleDraft(); });
  el.promptInput.addEventListener("blur", (event) => {
    if (event.relatedTarget && el.popupMenu.contains(event.relatedTarget)) return;
    if (event.relatedTarget) {
      suggestionsRevision++;
      state.popup = { mode: null, items: [], selectedIndex: 0 };
      renderPopup();
    }
  });
  el.promptInput.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (state.popup.mode && state.popup.items.length) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        state.popup.selectedIndex = (state.popup.selectedIndex + 1) % state.popup.items.length;
        renderPopup();
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        state.popup.selectedIndex = (state.popup.selectedIndex - 1 + state.popup.items.length) % state.popup.items.length;
        renderPopup();
        return;
      }
      if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        acceptPopupItem(state.popup.selectedIndex);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        suggestionsRevision++;
        state.popup = { mode: null, items: [], selectedIndex: 0 };
        renderPopup();
        return;
      }
    }
    if (e.key === "Enter" && (!e.shiftKey || e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      sendPrompt();
    }
  });

  // Boot
  async function boot() {
    try {
      const data = await rpc("studio/initialize", state.session ? { session_id: state.session.id } : {});
      state.initialized = true;
      state.projectRoot = data.project_root || data.cwd || "";
      state.session = data.session;
      if (state.session) {
        draftRevisions.set(state.session.id, state.session.draft_revision || 0);
        el.promptInput.value = state.session.draft || "";
        state.pendingAttachments = state.session.draft_attachments || [];
        renderAttachmentChips();
        if (state.session.followups?.length) state.followups.set(state.session.id, state.session.followups);
      }
      state.sessions = data.sessions || [];
      mergeUsage(data.catalog || {});
      state.permissionModes = data.permission_modes || [];
      state.slashCommands = data.slash_commands || [];
      state.settings = data.settings;
      state.diff = data.diff || state.diff;
      state.workers = data.workers || [];
      const running = state.workers.find((worker) => worker.active && worker.session_id === state.session?.id);
      if (running) {
        const turn = beginTurn(state.session.id);
        turn.worker = running;
        turn.providers.add(running.provider);
      }
      el.projectLabel.title = state.projectRoot;
      el.projectLabel.textContent = state.projectRoot.split(/[/\\]/).filter(Boolean).pop() || "Workspace";
      switchTab("chat");
      if (state.settings && state.settings.studio && state.settings.studio.theme) {
        applyTheme(state.settings.studio.theme);
      }
      renderQuotaStrip();
      renderSelectors();
      renderContextChips();
      renderChat();
      renderDiff();
      renderAgents();
      hostAction("ready", {});
      refreshUsage(true);
    } catch (err) {
      el.projectLabel.textContent = "Backend unavailable";
      showAlert("Failed to connect to Relay AI Studio backend: " + err.message, "err");
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshUsage(false);
  });
  setInterval(() => {
    if (!document.hidden && state.initialized) {
      renderQuotaStrip();
      renderUsageIfOpen();
      refreshUsage(false);
    }
  }, 60000);
  boot();
})();
