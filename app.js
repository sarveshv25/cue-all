(() => {
  const state = {
    devicesVersion: 0,
    system_config: {
      volume: 0.85,
      muted: false,
      eq_enabled: true,
      eq_bands_db: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
      surround_width: 1.15,
      distance_attenuation: true,
      device_filter: "both",
      channel_mode: "auto",
      capture_backend: "WASAPI Loopback",
      capture_active: false,
      capture_sample_rate: 48000,
    },
    devices: [],
    sync_status: {
      in_sync: true,
      state: "locked",
      skew_ms: 0.0,
      dsp_latency_ms: 0.18,
      xrun_count: 0,
      hfp_protected: true,
      message: "Sync Locked · 0.0 ms",
    },
    dsp_latency_ms: 0.18,
    xrun_count: 0,
    eq_frequencies: [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000],
    eq_presets: {},
    selectedDeviceId: null,
    eqTarget: "master",
    activePreset: "party_circle",
    subzero_messages: [],
    subzero_ideas: [],
    subzero_suggestions: ["Check live sync", "Apply Bass Boost", "Scan devices", "Android OTA guide"],
    subzero_typing: false,
    chatCategory: "auto",
    chatOpen: false,
    draggingDeviceId: null,
  };

  const els = {
    splashScreen: document.getElementById("splash-screen"),
    splashTagline: document.getElementById("splash-tagline"),
    splashBarFill: document.getElementById("splash-bar-fill"),
    splashPct: document.getElementById("splash-pct"),
    workspaceGrid: document.getElementById("workspace-grid"),
    liveSyncPill: document.getElementById("live-sync-pill"),
    engineStatusDot: document.getElementById("engine-status-dot"),
    liveSyncLabel: document.getElementById("live-sync-label"),
    syncSkewVal: document.getElementById("sync-skew-val"),
    captureSourceVal: document.getElementById("capture-source-val"),
    dspLatencyVal: document.getElementById("dsp-latency-val"),
    xrunCountVal: document.getElementById("xrun-count-val"),
    hfpGuardVal: document.getElementById("hfp-guard-val"),
    btnScanDevices: document.getElementById("btn-scan-devices"),
    btnSubzeroToggle: document.getElementById("btn-subzero-toggle"),
    captureBadge: document.getElementById("capture-badge"),
    roomCanvas: document.getElementById("room-canvas"),
    linkedCountVal: document.getElementById("linked-count-val"),
    devicesList: document.getElementById("devices-list"),
    subzeroDrawer: document.getElementById("subzero-drawer"),
    btnSubzeroClear: document.getElementById("btn-subzero-clear"),
    btnSubzeroClose: document.getElementById("btn-subzero-close"),
    capEngineConfig: document.getElementById("cap-engine-config"),
    capHostInput: document.getElementById("cap-host-input"),
    btnCapHostSave: document.getElementById("btn-cap-host-save"),
    subzeroMessages: document.getElementById("subzero-messages"),
    subzeroIdeasBox: document.getElementById("subzero-ideas-box"),
    ideasCount: document.getElementById("ideas-count"),
    subzeroIdeasList: document.getElementById("subzero-ideas-list"),
    subzeroChips: document.getElementById("subzero-chips"),
    subzeroChatForm: document.getElementById("subzero-chat-form"),
    subzeroInput: document.getElementById("subzero-input"),
    masterScrollZone: document.getElementById("master-scroll-zone"),
    masterVolume: document.getElementById("master-volume"),
    masterVolumeVal: document.getElementById("master-volume-val"),
    btnMasterMute: document.getElementById("btn-master-mute"),
    bottomDeviceVols: document.getElementById("bottom-device-vols"),
    btnEqDropdown: document.getElementById("btn-eq-dropdown"),
    eqPopover: document.getElementById("eq-popover"),
    tabEqMaster: document.getElementById("tab-eq-master"),
    tabEqDevice: document.getElementById("tab-eq-device"),
    eqPresetSelect: document.getElementById("eq-preset-select"),
    btnEqReset: document.getElementById("btn-eq-reset"),
    eqBandsGrid: document.getElementById("eq-bands-grid"),
    toast: document.getElementById("toast"),
  };

  function runMinimumSplash(initPromise) {
    const startTs = performance.now();
    const MIN_MS = 3000;
    const taglines = [
      "Initializing lock-free 48.0 kHz spatial engine...",
      "Locking Bluetooth A2DP & Cubic ASRC clocks...",
      "Loading 10-band EQ & frosted glass studio...",
      "Every speaker. One room. Zero lag.",
    ];

    const animTimer = setInterval(() => {
      const elapsed = performance.now() - startTs;
      const frac = Math.min(0.96, elapsed / MIN_MS);
      const pct = Math.round(frac * 100);
      els.splashBarFill.style.width = `${pct}%`;
      els.splashPct.textContent = `${pct}%`;
      els.splashTagline.textContent = taglines[Math.min(taglines.length - 1, Math.floor(frac * taglines.length))];
    }, 80);

    initPromise.catch(() => {}).finally(() => {
      const elapsed = performance.now() - startTs;
      setTimeout(() => {
        clearInterval(animTimer);
        els.splashBarFill.style.width = "100%";
        els.splashPct.textContent = "100%";
        els.splashTagline.textContent = taglines[3];
        setTimeout(() => els.splashScreen.classList.add("fade-out"), 180);
      }, Math.max(0, MIN_MS - elapsed));
    });
  }

  function getApiOrigin() {
    if (window.Capacitor && window.Capacitor.isNativePlatform && window.Capacitor.isNativePlatform()) {
      return (localStorage.getItem("cue_server_origin") || "http://192.168.1.2:8765").replace(/\/+$/, "");
    }
    return "";
  }

  function resolveUrl(path) {
    const base = getApiOrigin();
    return base ? `${base}${path}` : path;
  }

  async function api(url, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(resolveUrl(url), opts);
    if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
    return res.json();
  }

  function showToast(msg, ms = 2200) {
    els.toast.textContent = msg;
    els.toast.classList.remove("hidden");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => els.toast.classList.add("hidden"), ms);
  }

  function formatFreq(hz) {
    return hz >= 1000 ? `${hz / 1000}k` : `${hz}`;
  }

  function attachWheelControl(zoneEl, sliderEl, stepSize, onValue) {
    if (!zoneEl || !sliderEl) return;
    zoneEl.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      const min = Number(sliderEl.min || 0);
      const max = Number(sliderEl.max || 100);
      const cur = Number(sliderEl.value || 0);
      const delta = ev.deltaY < 0 ? stepSize : -stepSize;
      const next = Math.max(min, Math.min(max, Math.round((cur + delta) * 10) / 10));
      sliderEl.value = String(next);
      onValue(next);
    }, { passive: false });
  }

  const throttledTimers = new Map();
  function throttleSend(key, fn, delayMs = 45) {
    if (throttledTimers.has(key)) clearTimeout(throttledTimers.get(key));
    throttledTimers.set(key, setTimeout(() => { throttledTimers.delete(key); fn(); }, delayMs));
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function getSelectedDevice() {
    return state.devices.find((d) => d.id === state.selectedDeviceId) || null;
  }

  async function initCapacitorAndLiveUpdate() {
    const cap = window.Capacitor;
    if (!cap || !cap.isNativePlatform || !cap.isNativePlatform()) return;
    els.capEngineConfig.classList.remove("hidden");
    els.capHostInput.value = getApiOrigin();
    try {
      const audioBridge = cap.Plugins && cap.Plugins.CueAllAudio;
      if (audioBridge && audioBridge.enforceA2dp) await audioBridge.enforceA2dp();

      const liveUpdate = cap.Plugins && cap.Plugins.LiveUpdate;
      if (!liveUpdate) return;
      await liveUpdate.ready();

      let manifestUrl = localStorage.getItem("cue_ota_manifest_url") || "";
      if (!manifestUrl) {
        try {
          const cfg = await fetch("ota-config.json").then((r) => (r.ok ? r.json() : {}));
          manifestUrl = cfg.otaManifestUrl || (cfg.githubRepo ? `https://api.github.com/repos/${cfg.githubRepo}/releases/latest` : "");
        } catch {}
      }
      if (!manifestUrl) return;

      const meta = await fetch(manifestUrl).then((r) => (r.ok ? r.json() : null));
      if (!meta) return;
      const bundleId = meta.bundleId || meta.tag_name || "";
      let zipUrl = meta.url || meta.releaseUrl || "";
      if (!zipUrl && Array.isArray(meta.assets)) {
        const asset = meta.assets.find((a) => a.name && a.name.endsWith(".zip"));
        if (asset) zipUrl = asset.browser_download_url;
      }
      if (!bundleId || !zipUrl) return;

      const current = await liveUpdate.getCurrentBundle();
      if (current && current.bundleId !== bundleId) {
        await liveUpdate.downloadBundle({ url: zipUrl, bundleId });
        await liveUpdate.setNextBundle({ bundleId });
        showToast(`OTA bundle ${bundleId} ready — restart to apply`);
      }
    } catch {}
  }

  function updateSyncUI() {
    const st = state.sync_status || { state: "locked", skew_ms: 0.0, hfp_protected: true };
    const isAligning = st.state === "aligning" || st.severity === "aligning";
    const skew = Number(st.skew_ms ?? 0).toFixed(1);
    const dsp = Number(state.dsp_latency_ms ?? st.dsp_latency_ms ?? 0).toFixed(2);
    const sys = state.system_config || {};

    els.engineStatusDot.classList.toggle("aligning", isAligning);
    els.liveSyncLabel.textContent = isAligning ? `Aligning · ${skew} ms` : `Sync Locked · ${skew} ms`;
    els.syncSkewVal.textContent = `${skew} ms`;
    els.dspLatencyVal.textContent = `${dsp} ms`;
    els.xrunCountVal.textContent = String(state.xrun_count ?? 0);
    els.hfpGuardVal.textContent = st.hfp_protected !== false ? "A2DP Locked" : "Standby";
    els.captureSourceVal.textContent = sys.capture_backend || "WASAPI Loopback";

    const capRate = ((sys.capture_sample_rate || 48000) / 1000).toFixed(1);
    els.captureBadge.textContent = sys.capture_active
      ? `${sys.capture_backend || "System Loopback"} · ${capRate} kHz Live`
      : `${sys.capture_backend || "System Loopback"} · Standby`;
  }

  function renderHeaderModes() {
    updateSyncUI();
    const sys = state.system_config;
    if (!sys) return;
    document.querySelectorAll("[data-device-filter]").forEach((b) => {
      b.classList.toggle("active", b.dataset.deviceFilter === sys.device_filter);
    });
    document.querySelectorAll("[data-channel-mode]").forEach((b) => {
      b.classList.toggle("active", b.dataset.channelMode === sys.channel_mode);
    });
  }

  function renderDevicesList() {
    const visible = state.devices.filter((d) => !d.is_hands_free);
    visible.sort((a, b) => {
      if ((a.connection_type === "bluetooth") !== (b.connection_type === "bluetooth")) {
        return a.connection_type === "bluetooth" ? -1 : 1;
      }
      if (a.enabled !== b.enabled) return a.enabled ? -1 : 1;
      return a.name.localeCompare(b.name);
    });

    els.linkedCountVal.textContent = `${visible.filter((d) => d.enabled).length} linked`;
    els.devicesList.innerHTML = "";

    if (visible.length === 0) {
      els.devicesList.innerHTML = `<div class="subtext">No audio endpoints found. Click Scan Devices.</div>`;
      return;
    }

    visible.forEach((dev) => {
      const row = document.createElement("div");
      row.className = "device-pill-row";
      const nativeK = ((dev.native_sample_rate || 48000) / 1000).toFixed(1);
      const rateStr = dev.native_sample_rate && dev.native_sample_rate !== 48000 ? `${nativeK}→48.0 kHz` : "48.0 kHz";
      const codec = dev.codec_label || (dev.connection_type === "bluetooth" ? "AAC" : "PCM");

      row.innerHTML = `
        <div class="device-pill-left">
          <span class="device-pill-name">${escapeHtml(dev.name)}</span>
          <span class="device-pill-meta mono">${escapeHtml(codec)} · ${rateStr} · +${Math.round(dev.compensating_delay_ms || 0)}ms auto</span>
        </div>
        <div class="device-pill-actions">
          <button class="link-btn-pill ${dev.enabled ? "linked" : ""}">${dev.enabled ? "Delink" : "Link"}</button>
          <div class="dropdown-anchor">
            <button class="btn-glass-sm dev-more-btn">•••</button>
            <div class="popover glass-popover hidden dev-more-pop">
              <div class="pop-row">
                <span>Delay <strong class="mono dev-delay-lbl">${Math.round(dev.delay_ms)}ms</strong></span>
                <input type="range" class="dev-delay-slider" min="0" max="250" value="${Math.min(250, Math.round(dev.delay_ms))}" />
              </div>
              <div class="pop-row">
                <span>Role</span>
                <select class="select-input dev-role-sel">
                  <option value="spatial">2D Spatial</option>
                  <option value="stereo">Party Sync</option>
                  <option value="front_left">Front Left</option>
                  <option value="front_right">Front Right</option>
                  <option value="center">Center</option>
                  <option value="surround_left">Surround L</option>
                  <option value="surround_right">Surround R</option>
                  <option value="subwoofer">Subwoofer</option>
                </select>
              </div>
              <div class="pop-row">
                <button class="btn-glass-sm dev-mute-btn">${dev.muted ? "Unmute" : "Mute"}</button>
                <button class="btn-glass-sm dev-solo-btn">${dev.solo ? "Unsolo" : "Solo"}</button>
              </div>
            </div>
          </div>
        </div>
      `;

      row.querySelector(".link-btn-pill").addEventListener("click", async () => {
        const updated = await api(`/api/devices/${encodeURIComponent(dev.id)}`, "PATCH", { enabled: !dev.enabled });
        Object.assign(dev, updated);
        state.selectedDeviceId = dev.id;
        renderAll();
      });

      const moreBtn = row.querySelector(".dev-more-btn");
      const morePop = row.querySelector(".dev-more-pop");
      moreBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        document.querySelectorAll(".dev-more-pop").forEach((p) => { if (p !== morePop) p.classList.add("hidden"); });
        morePop.classList.toggle("hidden");
      });

      const roleSel = row.querySelector(".dev-role-sel");
      roleSel.value = dev.role;
      roleSel.addEventListener("change", async (e) => {
        const updated = await api(`/api/devices/${encodeURIComponent(dev.id)}`, "PATCH", { role: e.target.value });
        Object.assign(dev, updated);
        drawRoomCanvas();
      });

      const delaySlider = row.querySelector(".dev-delay-slider");
      const delayLbl = row.querySelector(".dev-delay-lbl");
      const setDelay = (ms) => {
        dev.delay_ms = ms;
        delayLbl.textContent = `${ms}ms`;
        throttleSend(`delay-${dev.id}`, () => api(`/api/devices/${encodeURIComponent(dev.id)}`, "PATCH", { delay_ms: ms }));
      };
      delaySlider.addEventListener("input", (e) => setDelay(Number(e.target.value)));
      attachWheelControl(delaySlider, delaySlider, 5, setDelay);

      row.querySelector(".dev-mute-btn").addEventListener("click", async () => {
        const updated = await api(`/api/devices/${encodeURIComponent(dev.id)}`, "PATCH", { muted: !dev.muted });
        Object.assign(dev, updated);
        renderDevicesList();
      });

      row.querySelector(".dev-solo-btn").addEventListener("click", async () => {
        const updated = await api(`/api/devices/${encodeURIComponent(dev.id)}`, "PATCH", { solo: !dev.solo });
        Object.assign(dev, updated);
        renderDevicesList();
      });

      els.devicesList.appendChild(row);
    });
  }

  function renderBottomBar() {
    if (state.system_config) {
      const pct = Math.round((state.system_config.volume ?? 0.85) * 100);
      els.masterVolume.value = String(pct);
      els.masterVolumeVal.textContent = `${pct}%`;
      els.btnMasterMute.textContent = state.system_config.muted ? "🔇" : "🔊";
    }

    els.bottomDeviceVols.innerHTML = "";
    state.devices.filter((d) => d.enabled).forEach((dev) => {
      const pct = Math.round((dev.volume ?? 1.0) * 100);
      const chip = document.createElement("div");
      chip.className = "dev-vol-chip";
      chip.title = "Scroll wheel to adjust speaker volume · Double-click slider to reset 100%";
      const icon = dev.device_category === "earphones" ? "🎧" : "🔊";
      chip.innerHTML = `<span>${icon} ${escapeHtml(dev.name)}</span><input type="range" min="0" max="150" value="${pct}" /><strong class="mono">${pct}%</strong>`;
      const slider = chip.querySelector("input");
      const lbl = chip.querySelector("strong");
      const applyVol = (v) => {
        dev.volume = v / 100.0;
        lbl.textContent = `${v}%`;
        throttleSend(`vol-${dev.id}`, () => api(`/api/devices/${encodeURIComponent(dev.id)}`, "PATCH", { volume: dev.volume }));
      };
      slider.addEventListener("input", (e) => applyVol(Number(e.target.value)));
      slider.addEventListener("dblclick", () => {
        slider.value = "100";
        applyVol(100);
      });
      attachWheelControl(chip, slider, 3, applyVol);
      els.bottomDeviceVols.appendChild(chip);
    });
  }

  function renderEqPopover() {
    const dev = getSelectedDevice();
    const editingDevice = state.eqTarget === "device" && dev !== null;
    els.tabEqMaster.classList.toggle("active", !editingDevice);
    els.tabEqDevice.classList.toggle("active", editingDevice);
    const targetObj = editingDevice ? dev : state.system_config;
    if (!targetObj) return;

    els.eqBandsGrid.innerHTML = "";
    state.eq_frequencies.forEach((freq, idx) => {
      const db = Number((targetObj.eq_bands_db && targetObj.eq_bands_db[idx]) || 0);
      const col = document.createElement("div");
      col.className = "eq-band-col";
      col.innerHTML = `<span class="eq-db">${db > 0 ? "+" : ""}${db.toFixed(0)}</span><input type="range" class="eq-slider" min="-12" max="12" step="0.5" value="${db}" /><span class="eq-freq">${formatFreq(freq)}</span>`;
      const slider = col.querySelector(".eq-slider");
      const dbLbl = col.querySelector(".eq-db");
      const setBand = (val) => {
        targetObj.eq_bands_db[idx] = val;
        dbLbl.textContent = `${val > 0 ? "+" : ""}${val.toFixed(0)}`;
        sendCurrentEq();
      };
      slider.addEventListener("input", (e) => setBand(Number(e.target.value)));
      slider.addEventListener("dblclick", () => {
        slider.value = "0";
        setBand(0);
      });
      attachWheelControl(col, slider, 1, setBand);
      els.eqBandsGrid.appendChild(col);
    });
  }

  function sendCurrentEq() {
    const dev = getSelectedDevice();
    const editingDevice = state.eqTarget === "device" && dev !== null;
    if (editingDevice) throttleSend("eq-dev", () => api(`/api/devices/${encodeURIComponent(dev.id)}`, "PATCH", { eq_bands_db: dev.eq_bands_db }));
    else if (state.system_config) throttleSend("eq-master", () => api("/api/system", "PATCH", { eq_bands_db: state.system_config.eq_bands_db }));
  }

  function roomToCanvas(pos, w, h) {
    return {
      px: w / 2 + (pos?.x || 0) * (w * 0.41),
      py: h / 2 - (pos?.y || 0) * (h * 0.41),
    };
  }

  function canvasToRoom(px, py, w, h) {
    return {
      x: Math.max(-1, Math.min(1, Number(((px - w / 2) / (w * 0.41)).toFixed(2)))),
      y: Math.max(-1, Math.min(1, Number(((h / 2 - py) / (h * 0.41)).toFixed(2)))),
    };
  }

  function getCanvasCoords(ev) {
    const rect = els.roomCanvas.getBoundingClientRect();
    return {
      px: ((ev.clientX - rect.left) / rect.width) * els.roomCanvas.width,
      py: ((ev.clientY - rect.top) / rect.height) * els.roomCanvas.height,
    };
  }

  function drawRoomCanvas() {
    const canvas = els.roomCanvas;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    const cx = w / 2;
    const cy = h / 2;
    ctx.clearRect(0, 0, w, h);

    const maxR = Math.min(w, h) * 0.41;
    ctx.strokeStyle = "rgba(255,255,255,0.08)";
    ctx.lineWidth = 1;
    [0.35, 0.68, 1.0].forEach((s) => {
      ctx.beginPath();
      ctx.arc(cx, cy, maxR * s, 0, Math.PI * 2);
      ctx.stroke();
    });

    ctx.fillStyle = "rgba(255, 90, 31, 0.9)";
    ctx.beginPath();
    ctx.arc(cx, cy, 5, 0, Math.PI * 2);
    ctx.fill();
    ctx.font = '500 10px "JetBrains Mono", monospace';
    ctx.fillStyle = "#9AA0AE";
    ctx.textAlign = "center";
    ctx.fillText("YOU", cx, cy + 16);

    state.devices.filter((d) => d.enabled).forEach((dev) => {
      const { px, py } = roomToCanvas(dev.position, w, h);
      ctx.strokeStyle = "rgba(255, 255, 255, 0.16)";
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(px, py);
      ctx.stroke();

      const peak = Math.min(1, dev.peak_level || 0);
      if (peak > 0.02) {
        ctx.strokeStyle = `rgba(46, 204, 113, ${(0.25 + peak * 0.5).toFixed(2)})`;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.arc(px, py, 12 + peak * 7, 0, Math.PI * 2);
        ctx.stroke();
      }

      ctx.fillStyle = "rgba(22, 25, 32, 0.92)";
      ctx.strokeStyle = "rgba(255, 255, 255, 0.28)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(px, py, 10, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = "#2ECC71";
      ctx.beginPath();
      ctx.arc(px, py, 3, 0, Math.PI * 2);
      ctx.fill();

      const shortName = dev.name.replace(/^Headphones\s*\(|\)$/g, "").slice(0, 18);
      ctx.font = '500 11px "Inter", sans-serif';
      ctx.fillStyle = "#F2F4F7";
      ctx.fillText(shortName, px, py - 15);
    });
  }

  function renderSubZeroChat() {
    els.subzeroMessages.innerHTML = "";
    (state.subzero_messages || []).forEach((m) => {
      const bubble = document.createElement("div");
      bubble.className = `chat-msg ${m.role}`;
      bubble.innerHTML = `${escapeHtml(m.content)}${m.saved_log_id ? `<span class="chat-msg-meta mono">Logged · ${escapeHtml(m.saved_log_id)}</span>` : ""}`;
      els.subzeroMessages.appendChild(bubble);
    });
    if (state.subzero_typing) {
      const typing = document.createElement("div");
      typing.className = "chat-msg assistant typing";
      typing.innerHTML = `<span class="typing-dot"></span><span class="typing-dot"></span><span class="typing-dot"></span>`;
      els.subzeroMessages.appendChild(typing);
    }
    els.subzeroMessages.scrollTop = els.subzeroMessages.scrollHeight;

    els.subzeroChips.innerHTML = "";
    (state.subzero_suggestions || []).forEach((label) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "chat-chip";
      chip.textContent = label;
      chip.addEventListener("click", () => sendSubZeroMessage(label));
      els.subzeroChips.appendChild(chip);
    });

    const ideas = state.subzero_ideas || [];
    els.subzeroIdeasBox.classList.toggle("hidden", ideas.length === 0);
    els.ideasCount.textContent = String(ideas.length);
    els.subzeroIdeasList.innerHTML = "";
    ideas.slice(0, 8).forEach((item) => {
      const row = document.createElement("div");
      row.className = "idea-entry";
      const linkHtml = item.github_issue_url
        ? `<a class="idea-link mono" href="${escapeHtml(item.github_issue_url)}" target="_blank" rel="noopener">GitHub</a>`
        : "";
      row.innerHTML = `<span class="idea-text">${escapeHtml(item.text)}</span>${linkHtml}`;
      els.subzeroIdeasList.appendChild(row);
    });
  }

  function renderAll() {
    renderHeaderModes();
    renderDevicesList();
    renderBottomBar();
    renderEqPopover();
    drawRoomCanvas();
    renderSubZeroChat();
  }

  async function loadInitialState() {
    const data = await api("/api/state");
    state.devicesVersion = data.devices_version || 1;
    state.system_config = data.system_config || state.system_config;
    state.devices = data.devices || [];
    state.sync_status = data.sync_status || state.sync_status;
    state.dsp_latency_ms = data.dsp_latency_ms ?? 0.18;
    state.xrun_count = data.xrun_count ?? 0;
    state.eq_frequencies = data.eq_frequencies || state.eq_frequencies;
    state.eq_presets = data.eq_presets || {};
    state.subzero_messages = data.subzero_messages || [];
    state.subzero_ideas = data.subzero_ideas || [];
    if (!state.selectedDeviceId && state.devices.length > 0) {
      const pref = state.devices.find((d) => d.enabled) || state.devices[0];
      state.selectedDeviceId = pref.id;
    }
    renderAll();
  }

  // Events
  els.roomCanvas.addEventListener("pointerdown", (ev) => {
    const { px, py } = getCanvasCoords(ev);
    const linked = state.devices.filter((d) => d.enabled);
    for (let i = linked.length - 1; i >= 0; i -= 1) {
      const n = roomToCanvas(linked[i].position, els.roomCanvas.width, els.roomCanvas.height);
      if (Math.hypot(px - n.px, py - n.py) <= 20) {
        state.draggingDeviceId = linked[i].id;
        els.roomCanvas.setPointerCapture(ev.pointerId);
        return;
      }
    }
  });

  els.roomCanvas.addEventListener("pointermove", (ev) => {
    if (!state.draggingDeviceId) return;
    const dev = state.devices.find((d) => d.id === state.draggingDeviceId);
    if (!dev) return;
    const { px, py } = getCanvasCoords(ev);
    dev.position = canvasToRoom(px, py, els.roomCanvas.width, els.roomCanvas.height);
    if (dev.role !== "spatial") dev.role = "spatial";
    drawRoomCanvas();
    throttleSend(`pos-${dev.id}`, () => api(`/api/devices/${encodeURIComponent(dev.id)}`, "PATCH", { position: dev.position, role: dev.role }));
  });

  els.roomCanvas.addEventListener("pointerup", () => { state.draggingDeviceId = null; });

  document.querySelectorAll("[data-device-filter]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.system_config = await api("/api/system", "PATCH", { device_filter: btn.dataset.deviceFilter });
      await loadInitialState();
    });
  });

  document.querySelectorAll("[data-channel-mode]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.system_config = await api("/api/system", "PATCH", { channel_mode: btn.dataset.channelMode });
      renderHeaderModes();
    });
  });

  document.querySelectorAll("[data-room-preset]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.activePreset = btn.dataset.roomPreset;
      document.querySelectorAll("[data-room-preset]").forEach((b) => b.classList.toggle("active", b === btn));
      const res = await api("/api/room/preset", "POST", { preset: state.activePreset });
      state.devices = res.devices;
      drawRoomCanvas();
    });
  });

  els.btnScanDevices.addEventListener("click", async () => {
    showToast("Scanning audio endpoints...");
    const res = await api("/api/devices/refresh", "POST");
    state.devices = res.devices || [];
    state.sync_status = res.sync_status || state.sync_status;
    state.system_config = res.system_config || state.system_config;
    renderAll();
  });

  const setMasterVolPct = (pct) => {
    els.masterVolumeVal.textContent = `${pct}%`;
    if (state.system_config) state.system_config.volume = pct / 100.0;
    throttleSend("master-vol", () => api("/api/system", "PATCH", { volume: pct / 100.0 }));
  };
  els.masterVolume.addEventListener("input", (e) => setMasterVolPct(Number(e.target.value)));
  els.masterVolume.addEventListener("dblclick", () => {
    els.masterVolume.value = "85";
    setMasterVolPct(85);
  });
  attachWheelControl(els.masterScrollZone, els.masterVolume, 3, setMasterVolPct);

  els.btnMasterMute.addEventListener("click", async () => {
    if (!state.system_config) return;
    state.system_config = await api("/api/system", "PATCH", { muted: !state.system_config.muted });
    renderBottomBar();
  });

  els.btnEqDropdown.addEventListener("click", (e) => { e.stopPropagation(); els.eqPopover.classList.toggle("hidden"); });

  document.addEventListener("click", (e) => {
    if (!e.target.closest(".dropdown-anchor")) {
      els.eqPopover.classList.add("hidden");
      document.querySelectorAll(".dev-more-pop").forEach((p) => p.classList.add("hidden"));
    }
  });

  els.tabEqMaster.addEventListener("click", () => { state.eqTarget = "master"; renderEqPopover(); });
  els.tabEqDevice.addEventListener("click", () => {
    if (!getSelectedDevice()) return showToast("Link a speaker first");
    state.eqTarget = "device";
    renderEqPopover();
  });
  els.eqPresetSelect.addEventListener("change", (e) => {
    const preset = state.eq_presets[e.target.value];
    if (!preset) return;
    const dev = getSelectedDevice();
    if (state.eqTarget === "device" && dev) dev.eq_bands_db = [...preset];
    else if (state.system_config) state.system_config.eq_bands_db = [...preset];
    renderEqPopover();
    sendCurrentEq();
  });
  els.btnEqReset.addEventListener("click", () => {
    const flat = new Array(10).fill(0);
    const dev = getSelectedDevice();
    if (state.eqTarget === "device" && dev) dev.eq_bands_db = flat;
    else if (state.system_config) state.system_config.eq_bands_db = flat;
    renderEqPopover();
    sendCurrentEq();
  });

  function setChatOpen(open) {
    state.chatOpen = open;
    els.subzeroDrawer.classList.toggle("hidden", !open);
    els.workspaceGrid.classList.toggle("chat-open", open);
    els.btnSubzeroToggle.classList.toggle("active", open);
    if (open) {
      els.subzeroInput.focus();
      els.subzeroMessages.scrollTop = els.subzeroMessages.scrollHeight;
    }
  }
  els.btnSubzeroToggle.addEventListener("click", () => setChatOpen(!state.chatOpen));
  els.btnSubzeroClose.addEventListener("click", () => setChatOpen(false));

  document.querySelectorAll("[data-chat-cat]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.chatCategory = btn.dataset.chatCat;
      document.querySelectorAll("[data-chat-cat]").forEach((b) => b.classList.toggle("active", b === btn));
    });
  });

  async function sendSubZeroMessage(msgText) {
    const msg = (msgText || "").trim();
    if (!msg || state.subzero_typing) return;
    state.subzero_messages = [
      ...(state.subzero_messages || []),
      { id: "pending-user", role: "user", category: state.chatCategory, content: msg },
    ];
    state.subzero_typing = true;
    renderSubZeroChat();
    try {
      const res = await api("/api/subzero/chat", "POST", { message: msg, category: state.chatCategory });
      state.subzero_messages = res.messages || state.subzero_messages;
      state.subzero_ideas = res.ideas || state.subzero_ideas;
      if (Array.isArray(res.suggestions) && res.suggestions.length) {
        state.subzero_suggestions = res.suggestions;
      }
      if (res.state) {
        applyState(res.state);
      }
    } finally {
      state.subzero_typing = false;
      renderSubZeroChat();
    }
  }

  els.btnSubzeroClear.addEventListener("click", async () => {
    const res = await api("/api/subzero/chat", "DELETE");
    state.subzero_messages = res.messages || [];
    state.subzero_ideas = res.ideas || state.subzero_ideas;
    state.subzero_suggestions = ["Check live sync", "Apply Bass Boost", "Scan devices", "Android OTA guide"];
    renderSubZeroChat();
  });

  els.subzeroChatForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = els.subzeroInput.value.trim();
    if (!msg) return;
    els.subzeroInput.value = "";
    await sendSubZeroMessage(msg);
  });

  els.btnCapHostSave.addEventListener("click", () => {
    const val = (els.capHostInput.value || "").trim().replace(/\/+$/, "");
    if (!val.startsWith("http")) return showToast("Enter a valid http://host:8765 URL");
    localStorage.setItem("cue_server_origin", val);
    showToast(`Engine linked to ${val}`);
    loadInitialState().then(connectTelemetry);
  });

  function connectTelemetry() {
    const origin = getApiOrigin();
    const wsUrl = origin
      ? `${origin.replace(/^http/, "ws")}/ws/telemetry`
      : `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/ws/telemetry`;
    const ws = new WebSocket(wsUrl);
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.devices_version && msg.devices_version !== state.devicesVersion) {
        state.devicesVersion = msg.devices_version;
        loadInitialState();
        return;
      }
      if (typeof msg.dsp_latency_ms === "number") state.dsp_latency_ms = msg.dsp_latency_ms;
      if (typeof msg.xrun_count === "number") state.xrun_count = msg.xrun_count;
      if (msg.sync_status) state.sync_status = msg.sync_status;
      if (msg.system_config) state.system_config = msg.system_config;
      if (Array.isArray(msg.device_meters)) {
        msg.device_meters.forEach((m) => {
          const d = state.devices.find((x) => x.id === m.id);
          if (d) {
            d.peak_level = m.peak_level;
            d.buffer_health_ms = m.buffer_health_ms;
          }
        });
      }
      updateSyncUI();
      drawRoomCanvas();
    };
    ws.onclose = () => setTimeout(connectTelemetry, 1500);
  }

  initCapacitorAndLiveUpdate();
  runMinimumSplash(loadInitialState().then(connectTelemetry));
})();
