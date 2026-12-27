// VoxDesk Frontend Controller — v0.2.0 Flagship Operations Console
(() => {
  const defaultApiUrl = () =>
    window.location.port === "8088" ? "http://127.0.0.1:8088" : "/api";

  const state = {
    apiUrl: localStorage.getItem("voxdesk_api_url") || defaultApiUrl(),
    apiToken: localStorage.getItem("voxdesk_api_token") || "voxdesk_secret_token_2026",
    jwtToken: localStorage.getItem("voxdesk_jwt_token") || "",
    user: null,
    orgId: localStorage.getItem("voxdesk_org_id") || "demo-org",
    callerPhone: localStorage.getItem("voxdesk_caller_phone") || "+91 98765 43210",
    theme: localStorage.getItem("voxdesk_theme") || "system",
    browserVoiceFallback: localStorage.getItem("voxdesk_browser_voice") !== "false",
    isCalling: false,
    isSpeaking: false,
    isSending: false,
    activeTab: "voice-console",
    activeCallId: null,
    callStartedAt: null,
    callTimerId: null,
    editingDocId: null,
    recognition: null,
    audioContext: null,
    analyser: null,
    micStream: null,
    waveformData: null,
    waveformPhase: 0,
    animFrameId: null,
    lastRuntime: null,
  };

  const $ = (id) => document.getElementById(id);

  // Header / Global
  const serverStatusBadge = $("serverStatusBadge");
  const serverStatusText = $("serverStatusText");
  const globalAlertBanner = $("globalAlertBanner");
  const globalAlertText = $("globalAlertText");
  const alertSettingsBtn = $("alertSettingsBtn");
  const orgIdInput = $("orgIdInput");
  const authUserBadge = $("authUserBadge");
  const themeToggleBtn = $("themeToggleBtn");
  const toastContainer = $("toastContainer");

  // Voice Console
  const callerPhoneInput = $("callerPhoneInput");
  const callLanguage = $("callLanguage");
  const startCallBtn = $("startCallBtn");
  const endCallBtn = $("endCallBtn");
  const sttUploadBtn = $("sttUploadBtn");
  const sttFileInput = $("sttFileInput");
  const newSessionBtn = $("newSessionBtn");
  const textTurnInput = $("textTurnInput");
  const sendTurnBtn = $("sendTurnBtn");
  const dialogueContainer = $("dialogueContainer");
  const clearChatBtn = $("clearChatBtn");
  const avatarCircle = $("avatarCircle");
  const agentStatePill = $("agentStatePill");
  const activeCallChip = $("activeCallChip");
  const callStatusText = $("callStatusText");
  const callSubLabel = $("callSubLabel");
  const callSummaryBanner = $("callSummaryBanner");
  const callSummaryText = $("callSummaryText");
  const dismissSummaryBtn = $("dismissSummaryBtn");

  // Decision Radar
  const radarIntent = $("radarIntent");
  const radarStatus = $("radarStatus");
  const radarConfidenceText = $("radarConfidenceText");
  const radarConfidenceBar = $("radarConfidenceBar");
  const radarPriority = $("radarPriority");
  const radarSentiment = $("radarSentiment");
  const radarActions = $("radarActions");
  const radarEntitiesBox = $("radarEntitiesBox");
  const radarEntities = $("radarEntities");
  const radarCitationsBox = $("radarCitationsBox");
  const radarCitations = $("radarCitations");
  const radarTicketBox = $("radarTicketBox");
  const radarTicketId = $("radarTicketId");

  // Badges & Lists
  const ticketCountBadge = $("ticketCountBadge");
  const knowledgeCountBadge = $("knowledgeCountBadge");
  const callsCountBadge = $("callsCountBadge");
  const whatsappCountBadge = $("whatsappCountBadge");

  const ticketsGrid = $("ticketsGrid");
  const ticketSearchInput = $("ticketSearchInput");
  const ticketStatusFilter = $("ticketStatusFilter");
  const ticketPriorityFilter = $("ticketPriorityFilter");

  const knowledgeFormTitle = $("knowledgeFormTitle");
  const addKnowledgeForm = $("addKnowledgeForm");
  const docTitleInput = $("docTitleInput");
  const docCategoryInput = $("docCategoryInput");
  const docTextInput = $("docTextInput");
  const saveDocBtn = $("saveDocBtn");
  const cancelEditDocBtn = $("cancelEditDocBtn");
  const knowledgeSearchInput = $("knowledgeSearchInput");
  const semanticSearchBtn = $("semanticSearchBtn");
  const semanticSearchMeta = $("semanticSearchMeta");
  const knowledgeListContainer = $("knowledgeListContainer");
  const seedKnowledgeBtn = $("seedKnowledgeBtn");

  const callsListContainer = $("callsListContainer");
  const whatsappListContainer = $("whatsappListContainer");
  const analyticsKpiGrid = $("analyticsKpiGrid");
  const intentChart = $("intentChart");
  const sentimentChart = $("sentimentChart");
  const ticketStatusChart = $("ticketStatusChart");
  const analyticsRuntimeBox = $("analyticsRuntimeBox");

  // Audio
  const ttsAudioPlayer = $("ttsAudioPlayer");

  // Settings Modal
  const settingsModal = $("settingsModal");
  const openSettingsBtn = $("openSettingsBtn");
  const closeSettingsBtn = $("closeSettingsBtn");
  const saveSettingsBtn = $("saveSettingsBtn");
  const testConnectionBtn = $("testConnectionBtn");
  const apiUrlInput = $("apiUrlInput");
  const apiTokenInput = $("apiTokenInput");
  const authEmailInput = $("authEmailInput");
  const authPasswordInput = $("authPasswordInput");
  const authLoginBtn = $("authLoginBtn");
  const authRegisterBtn = $("authRegisterBtn");
  const authLogoutBtn = $("authLogoutBtn");
  const browserVoiceFallbackToggle = $("browserVoiceFallbackToggle");
  const settingsRuntimePreview = $("settingsRuntimePreview");

  const canvas = $("waveformCanvas");
  const ctx = canvas ? canvas.getContext("2d") : null;

  // TTS playback lifecycle state
  let activeAudioUrl = null;
  let resolveActivePlayback = null;
  let audioGeneration = 0;

  // ─── INIT ─────────────────────────────────────────────────────────
  function init() {
    orgIdInput.value = state.orgId;
    callerPhoneInput.value = state.callerPhone;
    apiUrlInput.value = state.apiUrl;
    apiTokenInput.value = state.apiToken;
    browserVoiceFallbackToggle.checked = state.browserVoiceFallback;

    applyTheme(state.theme, false);
    setupThemeUI(state.theme);
    setupTabs();
    setupEventListeners();
    setupCanvasAnimation();
    setupSpeechRecognition();
    updateSessionChip();

    pingBackend();
    setInterval(pingBackend, 8000);
    loadAllData();
  }

  // ─── TOAST & ALERT ────────────────────────────────────────────────
  function showToast(message, kind = "info") {
    if (!toastContainer) return;
    const node = document.createElement("div");
    node.className = `toast ${kind}`;
    node.textContent = message;
    toastContainer.appendChild(node);
    setTimeout(() => node.remove(), 3400);
  }

  function showGlobalAlert(message) {
    if (!globalAlertBanner || !globalAlertText) return;
    globalAlertText.textContent = message;
    globalAlertBanner.style.display = "flex";
  }

  function hideGlobalAlert() {
    if (globalAlertBanner) globalAlertBanner.style.display = "none";
  }

  // ─── THEME ────────────────────────────────────────────────────────
  function applyTheme(themeVal, persist = true) {
    let resolved = themeVal;
    if (themeVal === "system") {
      resolved = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    }
    document.documentElement.setAttribute("data-theme", resolved);
    if (persist) {
      localStorage.setItem("voxdesk_theme", themeVal);
      state.theme = themeVal;
    }
  }

  function setupThemeUI(themeVal) {
    ["dark", "light", "system"].forEach((v) => {
      const btn = $(`themeOpt${v.charAt(0).toUpperCase() + v.slice(1)}`);
      if (btn) btn.setAttribute("aria-pressed", (themeVal === v).toString());
    });
  }

  function cycleTheme() {
    const order = ["dark", "light", "system"];
    const next = order[(order.indexOf(state.theme) + 1) % order.length];
    applyTheme(next);
    setupThemeUI(next);
  }

  // ─── HTTP ─────────────────────────────────────────────────────────
  async function apiFetch(endpoint, options = {}) {
    const url = state.apiUrl.replace(/\/+$/, "") + endpoint;
    const isFormData = options.body instanceof FormData;
    const headers = {
      ...(isFormData ? {} : { "Content-Type": "application/json" }),
      ...(state.jwtToken
        ? { Authorization: `Bearer ${state.jwtToken}` }
        : state.apiToken
          ? { "X-Voice-Agent-Token": state.apiToken }
          : {}),
      ...(options.headers || {}),
    };
    const response = await fetch(url, { ...options, headers });
    if (response.status === 401) {
      showGlobalAlert("Authentication rejected (401). Sign in with JWT or update VOICE_AGENT_API_TOKEN in Settings.");
    } else if (response.status === 403) {
      showToast("Permission denied (403) for your RBAC role.", "error");
    } else if (response.status === 429) {
      showToast("Rate limit reached (429). Please wait a moment.", "error");
    } else if (response.ok && endpoint !== "/health") {
      hideGlobalAlert();
    }
    return response;
  }

  async function loadCurrentUser() {
    try {
      const res = await apiFetch("/auth/me", { method: "GET" });
      if (!res.ok) return;
      state.user = await res.json();
      if (authUserBadge) {
        authUserBadge.textContent =
          state.user.auth_type === "jwt"
            ? `${state.user.email} (${state.user.role})`
            : `API Token (${state.user.role})`;
        authUserBadge.classList.toggle("active", state.user.auth_type === "jwt");
      }
      if (authLogoutBtn) {
        authLogoutBtn.style.display = state.jwtToken ? "inline-flex" : "none";
      }
    } catch {
      // Ignore quietly during initial offline state
    }
  }

  async function pingBackend() {
    try {
      const res = await apiFetch("/health", { method: "GET" });
      if (!res.ok) throw new Error("HTTP " + res.status);
      serverStatusBadge.className = "status-pill connected";
      serverStatusText.textContent = "Engine Connected";
    } catch {
      serverStatusBadge.className = "status-pill error";
      serverStatusText.textContent = "Engine Offline";
    }
  }

  async function loadRuntimeInfo() {
    try {
      const res = await apiFetch("/runtime/info", { method: "GET" });
      if (res.ok) {
        state.lastRuntime = await res.json();
        renderRuntimeInfo();
      }
      return res;
    } catch {
      return null;
    }
  }

  function renderRuntimeInfo() {
    const info = state.lastRuntime;
    if (!info) return;
    const summaryText = `v${info.version} | LLM: ${info.llm_runtime} | DB: ${info.storage} | Vector: ${info.vector_backend} | TTS: ${info.tts_provider} | STT: ${info.stt_available ? "ready" : "optional"}`;
    if (settingsRuntimePreview) settingsRuntimePreview.textContent = summaryText;
    if (analyticsRuntimeBox) {
      analyticsRuntimeBox.innerHTML = [
        ["Version", `v${info.version}`],
        ["LLM Runtime", info.llm_runtime],
        ["DB Backend", info.storage],
        ["Vector Search", `${info.vector_backend} (${info.embedding_provider})`],
        ["TTS Provider", info.tts_provider],
        ["Server STT", info.stt_available ? `${info.stt_provider} (ready)` : "not installed (.[audio])"],
        ["Auth / Users", `${info.auth_required ? "JWT Required" : "Token / JWT"} (${info.user_count || 0} users)`],
        ["PSTN WS", (info.telephony_ws_endpoints || []).join(", ") || "—"],
      ]
        .map(
          ([k, v]) => `
          <div class="runtime-kv">
            <div class="runtime-k">${escapeHtml(k)}</div>
            <div class="runtime-v">${escapeHtml(v)}</div>
          </div>`
        )
        .join("");
    }
  }

  // ─── DATA LOADING ─────────────────────────────────────────────────
  async function loadAllData() {
    await Promise.allSettled([
      loadCurrentUser(),
      loadRuntimeInfo(),
      loadTickets(),
      loadKnowledge(),
      loadCalls(),
      loadWhatsappLogs(),
      loadAnalytics(),
    ]);
  }

  // ─── TICKETS ──────────────────────────────────────────────────────
  async function loadTickets() {
    try {
      const params = new URLSearchParams({ organization_id: state.orgId });
      if (ticketStatusFilter?.value) params.set("status", ticketStatusFilter.value);
      if (ticketPriorityFilter?.value) params.set("priority", ticketPriorityFilter.value);
      if (ticketSearchInput?.value.trim()) params.set("q", ticketSearchInput.value.trim());

      const res = await apiFetch(`/tickets?${params.toString()}`);
      if (!res.ok) return;
      const data = await res.json();
      const tickets = data.tickets || [];
      ticketCountBadge.textContent = tickets.length;
      renderTickets(tickets);
    } catch (e) {
      console.warn("Failed to load tickets", e);
    }
  }

  function renderTickets(tickets) {
    if (!ticketsGrid) return;
    if (tickets.length === 0) {
      ticketsGrid.innerHTML = `
        <div class="empty-state">
          <strong>No tickets matching filters</strong>
          <span>Start a support call or send a test query to open tickets automatically.</span>
        </div>`;
      return;
    }

    ticketsGrid.innerHTML = tickets
      .map(
        (t, i) => `
      <div class="ticket-card" role="listitem" style="animation-delay:${i * 35}ms">
        <div class="ticket-header">
          <span class="ticket-id">${escapeHtml(t.id)}</span>
          <div style="display:flex;gap:6px;align-items:center;">
            <span class="priority-pill priority-${escapeHtml(t.priority || "medium")}">${escapeHtml((t.priority || "medium").toUpperCase())}</span>
            <span class="ticket-status-badge status-${escapeHtml(t.status || "open")}">${escapeHtml((t.status || "open").replace("_", " ").toUpperCase())}</span>
          </div>
        </div>
        <div class="ticket-title">${escapeHtml(t.title)}</div>
        <div class="ticket-desc" style="white-space:pre-line;">${escapeHtml(t.description)}</div>
        <div class="ticket-footer">
          <div class="ticket-footer-item">${escapeHtml(t.caller_phone)}</div>
          <div class="ticket-footer-item">${escapeHtml(t.call_id)}</div>
        </div>
        <div class="ticket-controls">
          <select class="ticket-select" data-ticket-action="status" data-ticket-id="${escapeHtml(t.id)}" aria-label="Ticket status">
            ${["open", "in_progress", "resolved", "closed"]
              .map((s) => `<option value="${s}" ${(t.status || "open") === s ? "selected" : ""}>${s.replace("_", " ")}</option>`)
              .join("")}
          </select>
          <select class="ticket-select" data-ticket-action="priority" data-ticket-id="${escapeHtml(t.id)}" aria-label="Ticket priority">
            ${["low", "medium", "high", "urgent"]
              .map((p) => `<option value="${p}" ${(t.priority || "medium") === p ? "selected" : ""}>${p}</option>`)
              .join("")}
          </select>
          <button type="button" class="btn-danger-ghost" data-ticket-delete="${escapeHtml(t.id)}">Delete</button>
        </div>
      </div>`
      )
      .join("");

    ticketsGrid.querySelectorAll("[data-ticket-action]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        const ticketId = sel.getAttribute("data-ticket-id");
        const field = sel.getAttribute("data-ticket-action");
        try {
          const res = await apiFetch(`/tickets/${encodeURIComponent(ticketId)}`, {
            method: "PATCH",
            body: JSON.stringify({ [field]: sel.value }),
          });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          showToast(`Updated ${ticketId} ${field} → ${sel.value}`, "success");
          loadTickets();
          loadAnalytics();
        } catch (err) {
          showToast(`Ticket update failed: ${err.message}`, "error");
        }
      });
    });

    ticketsGrid.querySelectorAll("[data-ticket-delete]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const ticketId = btn.getAttribute("data-ticket-delete");
        try {
          const res = await apiFetch(`/tickets/${encodeURIComponent(ticketId)}`, { method: "DELETE" });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          showToast(`Deleted ticket ${ticketId}`, "success");
          loadTickets();
          loadAnalytics();
        } catch (err) {
          showToast(`Delete failed: ${err.message}`, "error");
        }
      });
    });
  }

  // ─── KNOWLEDGE BASE ───────────────────────────────────────────────
  async function loadKnowledge() {
    try {
      const params = new URLSearchParams({ organization_id: state.orgId });
      if (knowledgeSearchInput?.value.trim()) params.set("q", knowledgeSearchInput.value.trim());
      const res = await apiFetch(`/knowledge?${params.toString()}`);
      if (!res.ok) return;
      const data = await res.json();
      const docs = data.knowledge || [];
      knowledgeCountBadge.textContent = docs.length;
      renderKnowledge(docs);
    } catch (e) {
      console.warn("Failed to load knowledge", e);
    }
  }

  function resetKnowledgeForm() {
    state.editingDocId = null;
    knowledgeFormTitle.textContent = "Add Knowledge Entry";
    saveDocBtn.textContent = "Index & Store Document";
    cancelEditDocBtn.style.display = "none";
    docTitleInput.value = "";
    docCategoryInput.value = "general";
    docTextInput.value = "";
  }

  function renderKnowledge(docs) {
    if (!knowledgeListContainer) return;
    if (docs.length === 0) {
      knowledgeListContainer.innerHTML = `
        <div class="empty-state">
          <strong>No knowledge indexed</strong>
          <span>Click "Load Sample Policies" or add a policy manually.</span>
        </div>`;
      return;
    }

    knowledgeListContainer.innerHTML = docs
      .map(
        (d, i) => `
      <div class="doc-card" role="listitem" style="animation-delay:${i * 30}ms">
        <div class="doc-meta">
          <span class="doc-id">#${escapeHtml(String(d.id))}</span>
          <span class="mini-chip">${escapeHtml(d.category || "general")}</span>
        </div>
        ${d.title ? `<div class="doc-title">${escapeHtml(d.title)}</div>` : ""}
        <div class="doc-text">${escapeHtml(d.text)}</div>
        <div class="doc-actions">
          <button type="button" class="ghost-btn" data-doc-edit="${escapeHtml(d.id)}">Edit</button>
          <button type="button" class="btn-danger-ghost" data-doc-delete="${escapeHtml(d.id)}">Delete</button>
        </div>
      </div>`
      )
      .join("");

    knowledgeListContainer.querySelectorAll("[data-doc-edit]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const doc = docs.find((item) => item.id === btn.getAttribute("data-doc-edit"));
        if (!doc) return;
        state.editingDocId = doc.id;
        knowledgeFormTitle.textContent = `Editing ${doc.id}`;
        saveDocBtn.textContent = "Update Document";
        cancelEditDocBtn.style.display = "inline-flex";
        docTitleInput.value = doc.title || "";
        docCategoryInput.value = doc.category || "general";
        docTextInput.value = doc.text || "";
        docTextInput.focus();
      });
    });

    knowledgeListContainer.querySelectorAll("[data-doc-delete]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const docId = btn.getAttribute("data-doc-delete");
        try {
          const res = await apiFetch(`/knowledge/${encodeURIComponent(docId)}`, { method: "DELETE" });
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          showToast(`Deleted ${docId}`, "success");
          if (state.editingDocId === docId) resetKnowledgeForm();
          loadKnowledge();
          loadAnalytics();
        } catch (err) {
          showToast(`Delete failed: ${err.message}`, "error");
        }
      });
    });
  }

  // ─── CALL TRANSCRIPTS ─────────────────────────────────────────────
  async function loadCalls() {
    try {
      const res = await apiFetch(`/calls?organization_id=${encodeURIComponent(state.orgId)}`);
      if (!res.ok) return;
      const data = await res.json();
      const calls = data.calls || [];
      callsCountBadge.textContent = calls.length;
      renderCalls(calls);
    } catch (e) {
      console.warn("Failed to load calls", e);
    }
  }

  function renderCalls(calls) {
    if (!callsListContainer) return;
    if (calls.length === 0) {
      callsListContainer.innerHTML = `
        <div class="empty-state">
          <strong>No calls recorded</strong>
          <span>Call transcripts and auto-summaries will appear here after turns are processed.</span>
        </div>`;
      return;
    }

    callsListContainer.innerHTML = calls
      .map(
        (c, i) => `
      <div class="call-item" role="listitem" style="animation-delay:${i * 35}ms">
        <div class="call-meta-row">
          <span class="call-id-chip">${escapeHtml(c.id)}</span>
          <div class="call-meta-chips">
            <span class="call-chip">${escapeHtml((c.status || "active").toUpperCase())}</span>
            <span class="call-chip">${escapeHtml(c.intent || "—")}</span>
            <span class="sentiment-badge" data-sentiment="${escapeHtml(c.sentiment || "neutral")}">${escapeHtml(c.sentiment || "neutral")}</span>
            <span class="call-chip">${escapeHtml(c.language || "—")}</span>
            <span class="call-chip">${escapeHtml(c.caller_phone || "—")}</span>
          </div>
        </div>
        ${c.summary ? `<div class="call-summary-box">${escapeHtml(c.summary)}</div>` : ""}
        <div class="call-turns">
          ${(c.turns || []).length === 0
            ? `<div class="call-turn-line" style="color:var(--text-muted)">No turns recorded.</div>`
            : (c.turns || []).map((t) => `<div class="call-turn-line">${escapeHtml(t)}</div>`).join("")}
        </div>
      </div>`
      )
      .join("");
  }

  // ─── WHATSAPP OUTBOX ──────────────────────────────────────────────
  async function loadWhatsappLogs() {
    try {
      const res = await apiFetch(`/whatsapp/logs?organization_id=${encodeURIComponent(state.orgId)}`);
      if (!res.ok) return;
      const data = await res.json();
      const messages = data.messages || [];
      whatsappCountBadge.textContent = messages.length;
      renderWhatsappLogs(messages);
    } catch (e) {
      console.warn("Failed to load WhatsApp logs", e);
    }
  }

  function renderWhatsappLogs(messages) {
    if (!whatsappListContainer) return;
    if (messages.length === 0) {
      whatsappListContainer.innerHTML = `
        <div class="empty-state">
          <strong>No WhatsApp notifications logged</strong>
          <span>When the AI agent escalates or creates a ticket, the outbound summary appears here.</span>
        </div>`;
      return;
    }

    whatsappListContainer.innerHTML = messages
      .map(
        (m) => `
      <div class="call-item" role="listitem">
        <div class="call-meta-row">
          <span class="call-id-chip">${escapeHtml(m.id)}</span>
          <div class="call-meta-chips">
            <span class="mini-chip">${m.dry_run ? "DRY-RUN" : "SENT"}</span>
            <span class="call-chip">${escapeHtml(m.to_phone)}</span>
            ${m.ticket_id ? `<span class="call-chip">${escapeHtml(m.ticket_id)}</span>` : ""}
            ${m.call_id ? `<span class="call-chip">${escapeHtml(m.call_id)}</span>` : ""}
          </div>
        </div>
        <div class="call-turns"><div class="call-turn-line">${escapeHtml(m.body)}</div></div>
      </div>`
      )
      .join("");
  }

  // ─── ANALYTICS ────────────────────────────────────────────────────
  async function loadAnalytics() {
    try {
      const res = await apiFetch(`/analytics?organization_id=${encodeURIComponent(state.orgId)}`);
      if (!res.ok) return;
      const data = await res.json();
      renderAnalytics(data);
    } catch (e) {
      console.warn("Failed to load analytics", e);
    }
  }

  function renderBarChart(container, counts) {
    if (!container) return;
    const entries = Object.entries(counts || {}).sort((a, b) => b[1] - a[1]);
    if (entries.length === 0) {
      container.innerHTML = `<div class="empty-state" style="padding:18px;">No data yet.</div>`;
      return;
    }
    const max = Math.max(1, ...entries.map(([, v]) => v));
    container.innerHTML = entries
      .map(([label, value]) => {
        const pct = Math.round((value / max) * 100);
        return `
        <div class="bar-row">
          <div class="bar-meta"><span>${escapeHtml(label.replace("_", " "))}</span><strong>${value}</strong></div>
          <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
        </div>`;
      })
      .join("");
  }

  function renderAnalytics(data) {
    if (analyticsKpiGrid) {
      const cards = [
        ["Total Calls", data.total_calls, `${data.active_calls} active • ${data.avg_turns_per_call} avg turns`],
        ["Open Tickets", data.open_tickets, `${data.in_progress_tickets} in progress • ${data.total_tickets} total`],
        ["Resolution Rate", `${data.resolution_rate_pct}%`, `${data.resolved_tickets} resolved/closed`],
        ["KB Coverage", data.knowledge_docs, `${data.whatsapp_messages} WhatsApp updates`],
      ];
      analyticsKpiGrid.innerHTML = cards
        .map(
          ([label, val, sub]) => `
        <div class="kpi-card">
          <div class="kpi-label">${escapeHtml(label)}</div>
          <div class="kpi-value">${escapeHtml(String(val))}</div>
          <div class="kpi-sub">${escapeHtml(sub)}</div>
        </div>`
        )
        .join("");
    }
    renderBarChart(intentChart, data.intents);
    renderBarChart(sentimentChart, data.sentiments);
    renderBarChart(ticketStatusChart, data.ticket_statuses);
    renderRuntimeInfo();
  }

  // ─── SESSION CHIP / TIMER ─────────────────────────────────────────
  function formatElapsed(ms) {
    const secs = Math.max(0, Math.floor(ms / 1000));
    const m = String(Math.floor(secs / 60)).padStart(2, "0");
    const s = String(secs % 60).padStart(2, "0");
    return `${m}:${s}`;
  }

  function updateSessionChip() {
    if (!activeCallChip) return;
    if (!state.activeCallId) {
      activeCallChip.textContent = "No active session";
      activeCallChip.classList.remove("active");
      return;
    }
    const elapsed = state.callStartedAt ? ` • ${formatElapsed(Date.now() - state.callStartedAt)}` : "";
    activeCallChip.textContent = `${state.activeCallId}${elapsed}`;
    activeCallChip.classList.add("active");
  }

  function startCallTimer() {
    stopCallTimer();
    state.callStartedAt = Date.now();
    updateSessionChip();
    state.callTimerId = setInterval(updateSessionChip, 1000);
  }

  function stopCallTimer() {
    if (state.callTimerId) {
      clearInterval(state.callTimerId);
      state.callTimerId = null;
    }
  }

  function resetSession() {
    state.activeCallId = null;
    state.callStartedAt = null;
    stopCallTimer();
    updateSessionChip();
    radarTicketBox.style.display = "none";
    radarEntitiesBox.style.display = "none";
    radarCitationsBox.style.display = "none";
    radarIntent.textContent = "Awaiting input…";
    radarStatus.textContent = "—";
    radarActions.textContent = "—";
    radarPriority.textContent = "—";
    radarConfidenceText.textContent = "—";
    radarConfidenceBar.style.width = "0%";
    radarSentiment.textContent = "neutral";
    radarSentiment.setAttribute("data-sentiment", "neutral");
  }

  // ─── TURN HANDLING & AUDIO LIFECYCLE ──────────────────────────────
  function stopActiveAudio() {
    audioGeneration += 1;
    if (ttsAudioPlayer) {
      ttsAudioPlayer.onended = null;
      ttsAudioPlayer.onerror = null;
      ttsAudioPlayer.pause();
    }
    if ("speechSynthesis" in window) {
      try {
        window.speechSynthesis.cancel();
      } catch (_) {}
    }
    if (activeAudioUrl) {
      URL.revokeObjectURL(activeAudioUrl);
      activeAudioUrl = null;
    }
    state.isSpeaking = false;
    if (resolveActivePlayback) {
      const done = resolveActivePlayback;
      resolveActivePlayback = null;
      done();
    }
  }

  function resumeListeningIfActive() {
    if (state.isCalling && !state.isSpeaking && state.recognition) {
      state.recognition.lang = callLanguage.value;
      try {
        state.recognition.start();
      } catch (_) {}
    }
  }

  async function handleTurn(text) {
    if (!text || !text.trim() || state.isSending) return;
    const cleanText = text.trim();
    state.isSending = true;
    sendTurnBtn.disabled = true;
    let hasError = false;

    appendMessage("customer", cleanText);
    setAgentState("thinking", "AI is evaluating response & policies…", "");

    try {
      const payload = {
        organization_id: state.orgId,
        caller_phone: state.callerPhone,
        text: cleanText,
        language: callLanguage.value,
        ...(state.activeCallId ? { call_id: state.activeCallId } : {}),
      };

      const res = await apiFetch("/calls/turn", {
        method: "POST",
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        let detail = `HTTP ${res.status}`;
        try {
          const errJson = await res.json();
          if (errJson.error) detail = `${errJson.error} (${res.status})`;
        } catch (_) {}
        throw new Error(detail);
      }

      const decision = await res.json();
      if (!state.activeCallId && decision.call_id) {
        state.activeCallId = decision.call_id;
        startCallTimer();
      } else {
        updateSessionChip();
      }

      // Update Decision Radar
      updateRadarItem("radarIntentItem", () => { radarIntent.textContent = decision.intent || "—"; });
      updateRadarItem("radarStatusItem", () => { radarStatus.textContent = decision.status || "—"; });
      updateRadarItem("radarPriorityItem", () => { radarPriority.textContent = (decision.priority || "medium").toUpperCase(); });
      updateRadarItem("radarActionsItem", () => { radarActions.textContent = (decision.actions || []).join(", ") || "REPLY"; });

      const confPct = Math.round((decision.confidence ?? 0.75) * 100);
      radarConfidenceText.textContent = `${confPct}%`;
      radarConfidenceBar.style.width = `${confPct}%`;

      const sent = decision.sentiment || "neutral";
      radarSentiment.textContent = sent;
      radarSentiment.setAttribute("data-sentiment", sent);

      const entities = decision.entities || {};
      const entityEntries = Object.entries(entities);
      if (entityEntries.length > 0) {
        radarEntitiesBox.style.display = "flex";
        radarEntities.innerHTML = entityEntries
          .map(([k, v]) => `<span class="mini-chip">${escapeHtml(k)}: ${escapeHtml(String(v))}</span>`)
          .join("");
      } else {
        radarEntitiesBox.style.display = "none";
      }

      const citations = decision.citations || [];
      if (citations.length > 0) {
        radarCitationsBox.style.display = "flex";
        radarCitations.innerHTML = citations
          .map((c) => `<span class="mini-chip">${escapeHtml(c)}</span>`)
          .join("");
      } else {
        radarCitationsBox.style.display = "none";
      }

      if (decision.ticket_id) {
        radarTicketBox.style.display = "flex";
        updateRadarItem("radarTicketBox", () => {
          radarTicketId.textContent = decision.ticket_updated
            ? `${decision.ticket_id} (updated)`
            : decision.ticket_id;
        });
        loadTickets();
      }

      appendMessage("agent", decision.reply);
      if (decision.whatsapp_logged) loadWhatsappLogs();
      loadCalls();
      loadAnalytics();

      await playTTS(decision.reply, decision.language || callLanguage.value);
    } catch (err) {
      hasError = true;
      appendMessage("agent", "Error connecting to AI engine: " + err.message);
      setAgentState("error", "Request failed", err.message);
      showToast(err.message, "error");
    } finally {
      state.isSending = false;
      sendTurnBtn.disabled = false;
      if (!hasError) {
        if (state.isCalling) {
          setAgentState("listening", "Listening — speak into your microphone", "Live call active");
          resumeListeningIfActive();
        } else {
          setAgentState("idle", "Ready to start voice conversation", "Multi-turn session memory enabled");
        }
      }
    }
  }

  function updateRadarItem(itemId, updateFn) {
    const el = $(itemId);
    if (!el) return;
    updateFn();
    el.classList.add("updated");
    setTimeout(() => el.classList.remove("updated"), 750);
  }

  function speakWithBrowser(text, lang, myGeneration) {
    if (!("speechSynthesis" in window) || myGeneration !== audioGeneration) {
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      const finish = () => {
        if (resolveActivePlayback === finish) resolveActivePlayback = null;
        state.isSpeaking = false;
        resolve();
      };
      resolveActivePlayback = finish;
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = lang && lang.includes("-") ? lang : (lang === "hi" ? "hi-IN" : lang === "te" ? "te-IN" : "en-IN");
      const voices = window.speechSynthesis.getVoices();
      const match =
        voices.find((v) => v.lang.toLowerCase() === utter.lang.toLowerCase()) ||
        voices.find((v) => v.lang.toLowerCase().startsWith(utter.lang.slice(0, 2).toLowerCase()));
      if (match) utter.voice = match;
      utter.onend = finish;
      utter.onerror = finish;
      state.isSpeaking = true;
      if (state.recognition) {
        try { state.recognition.stop(); } catch (_) {}
      }
      setAgentState("speaking", "AI Agent is speaking (browser voice)…", "");
      window.speechSynthesis.speak(utter);
    });
  }

  async function playTTS(text, lang) {
    stopActiveAudio();
    const myGeneration = audioGeneration;
    try {
      const res = await apiFetch("/tts/synthesize", {
        method: "POST",
        body: JSON.stringify({ text, language: lang }),
      });

      if (myGeneration !== audioGeneration) return;

      const providerHeader = (res.headers.get("X-VoxDesk-TTS-Provider") || "").toLowerCase();
      if (!res.ok || providerHeader === "silent") {
        if (state.browserVoiceFallback) {
          await speakWithBrowser(text, lang, myGeneration);
        }
        return;
      }

      const blob = await res.blob();
      if (myGeneration !== audioGeneration) return;
      const audioUrl = URL.createObjectURL(blob);
      activeAudioUrl = audioUrl;
      ttsAudioPlayer.src = audioUrl;
      state.isSpeaking = true;

      if (state.recognition) {
        try { state.recognition.stop(); } catch (_) {}
      }
      setAgentState("speaking", "AI Agent is speaking…", "");

      await new Promise((resolve) => {
        const finish = () => {
          if (resolveActivePlayback === finish) resolveActivePlayback = null;
          if (activeAudioUrl === audioUrl) {
            URL.revokeObjectURL(audioUrl);
            activeAudioUrl = null;
          }
          state.isSpeaking = false;
          resolve();
        };
        resolveActivePlayback = finish;
        ttsAudioPlayer.onended = finish;
        ttsAudioPlayer.onerror = finish;
        ttsAudioPlayer.play().catch(finish);
      });
    } catch (e) {
      if (myGeneration === audioGeneration) {
        stopActiveAudio();
        if (state.browserVoiceFallback) {
          await speakWithBrowser(text, lang, myGeneration);
        }
      }
      console.warn("TTS playback fallback", e);
    }
  }

  // ─── DIALOGUE ─────────────────────────────────────────────────────
  function appendMessage(speaker, text) {
    const empty = dialogueContainer.querySelector(".dialogue-empty");
    if (empty) empty.remove();

    const row = document.createElement("div");
    row.className = `msg-row ${speaker}`;
    row.innerHTML = `
      <div class="msg-label">${speaker === "customer" ? "Caller" : "VoxDesk AI"}</div>
      <div class="msg-bubble">${escapeHtml(text)}</div>
    `;
    dialogueContainer.appendChild(row);
    dialogueContainer.scrollTop = dialogueContainer.scrollHeight;
  }

  function setAgentState(stateKey, status, subLabel) {
    agentStatePill.setAttribute("data-state", stateKey);
    agentStatePill.querySelector(".state-text").textContent = stateKey.toUpperCase();
    if (callStatusText) callStatusText.textContent = status;
    if (callSubLabel) callSubLabel.textContent = subLabel || "";
    avatarCircle.className = `agent-avatar state-${stateKey}`;

    const wrap = $("visualizerWrap");
    if (wrap) {
      wrap.classList.remove("active-call", "speaking");
      if (stateKey === "listening" || stateKey === "connecting" || stateKey === "thinking") {
        wrap.classList.add("active-call");
      } else if (stateKey === "speaking") {
        wrap.classList.add("speaking");
      }
    }
  }

  // ─── MICROPHONE ANALYSER ──────────────────────────────────────────
  async function startMicAnalyser() {
    if (!navigator.mediaDevices?.getUserMedia) return;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      state.micStream = stream;
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      state.audioContext = new AudioCtx();
      const source = state.audioContext.createMediaStreamSource(stream);
      const analyser = state.audioContext.createAnalyser();
      analyser.fftSize = 128;
      source.connect(analyser);
      state.analyser = analyser;
      state.waveformData = new Uint8Array(analyser.frequencyBinCount);
    } catch {
      // Fallback to synthetic waveform silently if permission is denied.
    }
  }

  function stopMicAnalyser() {
    if (state.micStream) {
      state.micStream.getTracks().forEach((t) => t.stop());
      state.micStream = null;
    }
    if (state.audioContext) {
      state.audioContext.close().catch(() => {});
      state.audioContext = null;
    }
    state.analyser = null;
    state.waveformData = null;
  }

  // ─── SPEECH RECOGNITION ───────────────────────────────────────────
  function setupSpeechRecognition() {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) return;

    const rec = new SpeechRec();
    rec.continuous = true;
    rec.interimResults = false;

    rec.onresult = (event) => {
      if (state.isSpeaking || state.isSending) return;
      const last = event.results.length - 1;
      const text = event.results[last][0].transcript;
      if (text && text.trim()) handleTurn(text.trim());
    };

    rec.onerror = (event) => {
      console.warn("Speech recognition error:", event.error);
    };

    rec.onend = () => {
      if (state.isCalling && !state.isSpeaking) {
        try { rec.start(); } catch (_) {}
      }
    };

    state.recognition = rec;
  }

  // ─── CALL START / END ─────────────────────────────────────────────
  function startCall() {
    callSummaryBanner.style.display = "none";
    state.isCalling = true;
    startCallBtn.disabled = true;
    endCallBtn.disabled = false;
    startCallTimer();
    startMicAnalyser();

    setAgentState("connecting", "Connecting to voice session…", "");
    setTimeout(() => {
      if (state.isCalling && !state.isSpeaking && !state.isSending) {
        setAgentState("listening", "Live call active — speak now", "Microphone active");
      }
    }, 600);

    if (state.recognition) {
      state.recognition.lang = callLanguage.value;
      try { state.recognition.start(); } catch (_) {}
    } else {
      showToast("SpeechRecognition unavailable — use text input or Chrome.", "info");
    }
  }

  async function endCall() {
    const finishingCallId = state.activeCallId;
    state.isCalling = false;
    stopActiveAudio();
    stopMicAnalyser();
    stopCallTimer();
    startCallBtn.disabled = false;
    endCallBtn.disabled = true;

    if (state.recognition) {
      try { state.recognition.stop(); } catch (_) {}
    }

    if (finishingCallId) {
      try {
        const res = await apiFetch(`/calls/${encodeURIComponent(finishingCallId)}/end`, { method: "POST" });
        if (res.ok) {
          const ended = await res.json();
          if (ended.summary) {
            callSummaryText.textContent = ended.summary;
            callSummaryBanner.style.display = "block";
          }
          showToast(`Session ${finishingCallId} completed`, "success");
        }
      } catch (err) {
        showToast(`Could not finalize session: ${err.message}`, "error");
      }
      loadCalls();
      loadAnalytics();
    }

    resetSession();
    setAgentState("idle", "Call completed. Ready for next session.", "");
  }

  // ─── TABS ─────────────────────────────────────────────────────────
  function setupTabs() {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".nav-tab").forEach((b) => {
          b.classList.remove("active");
          b.setAttribute("aria-selected", "false");
        });
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));

        btn.classList.add("active");
        btn.setAttribute("aria-selected", "true");
        const targetId = btn.getAttribute("data-tab");
        const panel = $(targetId);
        if (panel) panel.classList.add("active");
        state.activeTab = targetId;

        if (targetId === "analytics-view") loadAnalytics();
        if (targetId === "whatsapp-view") loadWhatsappLogs();
      });
    });
  }

  // ─── EVENT LISTENERS ──────────────────────────────────────────────
  function setupEventListeners() {
    startCallBtn.addEventListener("click", startCall);
    endCallBtn.addEventListener("click", endCall);

    newSessionBtn?.addEventListener("click", () => {
      resetSession();
      showToast("Started fresh conversation session", "info");
    });

    dismissSummaryBtn?.addEventListener("click", () => {
      callSummaryBanner.style.display = "none";
    });

    sendTurnBtn.addEventListener("click", () => {
      const val = textTurnInput.value;
      if (val.trim()) {
        textTurnInput.value = "";
        handleTurn(val.trim());
      }
    });

    textTurnInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        sendTurnBtn.click();
      }
    });

    document.querySelectorAll(".quick-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        const prompt = chip.getAttribute("data-prompt");
        if (prompt) handleTurn(prompt);
      });
    });

    clearChatBtn.addEventListener("click", () => {
      dialogueContainer.innerHTML = `
        <div class="dialogue-empty" id="dialogueEmpty">
          <div class="dialogue-empty-icon" aria-hidden="true">
            <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
          </div>
          <p>Dialogue streams here in real-time as calls progress.</p>
        </div>`;
    });

    // Knowledge form (Create + Edit)
    addKnowledgeForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = docTextInput.value.trim();
      const title = docTitleInput.value.trim();
      const category = docCategoryInput.value;
      if (!text) {
        showToast("Please enter policy or FAQ content.", "error");
        return;
      }

      saveDocBtn.disabled = true;
      try {
        const isEdit = Boolean(state.editingDocId);
        const endpoint = isEdit
          ? `/knowledge/${encodeURIComponent(state.editingDocId)}`
          : "/knowledge";
        const res = await apiFetch(endpoint, {
          method: isEdit ? "PATCH" : "POST",
          body: JSON.stringify({
            organization_id: state.orgId,
            title: title || null,
            category,
            text,
          }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        showToast(isEdit ? "Knowledge entry updated" : "Knowledge entry indexed", "success");
        resetKnowledgeForm();
        loadKnowledge();
        loadAnalytics();
      } catch (err) {
        showToast(`Save failed: ${err.message}`, "error");
      } finally {
        saveDocBtn.disabled = false;
      }
    });

    cancelEditDocBtn?.addEventListener("click", resetKnowledgeForm);

    seedKnowledgeBtn?.addEventListener("click", async () => {
      seedKnowledgeBtn.disabled = true;
      try {
        const res = await apiFetch("/demo/seed", {
          method: "POST",
          body: JSON.stringify({ organization_id: state.orgId }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        showToast(`Loaded ${data.added_count} sample policies`, "success");
        loadKnowledge();
        loadAnalytics();
      } catch (err) {
        showToast(`Seed failed: ${err.message}`, "error");
      } finally {
        seedKnowledgeBtn.disabled = false;
      }
    });

    // Filters & Refresh
    ticketSearchInput?.addEventListener("input", loadTickets);
    ticketStatusFilter?.addEventListener("change", loadTickets);
    ticketPriorityFilter?.addEventListener("change", loadTickets);
    knowledgeSearchInput?.addEventListener("input", () => {
      if (semanticSearchMeta) semanticSearchMeta.style.display = "none";
      loadKnowledge();
    });

    semanticSearchBtn?.addEventListener("click", async () => {
      const q = (knowledgeSearchInput?.value || "").trim();
      if (!q) {
        showToast("Enter a query to run vector search.", "info");
        return;
      }
      try {
        const res = await apiFetch(
          `/knowledge/search?organization_id=${encodeURIComponent(state.orgId)}&q=${encodeURIComponent(q)}&limit=5`
        );
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        const hits = data.hits || [];
        if (semanticSearchMeta) {
          semanticSearchMeta.style.display = "block";
          semanticSearchMeta.textContent = `Retrieval mode: ${data.retrieval_mode} | ${hits.length} semantic hit(s) for "${q}"`;
        }
        renderKnowledge(hits.map((h) => ({ id: h.document_id, title: `${h.title || h.document_id} (score ${h.score})`, category: h.category, text: h.text })));
      } catch (err) {
        showToast(`Vector search failed: ${err.message}`, "error");
      }
    });

    sttUploadBtn?.addEventListener("click", () => sttFileInput?.click());
    sttFileInput?.addEventListener("change", async () => {
      const file = sttFileInput.files?.[0];
      sttFileInput.value = "";
      if (!file) return;
      sttUploadBtn.disabled = true;
      try {
        const form = new FormData();
        form.append("file", file);
        form.append("organization_id", state.orgId);
        form.append("caller_phone", state.callerPhone);
        form.append("language", callLanguage.value);
        if (state.activeCallId) form.append("call_id", state.activeCallId);
        const res = await apiFetch("/calls/voice-turn/upload", { method: "POST", body: form });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(data.detail || data.error || `STT failed (${res.status})`, "error");
          return;
        }
        appendMessage("customer", data.transcript || "(audio)");
        appendMessage("agent", data.reply);
        if (data.call_id && !state.activeCallId) {
          state.activeCallId = data.call_id;
          startCallTimer();
        }
        showToast(`Transcribed & replied (${data.intent})`, "success");
        loadCalls();
        loadTickets();
        loadAnalytics();
      } catch (err) {
        showToast(`STT upload failed: ${err.message}`, "error");
      } finally {
        sttUploadBtn.disabled = false;
      }
    });

    authLoginBtn?.addEventListener("click", async () => {
      const email = authEmailInput.value.trim();
      const password = authPasswordInput.value;
      if (!email || !password) {
        showToast("Enter email and password.", "error");
        return;
      }
      const res = await apiFetch("/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showToast(data.error || `Login failed (${res.status})`, "error");
        return;
      }
      state.jwtToken = data.access_token;
      localStorage.setItem("voxdesk_jwt_token", state.jwtToken);
      showToast(`Signed in as ${data.user.email} (${data.user.role})`, "success");
      loadAllData();
    });

    authRegisterBtn?.addEventListener("click", async () => {
      const email = authEmailInput.value.trim();
      const password = authPasswordInput.value;
      if (!email || !password) {
        showToast("Enter email and password (min 6 chars).", "error");
        return;
      }
      const res = await apiFetch("/auth/register", {
        method: "POST",
        body: JSON.stringify({ organization_id: state.orgId, email, password, role: "agent" }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showToast(data.error || `Register failed (${res.status})`, "error");
        return;
      }
      state.jwtToken = data.access_token;
      localStorage.setItem("voxdesk_jwt_token", state.jwtToken);
      showToast(`Registered ${data.user.email} (${data.user.role})`, "success");
      loadAllData();
    });

    authLogoutBtn?.addEventListener("click", () => {
      state.jwtToken = "";
      state.user = null;
      localStorage.removeItem("voxdesk_jwt_token");
      authLogoutBtn.style.display = "none";
      if (authUserBadge) {
        authUserBadge.textContent = "API Token";
        authUserBadge.classList.remove("active");
      }
      showToast("Signed out of JWT session", "info");
      loadCurrentUser();
    });

    $("refreshTicketsBtn")?.addEventListener("click", loadTickets);
    $("refreshKnowledgeBtn")?.addEventListener("click", loadKnowledge);
    $("refreshCallsBtn")?.addEventListener("click", loadCalls);
    $("refreshWhatsappBtn")?.addEventListener("click", loadWhatsappLogs);
    $("refreshAnalyticsBtn")?.addEventListener("click", loadAnalytics);

    // Settings Modal
    const openModal = () => {
      apiUrlInput.value = state.apiUrl;
      apiTokenInput.value = state.apiToken;
      browserVoiceFallbackToggle.checked = state.browserVoiceFallback;
      renderRuntimeInfo();
      settingsModal.showModal();
    };
    openSettingsBtn.addEventListener("click", openModal);
    alertSettingsBtn?.addEventListener("click", openModal);
    authUserBadge?.addEventListener("click", openModal);
    closeSettingsBtn.addEventListener("click", () => settingsModal.close());
    settingsModal.addEventListener("click", (e) => {
      if (e.target === settingsModal) settingsModal.close();
    });

    testConnectionBtn?.addEventListener("click", async () => {
      const prevUrl = state.apiUrl;
      const prevToken = state.apiToken;
      state.apiUrl = apiUrlInput.value.trim() || defaultApiUrl();
      state.apiToken = apiTokenInput.value.trim();
      const res = await loadRuntimeInfo();
      if (res && res.ok) {
        showToast("Backend connection & token verified!", "success");
      } else {
        settingsRuntimePreview.textContent = res ? `Auth/HTTP error: ${res.status}` : "Connection failed — check URL.";
        showToast("Connection check failed", "error");
      }
      state.apiUrl = prevUrl;
      state.apiToken = prevToken;
    });

    saveSettingsBtn.addEventListener("click", () => {
      state.apiUrl = apiUrlInput.value.trim() || defaultApiUrl();
      state.apiToken = apiTokenInput.value.trim();
      state.browserVoiceFallback = browserVoiceFallbackToggle.checked;
      localStorage.setItem("voxdesk_api_url", state.apiUrl);
      localStorage.setItem("voxdesk_api_token", state.apiToken);
      localStorage.setItem("voxdesk_browser_voice", String(state.browserVoiceFallback));
      settingsModal.close();
      hideGlobalAlert();
      pingBackend();
      loadAllData();
      showToast("Settings saved", "success");
    });

    document.querySelectorAll(".theme-opt-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const val = btn.getAttribute("data-theme-val");
        applyTheme(val);
        setupThemeUI(val);
      });
    });

    themeToggleBtn?.addEventListener("click", cycleTheme);

    orgIdInput.addEventListener("change", () => {
      state.orgId = orgIdInput.value.trim() || "demo-org";
      localStorage.setItem("voxdesk_org_id", state.orgId);
      resetSession();
      loadAllData();
      showToast(`Switched org → ${state.orgId}`, "info");
    });

    callerPhoneInput.addEventListener("change", () => {
      state.callerPhone = callerPhoneInput.value.trim() || "+91 98765 43210";
      localStorage.setItem("voxdesk_caller_phone", state.callerPhone);
    });

    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
      if (state.theme === "system") applyTheme("system", false);
    });
  }

  // ─── WAVEFORM CANVAS (Live Mic Analyser + Sine Fallback) ──────────
  function setupCanvasAnimation() {
    if (!canvas || !ctx) return;

    function resize() {
      const rect = canvas.parentElement.getBoundingClientRect();
      canvas.width = rect.width;
      canvas.height = rect.height;
    }

    const ro = new ResizeObserver(resize);
    ro.observe(canvas.parentElement);
    resize();

    function getThemeColors() {
      const isDark = document.documentElement.getAttribute("data-theme") === "dark";
      return {
        idle: isDark ? "rgba(56,189,248,0.18)" : "rgba(14,165,233,0.2)",
        active: isDark ? "rgba(14,165,233,0.65)" : "rgba(14,165,233,0.7)",
        speak: isDark ? "rgba(16,185,129,0.7)" : "rgba(16,185,129,0.75)",
        center: isDark ? "rgba(255,255,255,0.06)" : "rgba(0,0,0,0.05)",
      };
    }

    function draw() {
      state.animFrameId = requestAnimationFrame(draw);
      ctx.clearRect(0, 0, canvas.width, canvas.height);

      const w = canvas.width;
      const h = canvas.height;
      const mid = h / 2;
      const c = getThemeColors();

      // Center line
      ctx.beginPath();
      ctx.moveTo(0, mid);
      ctx.lineTo(w, mid);
      ctx.strokeStyle = c.center;
      ctx.lineWidth = 1;
      ctx.stroke();

      // Real microphone waveform when calling (and not speaking)
      if (state.isCalling && !state.isSpeaking && state.analyser && state.waveformData) {
        state.analyser.getByteFrequencyData(state.waveformData);
        const bars = state.waveformData.length;
        const barW = Math.max(2, w / bars);
        ctx.fillStyle = c.active;
        for (let i = 0; i < bars; i++) {
          const val = state.waveformData[i] / 255;
          const barH = Math.max(4, val * h * 0.72);
          ctx.fillRect(i * barW, mid - barH / 2, barW - 2, barH);
        }
        return;
      }

      state.waveformPhase += state.isSpeaking ? 0.07 : state.isCalling ? 0.05 : 0.025;
      const amp = state.isSpeaking ? h * 0.28 : state.isCalling ? h * 0.18 : h * 0.055;
      const baseColor = state.isSpeaking ? c.speak : state.isCalling ? c.active : c.idle;
      const layers = state.isSpeaking ? 4 : state.isCalling ? 3 : 2;

      for (let layer = 0; layer < layers; layer++) {
        ctx.beginPath();
        ctx.lineWidth = Math.max(1.2, 2.2 - layer * 0.4);
        const alpha = 1 - layer * 0.22;
        ctx.strokeStyle = baseColor.replace(/[\d.]+\)$/, (m) => (parseFloat(m) * alpha).toFixed(2) + ")");
        const phaseOff = layer * 1.05;
        const freqMul = 9 + layer * 1.5;
        const layerAmp = amp * (1 - layer * 0.18);

        for (let x = 0; x <= w; x += 3) {
          const nx = x / w;
          const env = Math.sin(nx * Math.PI);
          const y = mid + Math.sin(nx * freqMul + state.waveformPhase + phaseOff) * layerAmp * env;
          x === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
        }
        ctx.stroke();
      }
    }

    draw();
  }

  function escapeHtml(str) {
    if (!str) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
