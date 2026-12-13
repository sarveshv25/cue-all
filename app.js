(() => {
  const state = {
    devicesVersion: 0,
    master: null,
    devices: [],
    loopback_sources: [],
    player: null,
    dj: { enabled: false, subzero_mode: "idle", transition_mode: "bass_swap", crossfade_sec: 8, next_track_id: null, tempo_sync_pct: 0 },
    subzero_genres: [],
    jam: { active: false, room_code: "", host_ip: "127.0.0.1", port: 8765, join_url: "", guest_count: 0, guests: [], queue: [] },
    dsp_latency_ms: 0.25,
    xrun_count: 0,
    sync_status: { in_sync: true, state: "locked", skew_ms: 0.0, drift_ms: 0, severity: "ok", hfp_protected: true, message: "" },
    eq_frequencies: [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000],
    eq_presets: {},
    selectedDeviceId: null,
    eqTarget: "master",
    activePreset: "party_circle",
    activeGenre: "bollywood",
    draggingDeviceId: null,
    seeking: false,
  };

  const els = {
    splashScreen: document.getElementById("splash-screen"),
    splashTagline: document.getElementById("splash-tagline"),
    splashBarFill: document.getElementById("splash-bar-fill"),
    splashPct: document.getElementById("splash-pct"),
    liveSyncPill: document.getElementById("live-sync-pill"),
    liveSyncLabel: document.getElementById("live-sync-label"),
    engineStatusDot: document.getElementById("engine-status-dot"),
    syncSkewVal: document.getElementById("sync-skew-val"),
    dspLatencyVal: document.getElementById("dsp-latency-val"),
    hfpGuardVal: document.getElementById("hfp-guard-val"),
    xrunCountVal: document.getElementById("xrun-count-val"),
    activeCountBadge: document.getElementById("active-count-badge"),
    tabViewPlayer: document.getElementById("tab-view-player"),
    tabViewRoom: document.getElementById("tab-view-room"),
    viewPlayer: document.getElementById("view-player"),
    viewRoom: document.getElementById("view-room"),
    btnSourceDropdown: document.getElementById("btn-source-dropdown"),
    sourcePopover: document.getElementById("source-popover"),
    loopbackSelect: document.getElementById("loopback-select"),
    capHostRow: document.getElementById("cap-host-row"),
    capHostInput: document.getElementById("cap-host-input"),
    btnCapHostSave: document.getElementById("btn-cap-host-save"),
    btnJamModal: document.getElementById("btn-jam-modal"),
    jamModal: document.getElementById("jam-modal"),
    btnJamClose: document.getElementById("btn-jam-close"),
    btnJamToggle: document.getElementById("btn-jam-toggle"),
    jamActiveBody: document.getElementById("jam-active-body"),
    jamQr: document.getElementById("jam-qr"),
    jamRoomCode: document.getElementById("jam-room-code"),
    jamJoinUrl: document.getElementById("jam-join-url"),
    jamGuestCount: document.getElementById("jam-guest-count"),
    jamGuestsList: document.getElementById("jam-guests-list"),
    jamQueueList: document.getElementById("jam-queue-list"),
    playerDeckDisc: document.getElementById("player-deck-disc"),
    deckBpmLabel: document.getElementById("deck-bpm-label"),
    nowPlayingTitle: document.getElementById("now-playing-title"),
    nowPlayingSub: document.getElementById("now-playing-sub"),
    btnLikeTrack: document.getElementById("btn-like-track"),
    seekScrollZone: document.getElementById("seek-scroll-zone"),
    timeCurrent: document.getElementById("time-current"),
    seekBar: document.getElementById("seek-bar"),
    timeTotal: document.getElementById("time-total"),
    btnPrev: document.getElementById("btn-prev"),
    btnPlayPause: document.getElementById("btn-play-pause"),
    btnSkipNext: document.getElementById("btn-skip-next"),
    btnLoopToggle: document.getElementById("btn-loop-toggle"),
    fileUpload: document.getElementById("file-upload"),
    playlistSelect: document.getElementById("playlist-select"),
    genrePillsRow: document.getElementById("genre-pills-row"),
    musicSearchInput: document.getElementById("music-search-input"),
    btnMusicSearch: document.getElementById("btn-music-search"),
    btnInstantAuto: document.getElementById("btn-instant-auto"),
    musicResultsList: document.getElementById("music-results-list"),
    upNextTitle: document.getElementById("up-next-title"),
    subzeroBadge: document.getElementById("subzero-badge"),
    subzeroModeBtn: document.getElementById("subzero-mode-btn"),
    btnSubzeroRefresh: document.getElementById("btn-subzero-refresh"),
    queueStrip: document.getElementById("queue-strip"),
    btnDjSettings: document.getElementById("btn-dj-settings"),
    djPopover: document.getElementById("dj-popover"),
    djTransitionMode: document.getElementById("dj-transition-mode"),
    djCrossfadeSec: document.getElementById("dj-crossfade-sec"),
    djCrossfadeVal: document.getElementById("dj-crossfade-val"),
    djTempoBadge: document.getElementById("dj-tempo-badge"),
    btnDjTransitionNow: document.getElementById("btn-dj-transition-now"),
    roomCanvas: document.getElementById("room-canvas"),
    btnRefreshDevices: document.getElementById("btn-refresh-devices"),
    devicesList: document.getElementById("devices-list"),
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
    const MIN_MS = 3200;
    const taglines = [
      "Initializing lock-free 48.0 kHz SPSC spatial engine...",
      "Resampling Bluetooth endpoints & scanning room layout...",
      "Loading SubZero AI genre playlists & frosted studio...",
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
        setTimeout(() => els.splashScreen.classList.add("fade-out"), 200);
      }, Math.max(0, MIN_MS - elapsed));
    });
  }

  function showToast(msg, ms = 2100) {
    els.toast.textContent = msg;
    els.toast.classList.remove("hidden");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => els.toast.classList.add("hidden"), ms);
  }

  function formatTime(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    return `${Math.floor(s / 60)}:${(s % 60).toString().padStart(2, "0")}`;
  }

  function formatFreq(hz) {
    return hz >= 1000 ? `${hz / 1000}k` : `${hz}`;
  }

  // Reusable Mouse-Wheel Scroll Adjuster for sliders/zones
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

  async function initCapacitorAndLiveUpdate() {
    const cap = window.Capacitor;
    if (!cap || !cap.isNativePlatform || !cap.isNativePlatform()) return;
    els.capHostRow.classList.remove("hidden");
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
      let bundleId = meta.bundleId || meta.tag_name || "";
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

  const throttledTimers = new Map();
  function throttleSend(key, fn, delayMs = 45) {
    if (throttledTimers.has(key)) clearTimeout(throttledTimers.get(key));
    throttledTimers.set(key, setTimeout(() => { throttledTimers.delete(key); fn(); }, delayMs));
  }

  function getSelectedDevice() {
    return state.devices.find((d) => d.id === state.selectedDeviceId) || null;
  }

  async function loadInitialState() {
    const data = await api("/api/state");
    state.devicesVersion = data.devices_version || 1;
    state.master = data.master;
    state.devices = data.devices || [];
    state.loopback_sources = data.loopback_sources || [];
    state.sync_status = data.sync_status || state.sync_status;
    state.player = data.player;
    state.dj = data.dj_state || state.dj;
    state.subzero_genres = data.subzero_genres || [
      { id: "bollywood", label: "Bollywood", vibe: "bollywood" },
      { id: "pop", label: "Pop Hits", vibe: "pop" },
      { id: "edm", label: "EDM / House", vibe: "edm" },
      { id: "hiphop", label: "Hip-Hop", vibe: "hiphop" },
      { id: "party", label: "Club / Party", vibe: "party" },
      { id: "chill", label: "Chill / Lo-Fi", vibe: "chill" },
      { id: "rock", label: "Rock / Indie", vibe: "rock" },
      { id: "local", label: "Local Files", vibe: "local" },
    ];
    state.jam = data.jam_session || state.jam;
    state.dsp_latency_ms = data.dsp_latency_ms ?? 0.25;
    state.xrun_count = data.xrun_count ?? 0;
    state.eq_frequencies = data.eq_frequencies || state.eq_frequencies;
    state.eq_presets = data.eq_presets || {};

    if (!state.selectedDeviceId && state.devices.length > 0) {
      const pref = state.devices.find((d) => d.enabled) || state.devices[0];
      state.selectedDeviceId = pref.id;
    }
    renderAll();
    loadGenrePlaylist(state.activeGenre);
  }

  function renderAll() {
    renderHeaderAndModes();
    renderPlayer();
    renderGenrePills();
    renderSubZeroAndQueue();
    renderDevicesList();
    renderBottomBar();
    renderEqPopover();
    renderJamModal();
    drawRoomCanvas();
  }

  function updateLiveSyncUI() {
    const lat = Number(state.dsp_latency_ms || 0).toFixed(2);
    const st = state.sync_status || { state: "locked", skew_ms: 0.0, hfp_protected: true };
    const isAligning = st.state === "aligning" || st.severity === "aligning";
    const skew = Number(st.skew_ms ?? st.drift_ms ?? 0).toFixed(1);

    els.dspLatencyVal.textContent = `${lat} ms`;
    els.syncSkewVal.textContent = `${skew} ms`;
    els.xrunCountVal.textContent = String(state.xrun_count || 0);
    els.hfpGuardVal.textContent = st.hfp_protected !== false ? "A2DP Locked" : "Standard";
    els.engineStatusDot.classList.toggle("aligning", isAligning);
    els.liveSyncLabel.textContent = isAligning ? "ALIGNING" : "LIVE SYNC";
  }

  function renderHeaderAndModes() {
    updateLiveSyncUI();
    els.activeCountBadge.textContent = String(state.devices.filter((d) => d.enabled).length);

    if (!state.master) return;
    const mode = state.master.source_mode;
    const modeNames = { player: "SubZero & Local ▾", loopback: "System Audio ▾" };
    els.btnSourceDropdown.textContent = modeNames[mode] || "SubZero & Local ▾";

    document.querySelectorAll("[data-source-mode]").forEach((b) => {
      b.classList.toggle("active", b.dataset.sourceMode === mode);
    });

    els.loopbackSelect.classList.toggle("hidden", mode !== "loopback");
    els.loopbackSelect.innerHTML = "";
    state.loopback_sources.forEach((lb) => {
      const opt = document.createElement("option");
      opt.value = String(lb.device_index);
      opt.textContent = lb.name;
      if (lb.device_index === state.master.loopback_device_index) opt.selected = true;
      els.loopbackSelect.appendChild(opt);
    });

    document.querySelectorAll("[data-device-filter]").forEach((b) => {
      b.classList.toggle("active", b.dataset.deviceFilter === state.master.device_filter);
    });
    document.querySelectorAll("[data-channel-mode]").forEach((b) => {
      b.classList.toggle("active", b.dataset.channelMode === state.master.channel_mode);
    });

    els.btnJamModal.textContent = state.jam.active ? `Jam · ${state.jam.room_code}` : "Start Jam";
  }

  function renderPlayer() {
    if (!state.player) return;
    els.btnPlayPause.textContent = state.player.playing ? "❚❚" : "▶";
    els.playerDeckDisc.classList.toggle("spinning", Boolean(state.player.playing));
    els.btnLoopToggle.classList.toggle("active", Boolean(state.player.loop));

    const cur = state.player.playlist.find((t) => t.id === state.player.current_track_id);
    if (cur) {
      els.nowPlayingTitle.textContent = cur.title;
      els.nowPlayingSub.textContent = `${cur.artist || "cue (all)"} · ${cur.bpm || 120} BPM`;
      els.deckBpmLabel.textContent = String(Math.round(cur.bpm || 120));
      els.btnLikeTrack.classList.toggle("liked", Boolean(cur.liked));
    }
    updatePlayerTimeUI();
  }

  function updatePlayerTimeUI() {
    if (!state.player) return;
    const dur = Math.max(0.1, state.player.duration_sec || 0);
    const pos = Math.min(dur, state.player.position_sec || 0);
    els.timeCurrent.textContent = formatTime(pos);
    els.timeTotal.textContent = formatTime(state.player.duration_sec || 0);
    if (!state.seeking) {
      els.seekBar.max = String(dur);
      els.seekBar.value = String(pos);
    }
  }

  function renderGenrePills() {
    els.genrePillsRow.innerHTML = "";
    const list = [...(state.subzero_genres || [])];
    if (!list.some((g) => g.id === "local")) {
      list.push({ id: "local", label: "Local Files", vibe: "local" });
    }
    list.forEach((g) => {
      const btn = document.createElement("button");
      btn.className = `vibe-pill ${state.activeGenre === g.id ? "active" : ""}`;
      btn.textContent = g.label;
      btn.addEventListener("click", () => {
        state.activeGenre = g.id;
        els.musicSearchInput.value = "";
        renderGenrePills();
        loadGenrePlaylist(g.vibe || g.id);
      });
      els.genrePillsRow.appendChild(btn);
    });
  }

  function renderSubZeroAndQueue() {
    const dj = state.dj;
    const isDrop = dj.subzero_mode === "drop" && dj.enabled;
    els.subzeroModeBtn.classList.toggle("active", isDrop);
    els.subzeroModeBtn.textContent = isDrop ? "SubZero: Drop" : "SubZero: Idle";
    els.djTransitionMode.value = dj.transition_mode || "bass_swap";
    const xfade = Math.round(dj.crossfade_sec || 8);
    els.djCrossfadeSec.value = String(xfade);
    els.djCrossfadeVal.textContent = `${xfade}s`;
    const sync = Number(dj.tempo_sync_pct || 0);
    els.djTempoBadge.textContent = `${sync >= 0 ? "+" : ""}${sync.toFixed(1)}%`;

    const queue = state.player?.queue || [];
    const nextTrk = queue[0];
    els.upNextTitle.textContent = nextTrk
      ? `${nextTrk.title} (${formatTime(nextTrk.duration_sec)} · ${nextTrk.bpm || 120} BPM)`
      : "Slide any track below to queue next";
    els.subzeroBadge.classList.toggle("hidden", !nextTrk);

    els.queueStrip.classList.toggle("hidden", queue.length === 0);
    els.queueStrip.innerHTML = "";
    queue.slice(0, 6).forEach((q, idx) => {
      const chip = document.createElement("div");
      chip.className = "queue-chip";
      chip.innerHTML = `<span class="mono">#${idx + 1}</span> <span>${q.title}</span> <button title="Remove">✕</button>`;
      chip.querySelector("button").addEventListener("click", async () => {
        const res = await api(`/api/queue/${encodeURIComponent(q.id)}`, "DELETE");
        state.player = res.player;
        state.dj = res.dj_state;
        renderSubZeroAndQueue();
      });
      els.queueStrip.appendChild(chip);
    });
  }

  async function queueTrackFromRow(t) {
    const res = await api("/api/queue/add", "POST", {
      track_id: t.local_id || null,
      title: t.title,
      artist: t.artist || "Artist",
      artwork_url: t.artwork_url || "",
      genre: t.genre || state.activeGenre,
      stream_url: t.stream_url || "",
      duration_sec: t.duration_sec || 180,
      bpm: t.bpm || 122,
      energy: t.energy || 0.72,
      play_next: false,
    });
    state.player = res.player;
    state.dj = res.dj_state;
    renderSubZeroAndQueue();
    showToast(`Queued "${t.title}"`);
  }

  async function playTrackDirectly(t) {
    // Pure, immediate selection -> optimistic title update + non-blocking stream start!
    els.nowPlayingTitle.textContent = t.title;
    els.nowPlayingSub.textContent = `${t.artist || "Artist"} · Starting...`;
    if (t.local_id) {
      state.player = await api("/api/player/control", "POST", { action: "play", track_id: t.local_id });
      renderPlayer();
      return;
    }
    const played = await api("/api/music/play", "POST", {
      title: t.title,
      artist: t.artist || "Artist",
      artwork_url: t.artwork_url || "",
      genre: t.genre || state.activeGenre,
      stream_url: t.stream_url || "",
      source: "local",
      duration_sec: t.duration_sec || 180,
    });
    state.player = played.player;
    renderPlayer();
  }

  function renderTrackPickerRows(tracks) {
    els.musicResultsList.innerHTML = "";
    if (!tracks || tracks.length === 0) {
      els.musicResultsList.innerHTML = `<div class="subtext">No tracks found. Try another search or genre.</div>`;
      return;
    }
    tracks.forEach((t) => {
      const row = document.createElement("div");
      row.className = "music-row";
      row.innerHTML = `
        <div class="music-row-left">
          ${t.artwork_url ? `<img class="music-row-art" src="${t.artwork_url}" onerror="this.style.display='none'" alt="" />` : `<div class="music-row-art"></div>`}
          <div class="music-row-meta">
            <span class="music-row-title">${t.title}</span>
            <span class="music-row-artist">${t.artist} · ${formatTime(t.duration_sec)}</span>
          </div>
        </div>
        <div class="music-row-actions">
          <div class="slide-cue-track" title="Slide right or click to add to queue">
            <div class="slide-cue-fill"></div>
            <div class="slide-cue-knob">→</div>
            <span class="slide-cue-label">Slide Cue</span>
          </div>
          <button class="btn-white-pill act-play">Play</button>
        </div>
      `;

      // Slide-to-Queue gesture (both drag-slide AND quick tap on slide pill!)
      const slideTrack = row.querySelector(".slide-cue-track");
      const slideKnob = row.querySelector(".slide-cue-knob");
      const slideFill = row.querySelector(".slide-cue-fill");
      let sliding = false;
      let startX = 0;
      let draggedPx = 0;

      const finishSlide = () => {
        if (!sliding) return;
        sliding = false;
        if (draggedPx >= 36 || draggedPx < 5) {
          // Completed slide OR quick tap -> queue smoothly!
          slideTrack.classList.add("cued");
          row.classList.add("queued-flash");
          queueTrackFromRow(t);
          setTimeout(() => {
            slideTrack.classList.remove("cued");
            row.classList.remove("queued-flash");
            slideKnob.style.transform = "";
            slideFill.style.width = "";
          }, 900);
        } else {
          slideKnob.style.transform = "";
          slideFill.style.width = "";
        }
      };

      slideTrack.addEventListener("pointerdown", (ev) => {
        ev.stopPropagation();
        sliding = true;
        startX = ev.clientX;
        draggedPx = 0;
        slideTrack.setPointerCapture(ev.pointerId);
      });
      slideTrack.addEventListener("pointermove", (ev) => {
        if (!sliding) return;
        draggedPx = Math.max(0, Math.min(82, ev.clientX - startX));
        slideKnob.style.transform = `translateX(${draggedPx}px)`;
        slideFill.style.width = `${Math.round((draggedPx / 82) * 100)}%`;
      });
      slideTrack.addEventListener("pointerup", finishSlide);
      slideTrack.addEventListener("pointercancel", finishSlide);

      // Direct Play Button
      row.querySelector(".act-play").addEventListener("click", (ev) => {
        ev.stopPropagation();
        playTrackDirectly(t);
      });

      els.musicResultsList.appendChild(row);
    });
  }

  async function loadGenrePlaylist(vibeOrQuery, isSearch = false) {
    if (!isSearch && vibeOrQuery === "local") {
      const locals = (state.player?.playlist || []).map((t) => ({
        local_id: t.id,
        title: t.title,
        artist: t.artist,
        duration_sec: t.duration_sec,
        genre: t.genre,
      }));
      renderTrackPickerRows(locals);
      return;
    }

    const q = isSearch ? vibeOrQuery : "";
    const vibe = isSearch ? state.activeGenre : vibeOrQuery;
    els.musicResultsList.innerHTML = `<div class="subtext">Loading ${isSearch ? `"${q}"` : vibe} playlist...</div>`;
    try {
      const res = await api(`/api/music/search?q=${encodeURIComponent(q)}&vibe=${encodeURIComponent(vibe)}`);
      renderTrackPickerRows(res.tracks || []);
    } catch {
      els.musicResultsList.innerHTML = `<div class="subtext">Could not load tracks. Check connection or use + Local File.</div>`;
    }
  }

  function renderDevicesList() {
    els.devicesList.innerHTML = "";
    if (state.devices.length === 0) {
      els.devicesList.innerHTML = `<div class="subtext">No audio endpoints found. Click Scan Devices.</div>`;
      return;
    }

    const sorted = [...state.devices].sort((a, b) => {
      if (a.enabled !== b.enabled) return a.enabled ? -1 : 1;
      if ((a.connection_type === "bluetooth") !== (b.connection_type === "bluetooth")) return a.connection_type === "bluetooth" ? -1 : 1;
      return a.name.localeCompare(b.name);
    });

    sorted.forEach((dev) => {
      const row = document.createElement("div");
      row.className = "device-pill-row";
      const nativeK = ((dev.native_sample_rate || 48000) / 1000).toFixed(1);
      const compDelay = Math.round(dev.compensating_delay_ms || 0);
      const rateBadge = dev.native_sample_rate && dev.native_sample_rate !== 48000 ? `${nativeK}→48.0 kHz ASRC` : "48.0 kHz Float32";
      row.innerHTML = `
        <div class="device-pill-left">
          <span class="device-pill-name">${dev.name}</span>
          <span class="device-pill-meta mono">${dev.connection_type} · ${rateBadge} · auto +${compDelay}ms / user ${Math.round(dev.delay_ms)}ms</span>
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
                <button class="btn-glass-sm dev-ping-btn">Ping</button>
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

      row.querySelector(".dev-ping-btn").addEventListener("click", async () => {
        await api(`/api/devices/${encodeURIComponent(dev.id)}/ping`, "POST");
        showToast(`Pinging "${dev.name}"`);
      });

      els.devicesList.appendChild(row);
    });
  }

  function renderBottomBar() {
    if (state.master) {
      const pct = Math.round(state.master.volume * 100);
      els.masterVolume.value = String(pct);
      els.masterVolumeVal.textContent = `${pct}%`;
      els.btnMasterMute.textContent = state.master.muted ? "🔇" : "🔊";
    }

    els.bottomDeviceVols.innerHTML = "";
    state.devices.filter((d) => d.enabled).forEach((dev) => {
      const pct = Math.round(dev.volume * 100);
      const chip = document.createElement("div");
      chip.className = "dev-vol-chip";
      chip.title = "Scroll wheel to adjust speaker volume · Double-click slider to reset 100%";
      const icon = dev.device_category === "earphones" ? "🎧" : "🔊";
      chip.innerHTML = `<span>${icon} ${dev.name}</span><input type="range" min="0" max="150" value="${pct}" /><strong class="mono">${pct}%</strong>`;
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
    const targetObj = editingDevice ? dev : state.master;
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
    else if (state.master) throttleSend("eq-master", () => api("/api/master", "PATCH", { eq_bands_db: state.master.eq_bands_db }));
  }

  async function refreshJamQR() {
    try {
      const res = await fetch(resolveUrl("/api/jam/qr"));
      if (res.ok) els.jamQr.innerHTML = await res.text();
    } catch {}
  }

  function renderJamModal() {
    const jam = state.jam;
    els.btnJamToggle.textContent = jam.active ? "End Jam" : "Start Jam";
    els.jamRoomCode.textContent = jam.room_code || "------";
    els.jamActiveBody.classList.toggle("hidden", !jam.active);
    els.jamJoinUrl.textContent = jam.join_url || "";
    els.jamGuestCount.textContent = String(jam.guest_count || 0);

    els.jamGuestsList.innerHTML = "";
    if ((jam.guests || []).length === 0) {
      els.jamGuestsList.innerHTML = `<div class="subtext">No guests connected yet.</div>`;
    } else {
      jam.guests.forEach((g) => {
        const row = document.createElement("div");
        row.className = "jam-item";
        row.innerHTML = `<span>${g.name}</span><button class="btn-glass-sm">Kick</button>`;
        row.querySelector("button").addEventListener("click", async () => {
          state.jam = await api(`/api/jam/guests/${encodeURIComponent(g.guest_id)}`, "DELETE");
          renderJamModal();
        });
        els.jamGuestsList.appendChild(row);
      });
    }

    els.jamQueueList.innerHTML = "";
    if ((jam.queue || []).length === 0) {
      els.jamQueueList.innerHTML = `<div class="subtext">Queue is empty.</div>`;
    } else {
      jam.queue.forEach((item, idx) => {
        const row = document.createElement("div");
        row.className = "jam-item";
        row.innerHTML = `<span><strong class="mono">#${idx + 1}</strong> ${item.title} (${item.requested_by || "Guest"})</span><button class="btn-glass-sm">✕</button>`;
        row.querySelector("button").addEventListener("click", async () => {
          state.jam = await api(`/api/jam/queue/${encodeURIComponent(item.id)}`, "DELETE");
          renderJamModal();
        });
        els.jamQueueList.appendChild(row);
      });
    }
  }

  // 2D Spatial Radar
  function roomToCanvas(pos, w, h) {
    const cx = w / 2, cy = h / 2, r = Math.min(w, h) * 0.38;
    return { px: cx + pos.x * r, py: cy - pos.y * r };
  }

  function canvasToRoom(px, py, w, h) {
    const cx = w / 2, cy = h / 2, r = Math.min(w, h) * 0.38;
    return { x: Number(Math.max(-1, Math.min(1, (px - cx) / r)).toFixed(2)), y: Number(Math.max(-1, Math.min(1, (cy - py) / r)).toFixed(2)) };
  }

  function drawRoomCanvas() {
    const c = els.roomCanvas;
    const ctx = c.getContext("2d");
    const w = c.width, h = c.height, cx = w / 2, cy = h / 2, r = Math.min(w, h) * 0.38;
    ctx.clearRect(0, 0, w, h);

    [0.35, 0.7, 1.0].forEach((s, idx) => {
      ctx.strokeStyle = idx === 2 ? "rgba(255,255,255,0.22)" : "rgba(255,255,255,0.08)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(cx, cy, r * s, 0, Math.PI * 2);
      ctx.stroke();
    });

    ctx.fillStyle = "#9AA0AE";
    ctx.font = "600 9.5px 'JetBrains Mono', monospace";
    ctx.textAlign = "center";
    ctx.fillText("FRONT", cx, cy - r - 8);
    ctx.fillText("REAR", cx, cy + r + 15);

    ctx.fillStyle = "rgba(24,27,34,0.9)";
    ctx.beginPath();
    ctx.arc(cx, cy, 16, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = "#FF5A1F";
    ctx.lineWidth = 1.6;
    ctx.stroke();
    ctx.fillStyle = "#F2F4F7";
    ctx.fillText("YOU", cx, cy + 3);

    state.devices.filter((d) => d.enabled).forEach((dev) => {
      const { px, py } = roomToCanvas(dev.position, w, h);
      ctx.strokeStyle = "rgba(255, 90, 31, 0.4)";
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(px, py);
      ctx.stroke();
      ctx.setLineDash([]);

      ctx.fillStyle = dev.connection_type === "bluetooth" ? "#FF5A1F" : "#C8CDD6";
      ctx.beginPath();
      ctx.arc(px, py, dev.id === state.selectedDeviceId ? 11 : 9, 0, Math.PI * 2);
      ctx.fill();

      const shortName = dev.name.length > 16 ? `${dev.name.slice(0, 14)}…` : dev.name;
      ctx.fillStyle = "#F2F4F7";
      ctx.font = "500 10px 'Inter', sans-serif";
      ctx.fillText(shortName, px, py + 22);
    });
  }

  function getCanvasCoords(ev) {
    const rect = els.roomCanvas.getBoundingClientRect();
    return { px: (ev.clientX - rect.left) * (els.roomCanvas.width / rect.width), py: (ev.clientY - rect.top) * (els.roomCanvas.height / rect.height) };
  }

  els.roomCanvas.addEventListener("pointerdown", (ev) => {
    const { px, py } = getCanvasCoords(ev);
    const hit = state.devices.find((dev) => {
      if (!dev.enabled) return false;
      const p = roomToCanvas(dev.position, els.roomCanvas.width, els.roomCanvas.height);
      return Math.hypot(px - p.px, py - p.py) <= 18;
    });
    if (hit) {
      state.draggingDeviceId = hit.id;
      state.selectedDeviceId = hit.id;
      els.roomCanvas.setPointerCapture(ev.pointerId);
      drawRoomCanvas();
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

  // Events
  els.tabViewPlayer.addEventListener("click", () => {
    els.tabViewPlayer.classList.add("active");
    els.tabViewRoom.classList.remove("active");
    els.viewPlayer.classList.remove("hidden");
    els.viewRoom.classList.add("hidden");
  });

  els.tabViewRoom.addEventListener("click", () => {
    els.tabViewRoom.classList.add("active");
    els.tabViewPlayer.classList.remove("active");
    els.viewRoom.classList.remove("hidden");
    els.viewPlayer.classList.add("hidden");
    drawRoomCanvas();
  });

  els.btnSourceDropdown.addEventListener("click", (e) => { e.stopPropagation(); els.sourcePopover.classList.toggle("hidden"); });

  document.querySelectorAll("[data-source-mode]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const mode = btn.dataset.sourceMode;
      const idx = els.loopbackSelect.value ? Number(els.loopbackSelect.value) : null;
      const payload = { source_mode: mode };
      if (mode === "loopback" && idx !== null) payload.loopback_device_index = idx;
      state.master = await api("/api/master", "PATCH", payload);
      els.sourcePopover.classList.add("hidden");
      renderHeaderAndModes();
    });
  });

  els.loopbackSelect.addEventListener("change", async (e) => {
    state.master = await api("/api/master", "PATCH", { source_mode: "loopback", loopback_device_index: Number(e.target.value) });
    renderHeaderAndModes();
  });

  document.querySelectorAll("[data-device-filter]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.master = await api("/api/master", "PATCH", { device_filter: btn.dataset.deviceFilter });
      await loadInitialState();
    });
  });

  document.querySelectorAll("[data-channel-mode]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.master = await api("/api/master", "PATCH", { channel_mode: btn.dataset.channelMode });
      renderHeaderAndModes();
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

  els.btnMusicSearch.addEventListener("click", () => {
    const q = els.musicSearchInput.value.trim();
    if (q) loadGenrePlaylist(q, true);
    else loadGenrePlaylist(state.activeGenre, false);
  });
  els.musicSearchInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      const q = els.musicSearchInput.value.trim();
      if (q) loadGenrePlaylist(q, true);
    }
  });

  els.btnInstantAuto.addEventListener("click", async () => {
    const q = els.musicSearchInput.value.trim();
    if (!q) return showToast("Type a song name to Auto-Play");
    showToast(`Finding & playing "${q}"...`);
    try {
      const res = await api("/api/subzero/auto-fetch", "POST", { query: q, play_now: true });
      state.player = res.player;
      state.dj = res.dj_state;
      renderPlayer();
      renderSubZeroAndQueue();
    } catch (err) {
      showToast(`Fetch failed: ${err.message}`);
    }
  });

  els.btnRefreshDevices.addEventListener("click", async () => {
    showToast("Scanning audio endpoints...");
    const res = await api("/api/devices/refresh", "POST");
    state.devices = res.devices;
    state.loopback_sources = res.loopback_sources;
    renderAll();
  });

  els.btnLikeTrack.addEventListener("click", async () => {
    const cur = state.player?.playlist.find((t) => t.id === state.player.current_track_id);
    if (!cur) return;
    cur.liked = true;
    els.btnLikeTrack.classList.add("liked");
    await api("/api/subzero/signal", "POST", {
      track_id: cur.id, title: cur.title, artist: cur.artist, genre: cur.genre || "electronic",
      bpm: cur.bpm || 120, energy: cur.energy || 0.7, listen_ratio: 1.0, listen_sec: 60, event: "like",
    });
    showToast(`Liked "${cur.title}" (+3 SubZero Taste)`);
  });

  els.btnPlayPause.addEventListener("click", async () => {
    state.player = await api("/api/player/control", "POST", { action: "toggle" });
    renderPlayer();
  });

  els.btnPrev.addEventListener("click", async () => {
    state.player = await api("/api/player/control", "POST", { action: "noop", seek_sec: 0 });
    updatePlayerTimeUI();
  });

  els.btnSkipNext.addEventListener("click", async () => {
    state.player = await api("/api/player/control", "POST", { action: "next" });
    renderPlayer();
    renderSubZeroAndQueue();
  });

  els.btnLoopToggle.addEventListener("click", async () => {
    const nextLoop = !(state.player?.loop ?? true);
    state.player = await api("/api/player/control", "POST", { action: "noop", loop: nextLoop });
    renderPlayer();
  });

  els.seekBar.addEventListener("pointerdown", () => { state.seeking = true; });
  els.seekBar.addEventListener("change", async (e) => {
    state.seeking = false;
    state.player = await api("/api/player/control", "POST", { action: "noop", seek_sec: Number(e.target.value) });
    updatePlayerTimeUI();
  });
  attachWheelControl(els.seekScrollZone, els.seekBar, 3, (sec) => {
    throttleSend("seek-wheel", async () => {
      state.player = await api("/api/player/control", "POST", { action: "noop", seek_sec: sec });
      updatePlayerTimeUI();
    }, 60);
  });

  els.fileUpload.addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    showToast(`Loading "${file.name}"...`);
    try {
      const res = await fetch(resolveUrl("/api/player/upload"), { method: "POST", body: form });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      state.player = data.player;
      renderAll();
    } catch (err) {
      showToast(`Upload failed: ${err.message}`);
    } finally {
      e.target.value = "";
    }
  });

  // Master Volume + Mouse Wheel Scroll
  const setMasterVolPct = (pct) => {
    els.masterVolumeVal.textContent = `${pct}%`;
    if (state.master) state.master.volume = pct / 100.0;
    throttleSend("master-vol", () => api("/api/master", "PATCH", { volume: pct / 100.0 }));
  };
  els.masterVolume.addEventListener("input", (e) => setMasterVolPct(Number(e.target.value)));
  els.masterVolume.addEventListener("dblclick", () => {
    els.masterVolume.value = "85";
    setMasterVolPct(85);
  });
  attachWheelControl(els.masterScrollZone, els.masterVolume, 3, setMasterVolPct);

  els.btnMasterMute.addEventListener("click", async () => {
    if (!state.master) return;
    state.master = await api("/api/master", "PATCH", { muted: !state.master.muted });
    renderBottomBar();
  });

  els.subzeroModeBtn.addEventListener("click", async () => {
    const nextAction = state.dj.subzero_mode === "drop" ? "idle" : "drop";
    state.dj = await api("/api/dj/control", "POST", { action: nextAction });
    renderSubZeroAndQueue();
    showToast(nextAction === "drop" ? "SubZero: Drop (Auto-Mix On)" : "SubZero: Idle (Manual)");
  });

  els.btnDjSettings.addEventListener("click", (e) => { e.stopPropagation(); els.djPopover.classList.toggle("hidden"); });
  els.btnEqDropdown.addEventListener("click", (e) => { e.stopPropagation(); els.eqPopover.classList.toggle("hidden"); });

  document.addEventListener("click", (e) => {
    if (!e.target.closest(".dropdown-anchor")) {
      els.sourcePopover.classList.add("hidden");
      els.djPopover.classList.add("hidden");
      els.eqPopover.classList.add("hidden");
      document.querySelectorAll(".dev-more-pop").forEach((p) => p.classList.add("hidden"));
    }
  });

  els.djTransitionMode.addEventListener("change", async (e) => {
    state.dj = await api("/api/dj/control", "POST", { action: "noop", transition_mode: e.target.value });
  });
  const setXfadeSec = (sec) => {
    els.djCrossfadeVal.textContent = `${sec}s`;
    throttleSend("dj-xfade", async () => {
      state.dj = await api("/api/dj/control", "POST", { action: "noop", crossfade_sec: sec });
    });
  };
  els.djCrossfadeSec.addEventListener("input", (e) => setXfadeSec(Number(e.target.value)));
  attachWheelControl(els.djCrossfadeSec, els.djCrossfadeSec, 1, setXfadeSec);

  els.btnDjTransitionNow.addEventListener("click", async () => {
    state.dj = await api("/api/dj/control", "POST", { action: "transition_now" });
    showToast("Mixing next cued track...");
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
    else if (state.master) state.master.eq_bands_db = [...preset];
    renderEqPopover();
    sendCurrentEq();
  });
  els.btnEqReset.addEventListener("click", () => {
    const flat = new Array(10).fill(0);
    const dev = getSelectedDevice();
    if (state.eqTarget === "device" && dev) dev.eq_bands_db = flat;
    else if (state.master) state.master.eq_bands_db = flat;
    renderEqPopover();
    sendCurrentEq();
  });

  els.btnJamModal.addEventListener("click", () => {
    els.jamModal.classList.remove("hidden");
    if (state.jam.active) refreshJamQR();
  });
  els.btnJamClose.addEventListener("click", () => els.jamModal.classList.add("hidden"));
  els.btnJamToggle.addEventListener("click", async () => {
    if (state.jam.active) state.jam = await api("/api/jam/stop", "POST");
    else { state.jam = await api("/api/jam/start", "POST"); await refreshJamQR(); }
    renderHeaderAndModes();
    renderJamModal();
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
      updateLiveSyncUI();
      if (msg.dj_state) { state.dj = msg.dj_state; renderSubZeroAndQueue(); }
      if (msg.jam_session) {
        const changed =
          (msg.jam_session.queue?.length || 0) !== (state.jam.queue?.length || 0) ||
          (msg.jam_session.guests?.length || 0) !== (state.jam.guests?.length || 0) ||
          msg.jam_session.active !== state.jam.active;
        state.jam = msg.jam_session;
        if (changed) { renderHeaderAndModes(); renderJamModal(); }
      }
      if (msg.player && state.player) {
        const trackChanged = msg.player.current_track_id !== state.player.current_track_id;
        const queueChanged = (msg.player.queue?.length || 0) !== (state.player.queue?.length || 0);
        state.player = msg.player;
        if (trackChanged || queueChanged) {
          renderPlayer();
          renderSubZeroAndQueue();
        } else {
          els.btnPlayPause.textContent = state.player.playing ? "❚❚" : "▶";
          els.playerDeckDisc.classList.toggle("spinning", Boolean(state.player.playing));
          updatePlayerTimeUI();
        }
      }
      drawRoomCanvas();
    };
    ws.onclose = () => setTimeout(connectTelemetry, 1500);
  }

  els.btnCapHostSave.addEventListener("click", () => {
    const val = (els.capHostInput.value || "").trim().replace(/\/+$/, "");
    if (!val.startsWith("http")) return showToast("Enter a valid http://host:8765 URL");
    localStorage.setItem("cue_server_origin", val);
    showToast(`Engine linked to ${val}`);
    loadInitialState().then(connectTelemetry);
  });

  initCapacitorAndLiveUpdate();
  runMinimumSplash(loadInitialState().then(connectTelemetry));
})();
