(() => {
  const state = {
    runs: new Map(),
    selectedRunId: null,
    filter: "all",
    searchQuery: "",
    mobileTab: "live",
    events: [],
    ws: null,
    reconnectDelay: 1000,
    pingTimer: null,
    elapsedTimer: null,
  };

  const els = {
    toastRoot: document.getElementById("toast-root"),
    authView: document.getElementById("auth-view"),
    appView: document.getElementById("app-view"),
    loginForm: document.getElementById("login-form"),
    tokenInput: document.getElementById("token-input"),
    toggleTokenBtn: document.getElementById("toggle-token-btn"),
    loginSubmitBtn: document.getElementById("login-submit-btn"),
    loginError: document.getElementById("login-error"),
    logoutBtn: document.getElementById("logout-btn"),
    pairPhoneBtn: document.getElementById("pair-phone-btn"),
    pairModal: document.getElementById("pair-modal"),
    pairModalClose: document.getElementById("pair-modal-close"),
    pairCodeValue: document.getElementById("pair-code-value"),
    pairCodeTimer: document.getElementById("pair-code-timer"),
    pairCopyCodeBtn: document.getElementById("pair-copy-code-btn"),
    pairCopyLinkBtn: document.getElementById("pair-copy-link-btn"),
    pairRefreshBtn: document.getElementById("pair-refresh-btn"),
    pairConnectionInfo: document.getElementById("pair-connection-info"),
    wsPill: document.getElementById("ws-pill"),
    wsPillText: document.getElementById("ws-pill-text"),
    adapterPill: document.getElementById("adapter-pill"),
    activeCount: document.getElementById("active-count"),
    kpiActive: document.getElementById("kpi-active"),
    kpiTotal: document.getElementById("kpi-total"),
    kpiTokens: document.getElementById("kpi-tokens"),
    kpiTps: document.getElementById("kpi-tps"),
    tabHistoryCount: document.getElementById("tab-history-count"),
    tabEventsCount: document.getElementById("tab-events-count"),
    startRunForm: document.getElementById("start-run-form"),
    startRunBtn: document.getElementById("start-run-btn"),
    promptInput: document.getElementById("prompt-input"),
    modelInput: document.getElementById("model-input"),
    activeControls: document.getElementById("active-controls"),
    activeRunLabel: document.getElementById("active-run-label"),
    activeElapsed: document.getElementById("active-elapsed"),
    stopRunBtn: document.getElementById("stop-run-btn"),
    cancelRunBtn: document.getElementById("cancel-run-btn"),
    liveStatusPill: document.getElementById("live-status-pill"),
    copyOutputBtn: document.getElementById("copy-output-btn"),
    liveEmpty: document.getElementById("live-empty"),
    liveDetail: document.getElementById("live-detail"),
    liveRunId: document.getElementById("live-run-id"),
    liveModel: document.getElementById("live-model"),
    liveTokens: document.getElementById("live-tokens"),
    liveDuration: document.getElementById("live-duration"),
    livePromptWrap: document.getElementById("live-prompt-wrap"),
    livePrompt: document.getElementById("live-prompt"),
    liveErrorBox: document.getElementById("live-error-box"),
    liveStreamIndicator: document.getElementById("live-stream-indicator"),
    liveOutput: document.getElementById("live-output"),
    historySearch: document.getElementById("history-search"),
    historyList: document.getElementById("history-list"),
    clearHistoryBtn: document.getElementById("clear-history-btn"),
    eventLog: document.getElementById("event-log"),
    eventCount: document.getElementById("event-count"),
  };

  function showToast(message, variant = "info") {
    const el = document.createElement("div");
    el.className = `toast toast-${variant}`;
    el.textContent = message;
    els.toastRoot.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.2s ease";
      setTimeout(() => el.remove(), 220);
    }, 3200);
  }

  function statusClass(status) {
    return `pill pill-${status || "muted"}`;
  }

  function formatDuration(ms) {
    if (ms === null || ms === undefined) return "—";
    if (ms < 1000) return `${ms}ms`;
    return `${(ms / 1000).toFixed(1)}s`;
  }

  function computeElapsedMs(run) {
    if (!run) return null;
    if (run.duration_ms !== null && run.duration_ms !== undefined) return run.duration_ms;
    if (!run.started_at) return null;
    const start = new Date(run.started_at).getTime();
    if (Number.isNaN(start)) return null;
    return Math.max(0, Date.now() - start);
  }

  function shortTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? iso : d.toLocaleTimeString();
  }

  function sortedRuns() {
    return Array.from(state.runs.values()).sort((a, b) =>
      (b.updated_at || "").localeCompare(a.updated_at || "")
    );
  }

  function getActiveRuns() {
    return sortedRuns().filter((r) => r.status === "running" || r.status === "queued");
  }

  function applyMobileTab() {
    document.querySelectorAll(".mobile-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === state.mobileTab);
    });
    document.querySelectorAll("[data-mobile-panel]").forEach((panel) => {
      panel.classList.toggle("mobile-hidden", panel.dataset.mobilePanel !== state.mobileTab);
    });
  }

  function updateElapsedTick() {
    const active = getActiveRuns();
    if (active.length > 0) {
      const ms = computeElapsedMs(active[0]);
      els.activeElapsed.textContent = formatDuration(ms);
    }
    const selected = state.selectedRunId ? state.runs.get(state.selectedRunId) : null;
    if (selected && (selected.status === "running" || selected.status === "queued")) {
      const ms = computeElapsedMs(selected);
      els.liveDuration.textContent = formatDuration(ms);
      if (ms && ms > 100 && selected.token_count > 0) {
        els.kpiTps.textContent = `${(selected.token_count / (ms / 1000)).toFixed(1)} tok/s`;
      }
    }
  }

  function renderAll() {
    const all = sortedRuns();
    const active = getActiveRuns();

    els.activeCount.textContent = `${active.length} active`;
    els.activeCount.className = active.length > 0 ? "pill pill-running" : "pill pill-muted";
    els.kpiActive.textContent = String(active.length);
    els.kpiTotal.textContent = String(all.length);
    els.tabHistoryCount.textContent = String(all.length);

    if (active.length > 0) {
      const top = active[0];
      els.activeControls.classList.remove("hidden");
      els.activeRunLabel.textContent = top.run_id;
      els.activeElapsed.textContent = formatDuration(computeElapsedMs(top));
      els.stopRunBtn.dataset.runId = top.run_id;
      els.cancelRunBtn.dataset.runId = top.run_id;
    } else {
      els.activeControls.classList.add("hidden");
    }

    if (!state.selectedRunId || !state.runs.has(state.selectedRunId)) {
      state.selectedRunId = all.length > 0 ? all[0].run_id : null;
    }

    renderLiveDetail();
    renderHistory();
  }

  function renderLiveDetail() {
    const run = state.selectedRunId ? state.runs.get(state.selectedRunId) : null;
    if (!run) {
      els.liveEmpty.classList.remove("hidden");
      els.liveDetail.classList.add("hidden");
      els.copyOutputBtn.classList.add("hidden");
      els.liveStatusPill.textContent = "Idle";
      els.liveStatusPill.className = "pill pill-muted";
      els.kpiTokens.textContent = "0";
      els.kpiTps.textContent = "—";
      return;
    }

    const isStreaming = run.status === "running" || run.status === "queued";
    const elapsedMs = computeElapsedMs(run);

    els.liveEmpty.classList.add("hidden");
    els.liveDetail.classList.remove("hidden");
    els.copyOutputBtn.classList.toggle("hidden", !run.output);

    els.liveStatusPill.textContent = run.status;
    els.liveStatusPill.className = statusClass(run.status);

    els.liveRunId.textContent = run.run_id;
    els.liveModel.textContent = run.model || "default";
    els.liveTokens.textContent = String(run.token_count || 0);
    els.liveDuration.textContent = formatDuration(elapsedMs);
    els.kpiTokens.textContent = String(run.token_count || 0);

    if (elapsedMs && elapsedMs > 50 && run.token_count > 0) {
      els.kpiTps.textContent = `${(run.token_count / (elapsedMs / 1000)).toFixed(1)} tok/s`;
    } else {
      els.kpiTps.textContent = "—";
    }

    if (run.prompt) {
      els.livePromptWrap.classList.remove("hidden");
      els.livePrompt.textContent = run.prompt;
    } else {
      els.livePromptWrap.classList.add("hidden");
    }

    if (run.error) {
      els.liveErrorBox.classList.remove("hidden");
      els.liveErrorBox.textContent = run.error;
    } else {
      els.liveErrorBox.classList.add("hidden");
    }

    els.liveStreamIndicator.classList.toggle("hidden", !isStreaming);
    els.liveOutput.classList.toggle("streaming", isStreaming);
    els.liveOutput.textContent = run.output || (isStreaming ? "" : "(no output yet)");
    els.liveOutput.scrollTop = els.liveOutput.scrollHeight;
  }

  function renderHistory() {
    const all = sortedRuns();
    const q = state.searchQuery.trim().toLowerCase();
    const filtered = all.filter((run) => {
      const matchesFilter =
        state.filter === "all" ||
        (state.filter === "running" && (run.status === "running" || run.status === "queued")) ||
        (state.filter === "stopped" && (run.status === "stopped" || run.status === "cancelled")) ||
        run.status === state.filter;
      if (!matchesFilter) return false;
      if (!q) return true;
      const haystack = `${run.run_id} ${run.model || ""} ${run.prompt || ""} ${run.output || ""} ${run.error || ""}`.toLowerCase();
      return haystack.includes(q);
    });

    els.historyList.innerHTML = "";
    if (filtered.length === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = q ? "No runs match your search." : "No matching runs.";
      els.historyList.appendChild(empty);
      return;
    }

    for (const run of filtered) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `history-item${run.run_id === state.selectedRunId ? " selected" : ""}`;
      btn.addEventListener("click", () => {
        state.selectedRunId = run.run_id;
        state.mobileTab = "live";
        applyMobileTab();
        renderAll();
      });

      const top = document.createElement("div");
      top.className = "history-top";

      const idSpan = document.createElement("span");
      idSpan.className = "mono small truncate";
      idSpan.textContent = run.run_id;

      const badge = document.createElement("span");
      badge.className = statusClass(run.status);
      badge.textContent = run.status;

      top.append(idSpan, badge);

      const preview = document.createElement("div");
      preview.className = "history-preview";
      preview.textContent = run.prompt || run.output || run.error || "(no preview)";

      const meta = document.createElement("div");
      meta.className = "small muted tabular";
      meta.textContent = `${run.model || "default"} · ${run.token_count || 0} tok · ${shortTime(run.updated_at)}`;

      btn.append(top, preview, meta);
      els.historyList.appendChild(btn);
    }
  }

  function appendEventLog(evt) {
    state.events.unshift(evt);
    if (state.events.length > 80) state.events.pop();
    els.eventCount.textContent = `${state.events.length} events`;
    els.tabEventsCount.textContent = String(state.events.length);

    const placeholder = els.eventLog.querySelector(".event-empty");
    if (placeholder) placeholder.remove();

    const li = document.createElement("li");
    const extra = evt.token ? ` "${evt.token}"` : evt.error ? ` ${evt.error}` : "";
    li.textContent = `[${shortTime(evt.timestamp)}] ${evt.event_type} (${evt.run_id})${extra}`;
    els.eventLog.prepend(li);
    while (els.eventLog.children.length > 80) {
      els.eventLog.removeChild(els.eventLog.lastChild);
    }
  }

  function setWsStatus(label, cssClass) {
    els.wsPillText.textContent = label;
    els.wsPill.className = cssClass;
  }

  function connectWebSocket() {
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }

    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${window.location.host}/ws/events`);
    state.ws = ws;

    ws.addEventListener("open", () => {
      state.reconnectDelay = 1000;
      setWsStatus("Live", "pill pill-live");
      clearInterval(state.pingTimer);
      state.pingTimer = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) ws.send("ping");
      }, 25000);
    });

    ws.addEventListener("message", (msg) => {
      try {
        const data = JSON.parse(msg.data);
        if (data.type === "snapshot") {
          state.runs.clear();
          for (const r of data.runs || []) {
            state.runs.set(r.run_id, r);
          }
          if (data.adapter) {
            els.adapterPill.textContent = `${data.adapter.adapter}: ${data.adapter.status}`;
          }
          renderAll();
        } else if (data.type === "event" && data.run) {
          state.runs.set(data.run.run_id, data.run);
          if (data.run.status === "running" || data.run.status === "queued") {
            state.selectedRunId = data.run.run_id;
          }
          if (data.event) appendEventLog(data.event);
          renderAll();
        } else if (data.type === "history_cleared") {
          for (const [id, run] of Array.from(state.runs.entries())) {
            if (run.status !== "running" && run.status !== "queued") {
              state.runs.delete(id);
            }
          }
          renderAll();
        }
      } catch (err) {
        console.error("Failed to parse WS message:", err);
      }
    });

    ws.addEventListener("close", (ev) => {
      clearInterval(state.pingTimer);
      if (ev.code === 4401) {
        showAuth("Session expired. Please sign in again.");
        return;
      }
      setWsStatus("Reconnecting...", "pill pill-stopped");
      setTimeout(() => {
        if (!els.appView.classList.contains("hidden")) {
          connectWebSocket();
        }
      }, state.reconnectDelay);
      state.reconnectDelay = Math.min(state.reconnectDelay * 2, 10000);
    });
  }

  function showAuth(notice = "") {
    if (state.ws) {
      state.ws.close();
      state.ws = null;
    }
    clearInterval(state.elapsedTimer);
    els.appView.classList.add("hidden");
    els.authView.classList.remove("hidden");
    if (notice) {
      els.loginError.textContent = notice;
      els.loginError.classList.remove("hidden");
    } else {
      els.loginError.classList.add("hidden");
    }
    els.tokenInput.focus();
  }

  function showApp() {
    els.authView.classList.add("hidden");
    els.appView.classList.remove("hidden");
    applyMobileTab();
    clearInterval(state.elapsedTimer);
    state.elapsedTimer = setInterval(updateElapsedTick, 250);
    connectWebSocket();
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    if (resp.status === 401) {
      showAuth("Authentication required.");
      throw new Error("Unauthorized");
    }
    if (!resp.ok) {
      const body = await resp.json().catch(() => ({}));
      throw new Error(body.detail || `Request failed (${resp.status})`);
    }
    return resp.json();
  }

  els.toggleTokenBtn.addEventListener("click", () => {
    els.tokenInput.type = els.tokenInput.type === "password" ? "text" : "password";
    els.tokenInput.focus();
  });

  els.loginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    els.loginError.classList.add("hidden");
    const token = els.tokenInput.value.trim();
    if (!token) return;
    els.loginSubmitBtn.disabled = true;
    els.loginSubmitBtn.textContent = "Connecting...";
    try {
      const resp = await fetch("/api/auth/login", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({}));
        throw new Error(body.detail || "Invalid access token");
      }
      els.tokenInput.value = "";
      els.tokenInput.type = "password";
      showApp();
      showToast("Connected to Rynlo Remote", "success");
    } catch (err) {
      els.loginError.textContent = err.message;
      els.loginError.classList.remove("hidden");
    } finally {
      els.loginSubmitBtn.disabled = false;
      els.loginSubmitBtn.textContent = "Connect to Laptop";
    }
  });

  els.logoutBtn.addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
    showAuth();
    showToast("Signed out", "info");
  });

  document.querySelectorAll(".quick-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      els.promptInput.value = chip.dataset.prompt || "";
      els.promptInput.focus();
    });
  });

  els.promptInput.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      if (e.repeat || els.startRunBtn.disabled) return;
      els.startRunForm.requestSubmit();
    }
  });

  els.startRunForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const prompt = els.promptInput.value.trim();
    const model = els.modelInput.value.trim() || null;
    els.startRunBtn.disabled = true;
    try {
      const data = await apiFetch("/api/runs/start", {
        method: "POST",
        body: JSON.stringify({ prompt, model }),
      });
      state.selectedRunId = data.run_id;
      els.promptInput.value = "";
      showToast(`Started run ${data.run_id}`, "success");
    } catch (err) {
      showToast(`Start failed: ${err.message}`, "error");
    } finally {
      els.startRunBtn.disabled = false;
    }
  });

  els.stopRunBtn.addEventListener("click", async () => {
    const runId = els.stopRunBtn.dataset.runId;
    if (!runId) return;
    try {
      await apiFetch(`/api/runs/${encodeURIComponent(runId)}/stop`, { method: "POST" });
      showToast(`Stopped ${runId}`, "warn");
    } catch (err) {
      showToast(`Stop failed: ${err.message}`, "error");
    }
  });

  els.cancelRunBtn.addEventListener("click", async () => {
    const runId = els.cancelRunBtn.dataset.runId;
    if (!runId) return;
    try {
      await apiFetch(`/api/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" });
      showToast(`Cancelled ${runId}`, "warn");
    } catch (err) {
      showToast(`Cancel failed: ${err.message}`, "error");
    }
  });

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    if (!ok) throw new Error("copy failed");
  }

  els.copyOutputBtn.addEventListener("click", async () => {
    const run = state.selectedRunId ? state.runs.get(state.selectedRunId) : null;
    if (!run || !run.output) return;
    try {
      await copyText(run.output);
      showToast("Output copied to clipboard", "success");
    } catch {
      showToast("Clipboard access unavailable", "error");
    }
  });

  els.clearHistoryBtn.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/runs", { method: "DELETE" });
      showToast(`Cleared ${res.deleted || 0} finished run(s)`, "info");
    } catch (err) {
      showToast(`Clear failed: ${err.message}`, "error");
    }
  });

  els.historySearch.addEventListener("input", () => {
    state.searchQuery = els.historySearch.value;
    renderHistory();
  });

  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll(".chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      state.filter = chip.dataset.filter;
      renderHistory();
    });
  });

  document.querySelectorAll(".mobile-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      state.mobileTab = tab.dataset.tab;
      applyMobileTab();
    });
  });

  let pairTimerHandle = null;
  let currentPairData = null;

  function closePairModal() {
    els.pairModal.classList.add("hidden");
    if (pairTimerHandle) {
      clearInterval(pairTimerHandle);
      pairTimerHandle = null;
    }
  }

  async function refreshPairCode() {
    els.pairCodeValue.textContent = "...";
    els.pairCodeTimer.textContent = "Generating code...";
    try {
      const data = await apiFetch("/api/auth/pair-code", { method: "POST" });
      currentPairData = data;
      els.pairCodeValue.textContent = data.formatted_code;

      let remaining = data.expires_in || 300;
      const updateTimer = () => {
        if (remaining <= 0) {
          els.pairCodeTimer.textContent = "Expired — click New Code";
          if (pairTimerHandle) clearInterval(pairTimerHandle);
          return;
        }
        const m = Math.floor(remaining / 60);
        const s = String(remaining % 60).padStart(2, "0");
        els.pairCodeTimer.textContent = `Single-use · expires in ${m}:${s}`;
        remaining -= 1;
      };
      if (pairTimerHandle) clearInterval(pairTimerHandle);
      updateTimer();
      pairTimerHandle = setInterval(updateTimer, 1000);

      const isLocalOrigin = ["127.0.0.1", "localhost", "::1", "[::1]"].includes(window.location.hostname);
      const isTailscaleBind = Boolean(
        data.bind_host && (data.bind_host.startsWith("100.") || data.bind_host.toLowerCase().startsWith("fd7a:"))
      );
      const isLocalBind = !isTailscaleBind;
      els.pairCopyLinkBtn.classList.toggle("hidden", isLocalOrigin && isLocalBind);
      els.pairConnectionInfo.classList.remove("hidden");
      if (isLocalBind) {
        const quickCmd = `cloudflared tunnel --url http://127.0.0.1:${data.port}`;
        els.pairConnectionInfo.innerHTML = "";
        const label = document.createElement("span");
        label.textContent = "Running locally (127.0.0.1). Open your tunnel URL on your phone and enter the 6-digit code, or start a Quick Tunnel:";
        const codeEl = document.createElement("code");
        codeEl.textContent = quickCmd;
        els.pairConnectionInfo.appendChild(label);
        els.pairConnectionInfo.appendChild(codeEl);
      } else {
        els.pairConnectionInfo.innerHTML = "";
        const label = document.createElement("span");
        label.textContent = `Tailscale tunnel active on http://${data.bind_host}:${data.port}`;
        els.pairConnectionInfo.appendChild(label);
      }
    } catch (err) {
      els.pairCodeValue.textContent = "Error";
      els.pairCodeTimer.textContent = err.message;
    }
  }

  els.pairPhoneBtn.addEventListener("click", () => {
    els.pairModal.classList.remove("hidden");
    refreshPairCode();
  });

  els.pairModalClose.addEventListener("click", closePairModal);
  els.pairModal.addEventListener("click", (e) => {
    if (e.target === els.pairModal) closePairModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !els.pairModal.classList.contains("hidden")) {
      closePairModal();
    }
  });

  els.pairRefreshBtn.addEventListener("click", refreshPairCode);

  els.pairCopyCodeBtn.addEventListener("click", async () => {
    if (!currentPairData) return;
    try {
      await copyText(currentPairData.formatted_code);
      showToast("Pairing code copied", "success");
    } catch {
      showToast("Clipboard access unavailable", "error");
    }
  });

  els.pairCopyLinkBtn.addEventListener("click", async () => {
    if (!currentPairData) return;
    const isLocalOrigin = ["127.0.0.1", "localhost", "::1", "[::1]"].includes(window.location.hostname);
    const isTailscaleBind = Boolean(
      currentPairData.bind_host &&
        (currentPairData.bind_host.startsWith("100.") ||
          currentPairData.bind_host.toLowerCase().startsWith("fd7a:"))
    );
    let base = window.location.origin;
    if (isLocalOrigin && isTailscaleBind) {
      const urlHost = currentPairData.bind_host.includes(":")
        ? `[${currentPairData.bind_host}]`
        : currentPairData.bind_host;
      base = `http://${urlHost}:${currentPairData.port}`;
    }
    const link = `${base}/#pair=${currentPairData.code}`;
    try {
      await copyText(link);
      showToast("1-tap login link copied", "success");
    } catch {
      showToast("Clipboard access unavailable", "error");
    }
  });

  async function tryHashPairLogin() {
    const hash = window.location.hash || "";
    const match = hash.match(/pair=([0-9-\s]+)/i);
    if (!match) return false;
    const code = match[1].trim();
    history.replaceState(null, "", window.location.pathname + window.location.search);
    try {
      const resp = await fetch("/api/auth/login", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: code }),
      });
      if (resp.ok) {
        showApp();
        showToast("Paired and connected", "success");
        return true;
      }
      showAuth("Pairing link expired or already used. Enter a new code or token.");
      return true;
    } catch {
      return false;
    }
  }

  async function init() {
    if (await tryHashPairLogin()) return;
    try {
      const resp = await fetch("/api/auth/me", { credentials: "same-origin" });
      const data = await resp.json();
      if (data.authenticated) {
        showApp();
      } else {
        showAuth();
      }
    } catch {
      showAuth();
    }
  }

  init();
})();
