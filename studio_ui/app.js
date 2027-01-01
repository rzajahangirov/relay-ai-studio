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
        if (ln.startsWith("+")) return '<span style="color:var(--rza-ok)">' + ln + "</span>";
        if (ln.startsWith("-")) return '<span style="color:var(--rza-err)">' + ln + "</span>";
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
        html += "<hr style='border:none;border-top:1px solid var(--rza-border);margin:6px 0;'/>";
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

  function applyTheme(mode, palette) {
    state.theme = mode || "auto";
    document.body.classList.remove("theme-light", "theme-dark");
    if (mode === "light") document.body.classList.add("theme-light");
    else if (mode === "dark") document.body.classList.add("theme-dark");
    if (palette && typeof palette === "object") {
      Object.entries(palette).forEach(([k, v]) => {
        if (k.startsWith("--rza-")) document.documentElement.style.setProperty(k, v);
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
    if (tab === "agents") refreshWorkers();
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
    const s = state.session || {};
    const scope = s.provider_scope || "auto";
    const families = state.catalog.model_families || (state.catalog.models || []).map((m) => ({
      ...m, family: m.slug, efforts: Object.fromEntries(m.efforts.map((effort) => [effort, m.slug])),
    }));
    const [provider, slug, modelEffort] = (s.model || "").split(":");
    const selected = families.find((family) => family.provider === provider &&
      (family.family === slug || Object.values(family.efforts).includes(slug)));
    let mHtml = `<optgroup label="Routing Modes">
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
      : s.model ? "unavailable" : `scope:${scope}`;

    const eligible = selected ? [selected] : s.model ? []
      : families.filter((m) => ["auto", m.provider, m.group].includes(scope));
    const verified = new Set(eligible.flatMap((m) => Object.keys(m.efforts)));
    const order = state.catalog.effort_order || ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"];
    const efforts = order.filter((effort) => verified.has(effort));
    const savedEffort = s.effort_auto ? "" : s.reasoning || modelEffort || "";
    const effortLabel = (value) => value === "xhigh" ? "XHigh" : value[0].toUpperCase() + value.slice(1);
    el.reasoningSelect.innerHTML = `<option value="">Auto</option>` +
      efforts.map((e) => `<option value="${esc(e)}">${esc(effortLabel(e))}</option>`).join("") +
      (savedEffort && !verified.has(savedEffort) ? `<option value="unavailable" disabled>${esc(savedEffort)} (unavailable)</option>` : "");
    el.reasoningSelect.value = savedEffort && !verified.has(savedEffort) ? "unavailable" : savedEffort;
    el.reasoningSelect.disabled = !efforts.length;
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
      button.innerHTML = `<small>${esc(button.dataset.label)}</small><span>${esc(label)}</span>`;
      button.title = `${button.dataset.label}: ${label}`;
      button.disabled = !state.session || state.configSaving || select.disabled;
    });
    renderComposerStatus();
  }

  let choiceTrigger = null;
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
        el.choiceDialog.close();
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
    document.getElementById("cancelFullAccess").onclick = () => el.choiceDialog.close();
    document.getElementById("confirmFullAccess").onclick = () => {
      el.choiceDialog.close();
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
        `<span class="chip" style="${active ? "border-color:var(--rza-accent);background:var(--rza-accent-soft)" : ""}">` +
        `<span class="chip-name" title="${esc(state.ideContext.active_file)}">@active: ${esc(state.ideContext.active_file.split(/[\\/]/).pop())}</span>` +
        `<button class="chip-x" data-toggle-ctx="include_active">${active ? "✓" : "+"}</button></span>`
      );
    }
    if (state.ideContext.selection) {
      const sel = state.ideContext.include_selection;
      chips.push(
        `<span class="chip" style="${sel ? "border-color:var(--rza-accent);background:var(--rza-accent-soft)" : ""}">` +
        `<span class="chip-name">@selection (${state.ideContext.selection.split("\n").length} lines)</span>` +
        `<button class="chip-x" data-toggle-ctx="include_selection">${sel ? "✓" : "+"}</button></span>`
      );
    }
    if (state.ideContext.terminal_output) {
      const term = state.ideContext.terminal_permitted;
      chips.push(
        `<span class="chip" style="${term ? "border-color:var(--rza-accent);background:var(--rza-accent-soft)" : ""}">` +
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
        <div style="white-space:pre-wrap;font-family:var(--rza-mono);font-size:11px;">${esc(ap.text)}</div>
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
    const reviewedSet = new Set((state.session && state.session.reviewed_files) || []);

    let html = `<div class="header-row">
      <div><strong>Code Review</strong> <span class="muted">${esc(d.summary || "")}</span></div>
      <button class="btn btn-sm" id="btnRefreshDiff">Refresh Diff</button>
    </div>`;

    if (!count) {
      html += `<div class="card"><span class="muted">${esc(d.summary || "No uncommitted workspace changes.")}</span></div>`;
    } else {
      html += d.files.map((f) => {
        const isRev = reviewedSet.has(f.path);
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
              <strong style="font-family:var(--rza-mono);font-size:11.5px;overflow:hidden;text-overflow:ellipsis;">${esc(f.path)}</strong>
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
        const res = await rpc("studio/diff/mark_reviewed", {
          session_id: state.session.id,
          path: b.dataset.reviewFile,
          reviewed: b.dataset.reviewed === "1",
        });
        state.session.reviewed_files = res.reviewed_files;
        renderDiff();
      };
    });
    el.diffContainer.querySelectorAll("[data-revert-file]").forEach((b) => {
      b.onclick = async () => {
        try {
          const res = await rpc("studio/diff/revert_file", { path: b.dataset.revertFile });
          state.diff = res.diff;
          renderDiff();
        } catch (err) { showAlert(err.message); }
      };
    });
    el.diffContainer.querySelectorAll("[data-revert-hunk]").forEach((b) => {
      b.onclick = async () => {
        try {
          const res = await rpc("studio/diff/revert_hunk", {
            path: b.dataset.revertHunk,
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
        </div>`;
      }).join("");
    }
    el.agentsContainer.innerHTML = html;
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
          <div class="field"><label>Custom Deny Path Globs (comma-separated, layered on mandatory security)</label>
            <input id="setDenyGlobs" class="compact-input" value="${esc(((sp.custom_rules || {}).deny_paths || []).join(", "))}" placeholder="e.g. deploy/**, infra/**" />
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

      <div class="card">
        <div class="card-title"><span>Installed Skills (${skills.length}) & MCP Servers (${mcps.length})</span></div>
        <div class="muted">Read-only inspection. Remote MCP connectors stay disabled inside isolated RzaAI workers for safety.</div>
        <div class="chip-row">${skills.map((s) => `<span class="chip">${esc(s.name)} <span class="muted">${esc(s.scope)}</span></span>`).join("") || '<span class="muted">No skills detected.</span>'}</div>
        <div class="chip-row">${mcps.map((m) => `<span class="chip">MCP: ${esc(m.name)} <span class="muted">${esc(m.source)}</span></span>`).join("") || '<span class="muted">No MCP servers detected.</span>'}</div>
      </div>
    `;
    document.getElementById("setDefProv").value = sp.default_provider || "auto";
    document.getElementById("setDefPerm").value = sp.default_permission_mode || "ask";
    document.getElementById("setTheme").value = sp.theme || "auto";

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
        const res = await rpc("studio/session/delete", { session_id: btn.dataset.delSess });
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
    const scope = state.session?.provider_scope || "auto";
    const blocked = selected?.unavailable_agy &&
      (scope.startsWith("agy") || state.session?.model?.startsWith("agy:"));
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
      el.promptInput.value = draft?.text || "";
      state.pendingAttachments = draft?.attachments || [];
      state.popup = { mode: null, items: [], selectedIndex: 0 };
      renderPopup();
      resizePrompt();
      showAlert("");
    }
    state.session = session;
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
    showAlert("Follow-up saved. Review it in the composer when the current turn ends.", "info");
  }

  function restoreFollowup(sessionId) {
    const pending = state.followups.get(sessionId);
    if (!pending?.length || el.promptInput.value.trim() || state.session?.id !== sessionId) return;
    el.promptInput.value = pending.shift();
    if (!pending.length) state.followups.delete(sessionId);
  }

  function beginTurn(sessionId) {
    const turn = { text: "", tools: [], plan: [], worker: null, sessionId, providers: new Set() };
    state.activeTurn = turn;
    el.btnStop.style.display = "inline-flex";
    el.btnSend.textContent = "Steer";
    return turn;
  }

  async function sendPrompt() {
    if (!state.session) return;
    if (state.attachmentLoads || state.changingSession || state.configSaving) return;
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
    if (ev.type === "quota_update" && ev.usage) {
      mergeUsage(ev);
      renderQuotaStrip();
      renderUsageIfOpen();
      return;
    }
    if (!state.session || (ev.session_id && ev.session_id !== state.session.id)) return;
    if (ev.type === "message_chunk") {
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
    }
  }

  el.modelSelect.onchange = () => {
    const val = el.modelSelect.value;
    if (val.startsWith("scope:")) saveSelection({ provider_scope: val.slice(6), model: null }, true);
    else if (val.startsWith("model:")) saveSelection({ model: val.slice(6), reasoning: null }, true);
  };
  el.reasoningSelect.onchange = () => saveSelection({ reasoning: el.reasoningSelect.value || null });
  el.permSelect.onchange = () => saveSelection({ permission_mode: el.permSelect.value });

  document.querySelectorAll("[data-choice-for]").forEach((button) => {
    button.onclick = () => openChoices(button);
  });
  document.getElementById("choiceClose").onclick = () => el.choiceDialog.close();
  el.choiceDialog.addEventListener("click", (event) => {
    if (event.target === el.choiceDialog) el.choiceDialog.close();
  });
  el.choiceDialog.addEventListener("close", () => {
    choiceTrigger?.setAttribute("aria-expanded", "false");
    choiceTrigger?.focus();
    choiceTrigger = null;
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

  el.promptInput.addEventListener("input", updatePopupFromInput);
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
      showAlert("Failed to connect to Rza AI Orchestrator backend: " + err.message, "err");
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
