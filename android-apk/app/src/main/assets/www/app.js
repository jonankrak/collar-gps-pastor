(() => {
  "use strict";

  const TOPIC_PREFIX = "collar-gps-bizkaia";
  const DEFAULT_CHANNEL = "COLLAR-BIZKAIA-01";
  const DEFAULT_BROKER = "wss://broker.emqx.io:8084/mqtt";
  const STORAGE_ENCLOSURES_KEY = "pastor_saved_enclosures_v1";

  // Ejemplos iniciales en Monte Pagasarri (Bilbao) para probar traslado en 1 toque
  const PRESET_ENCLOSURES = [
    {
      id: "preset-oeste",
      name: "Prado Oeste (Pagasarri)",
      type: "polygon",
      center_lat: 43.2265,
      center_lon: -2.9428,
      radius_m: 50,
      vertices: [
        [43.22685, -2.94335],
        [43.22685, -2.94225],
        [43.22615, -2.94225],
        [43.22615, -2.94335],
      ],
    },
    {
      id: "preset-este",
      name: "Cortafuegos Este (Pagasarri)",
      type: "polygon",
      center_lat: 43.2271,
      center_lon: -2.9412,
      radius_m: 48,
      vertices: [
        [43.22745, -2.94175],
        [43.2275, -2.94065],
        [43.22675, -2.94065],
        [43.22675, -2.9417],
      ],
    },
  ];

  const params = new URLSearchParams(window.location.search);
  let channel = sanitizeChannel(params.get("channel") || localStorage.getItem("pastor_channel") || DEFAULT_CHANNEL);
  let brokerUrl = localStorage.getItem("pastor_broker") || DEFAULT_BROKER;
  let client = null;
  let connected = false;
  let lastState = null;
  let prevFenceState = null;
  let unreadSms = 0;
  let activeTab = "tab-map";

  const smsHistory = [];
  const logLines = [];
  const trailCoords = [];
  let savedEnclosures = loadSavedEnclosures();

  // Estado del editor / selector de coordenadas en el mapa
  let encFormType = "polygon"; // "polygon" | "circle"
  let pickMode = null; // null | "enclosure" | "transfer"
  let draftPoints = []; // [[lat, lon], ...]

  // Capas de Leaflet
  let map = null;
  let osmLayer = null;
  let satLayer = null;
  let isSat = true;
  let activeLayer = null;
  let warnCircle = null;
  let targetLayer = null;
  let corridorLine = null;
  let corridorBand = null;
  let p95Circle = null;
  let sheepMarker = null;
  let trailLine = null;
  let draftLayerGroup = null;
  let firstFixCentered = false;

  // ---------------- Utilidades ----------------
  function sanitizeChannel(raw) {
    const clean = (raw || "").trim().toUpperCase().replace(/[^A-Z0-9_-]/g, "");
    return clean || DEFAULT_CHANNEL;
  }

  function nowTimeStr() {
    return new Date().toTimeString().slice(0, 8);
  }

  function nowFullStr() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function percentileInc(values, pct) {
    if (!values.length) return 0;
    const sorted = [...values].sort((a, b) => a - b);
    if (sorted.length === 1) return sorted[0];
    const rank = (pct / 100) * (sorted.length - 1);
    const lo = Math.floor(rank);
    const hi = Math.ceil(rank);
    if (lo === hi) return sorted[lo];
    return sorted[lo] + (rank - lo) * (sorted[hi] - sorted[lo]);
  }

  function haversineM(lat1, lon1, lat2, lon2) {
    const R = 6371000;
    const dLat = ((lat2 - lat1) * Math.PI) / 180;
    const dLon = ((lon2 - lon1) * Math.PI) / 180;
    const a =
      Math.sin(dLat / 2) ** 2 +
      Math.cos((lat1 * Math.PI) / 180) * Math.cos((lat2 * Math.PI) / 180) * Math.sin(dLon / 2) ** 2;
    return R * 2 * Math.asin(Math.min(1, Math.sqrt(a)));
  }

  function loadSavedEnclosures() {
    try {
      const raw = localStorage.getItem(STORAGE_ENCLOSURES_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed) && parsed.length) return parsed;
      }
    } catch (_) {}
    return JSON.parse(JSON.stringify(PRESET_ENCLOSURES));
  }

  function persistSavedEnclosures() {
    try {
      localStorage.setItem(STORAGE_ENCLOSURES_KEY, JSON.stringify(savedEnclosures));
    } catch (_) {}
  }

  function addLog(tag, msg) {
    const line = `[${nowFullStr()}] [${tag.padEnd(8, " ")}] ${msg}`;
    logLines.push(line);
    if (logLines.length > 600) logLines.shift();
    const box = document.getElementById("log-console");
    if (box) {
      box.textContent = logLines.join("\n");
      box.scrollTop = box.scrollHeight;
    }
  }

  function playAlertSound(kind) {
    const enabled = document.getElementById("chk-sound")?.checked;
    if (!enabled) return;
    if (navigator.vibrate) {
      if (kind === "danger") navigator.vibrate([350, 120, 350, 120, 450]);
      else if (kind === "success") navigator.vibrate([120, 80, 220]);
      else navigator.vibrate([160, 80, 160]);
    }
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      const ctx = new AudioCtx();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = kind === "danger" ? "sawtooth" : "sine";
      osc.frequency.value = kind === "danger" ? 920 : kind === "success" ? 1100 : 660;
      gain.gain.value = 0.13;
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + (kind === "danger" ? 0.35 : 0.18));
    } catch (_) {}
  }

  function switchTab(tabId) {
    activeTab = tabId;
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === tabId));
    if (tabId === "tab-map" && map) {
      setTimeout(() => map.invalidateSize(), 120);
    }
    if (tabId === "tab-sms") {
      unreadSms = 0;
      document.getElementById("sms-badge").classList.remove("show");
    }
  }

  // ---------------- Construcción y parsing de recintos ----------------
  function parsePolygonTextarea() {
    const raw = document.getElementById("poly-coords").value || "";
    const pts = [];
    raw.split(/\r?\n/).forEach((line) => {
      const clean = line.trim();
      if (!clean) return;
      const parts = clean.split(/[,\s;]+/).map(Number).filter((n) => !Number.isNaN(n));
      if (parts.length >= 2 && Math.abs(parts[0]) <= 90 && Math.abs(parts[1]) <= 180) {
        pts.push([Number(parts[0].toFixed(6)), Number(parts[1].toFixed(6))]);
      }
    });
    return pts;
  }

  function syncDraftToTextarea() {
    document.getElementById("poly-coords").value = draftPoints.map((p) => `${p[0].toFixed(6)}, ${p[1].toFixed(6)}`).join("\n");
    if (draftPoints.length > 0 && encFormType === "circle") {
      const last = draftPoints[draftPoints.length - 1];
      document.getElementById("circ-lat").value = last[0].toFixed(6);
      document.getElementById("circ-lon").value = last[1].toFixed(6);
    }
  }

  function buildEnclosureFromForm(fallbackName = "Recinto Personalizado") {
    const name = (document.getElementById("enc-name").value || fallbackName).trim();
    if (encFormType === "polygon") {
      const verts = parsePolygonTextarea();
      if (verts.length < 3) {
        alert("Un recinto poligonal necesita al menos 3 coordenadas (vértices). Toca el mapa o escríbelas en el cuadro.");
        return null;
      }
      const cLat = verts.reduce((s, v) => s + v[0], 0) / verts.length;
      const cLon = verts.reduce((s, v) => s + v[1], 0) / verts.length;
      const maxR = Math.max(...verts.map((v) => haversineM(cLat, cLon, v[0], v[1])));
      return {
        id: `enc-${Date.now()}`,
        name,
        type: "polygon",
        center_lat: Number(cLat.toFixed(6)),
        center_lon: Number(cLon.toFixed(6)),
        radius_m: Number(Math.max(10, maxR).toFixed(1)),
        vertices: verts,
      };
    } else {
      const lat = Number(document.getElementById("circ-lat").value);
      const lon = Number(document.getElementById("circ-lon").value);
      const rad = Number(document.getElementById("circ-rad").value || 50);
      if (Number.isNaN(lat) || Number.isNaN(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) {
        alert("Introduce una latitud y longitud válidas para el centro del recinto.");
        return null;
      }
      return {
        id: `enc-${Date.now()}`,
        name,
        type: "circle",
        center_lat: Number(lat.toFixed(6)),
        center_lon: Number(lon.toFixed(6)),
        radius_m: rad,
        vertices: [],
      };
    }
  }

  function buildEnclosureFromDraft(defaultName) {
    const typedName = (document.getElementById("enc-name").value || "").trim();
    const name = typedName && typedName !== "Recinto Nuevo" ? typedName : defaultName;
    if (encFormType === "circle") {
      if (!draftPoints.length) {
        alert("Toca el mapa para elegir el centro del recinto circular.");
        return null;
      }
      const c = draftPoints[draftPoints.length - 1];
      const rad = Number(document.getElementById("circ-rad").value || 50);
      return {
        id: `enc-${Date.now()}`,
        name,
        type: "circle",
        center_lat: c[0],
        center_lon: c[1],
        radius_m: rad,
        vertices: [],
      };
    } else {
      if (draftPoints.length < 3) {
        alert(`Has marcado ${draftPoints.length} punto(s). Toca al menos 3 puntos en el mapa para cerrar el recinto.`);
        return null;
      }
      const cLat = draftPoints.reduce((s, v) => s + v[0], 0) / draftPoints.length;
      const cLon = draftPoints.reduce((s, v) => s + v[1], 0) / draftPoints.length;
      const maxR = Math.max(...draftPoints.map((v) => haversineM(cLat, cLon, v[0], v[1])));
      return {
        id: `enc-${Date.now()}`,
        name,
        type: "polygon",
        center_lat: Number(cLat.toFixed(6)),
        center_lon: Number(cLon.toFixed(6)),
        radius_m: Number(Math.max(10, maxR).toFixed(1)),
        vertices: draftPoints.map((p) => [p[0], p[1]]),
      };
    }
  }

  // ---------------- Mapa Leaflet y Dibujo de Recintos ----------------
  function initMap() {
    const initialLat = 43.2265;
    const initialLon = -2.9428;
    map = L.map("map", { zoomControl: false, attributionControl: true }).setView([initialLat, initialLon], 17);

    satLayer = L.tileLayer(
      "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
      { maxZoom: 19, attribution: "Ortofoto Esri" }
    );
    osmLayer = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: "© OpenStreetMap",
    });
    satLayer.addTo(map);

    warnCircle = L.circle([initialLat, initialLon], {
      radius: 42,
      color: "#f59e0b",
      fill: false,
      weight: 1.5,
      dashArray: "6 5",
    }).addTo(map);

    p95Circle = L.circle([initialLat, initialLon], {
      radius: 5,
      color: "#38bdf8",
      fill: false,
      weight: 1.5,
      dashArray: "3 4",
    }).addTo(map);

    trailLine = L.polyline([], { color: "#38bdf8", weight: 2.5, opacity: 0.7 }).addTo(map);
    draftLayerGroup = L.layerGroup().addTo(map);

    const sheepIcon = L.divIcon({
      className: "sheep-pin",
      html: `<div style="width:32px;height:32px;border-radius:50%;background:#0f172a;border:3px solid #22c55e;display:flex;align-items:center;justify-content:center;font-size:16px;box-shadow:0 2px 10px rgba(0,0,0,0.6);">🐑</div>`,
      iconSize: [32, 32],
      iconAnchor: [16, 16],
    });
    sheepMarker = L.marker([initialLat, initialLon], { icon: sheepIcon }).addTo(map);
    sheepMarker.bindPopup("Collar C1 · Esperando GPS");

    // Clic en el mapa durante modo selección de coordenadas
    map.on("click", (e) => {
      if (!pickMode) return;
      const lat = Number(e.latlng.lat.toFixed(6));
      const lon = Number(e.latlng.lng.toFixed(6));
      if (encFormType === "circle") {
        draftPoints = [[lat, lon]];
      } else {
        draftPoints.push([lat, lon]);
      }
      syncDraftToTextarea();
      renderDraftOnMap();
      updatePickBarSubtitle();
    });
  }

  function renderDraftOnMap() {
    if (!draftLayerGroup) return;
    draftLayerGroup.clearLayers();
    if (!draftPoints.length) return;

    draftPoints.forEach((pt, idx) => {
      const markerIcon = L.divIcon({
        className: "vtx-pin",
        html: `<div style="width:22px;height:22px;border-radius:50%;background:#0284c7;border:2px solid #fff;color:#fff;font-size:11px;font-weight:700;display:flex;align-items:center;justify-content:center;box-shadow:0 2px 6px rgba(0,0,0,0.6);">${idx + 1}</div>`,
        iconSize: [22, 22],
        iconAnchor: [11, 11],
      });
      L.marker(pt, { icon: markerIcon }).addTo(draftLayerGroup);
    });

    if (encFormType === "circle") {
      const c = draftPoints[draftPoints.length - 1];
      const rad = Number(document.getElementById("circ-rad").value || 50);
      L.circle(c, {
        radius: rad,
        color: "#22d3ee",
        fillColor: "#22d3ee",
        fillOpacity: 0.18,
        weight: 2.5,
        dashArray: "6 4",
      }).addTo(draftLayerGroup);
    } else if (draftPoints.length >= 3) {
      L.polygon(draftPoints, {
        color: "#22d3ee",
        fillColor: "#22d3ee",
        fillOpacity: 0.18,
        weight: 2.5,
        dashArray: "6 4",
      }).addTo(draftLayerGroup);
    } else if (draftPoints.length === 2) {
      L.polyline(draftPoints, { color: "#22d3ee", weight: 2.5, dashArray: "6 4" }).addTo(draftLayerGroup);
    }
  }

  function enterPickMode(mode) {
    pickMode = mode; // "enclosure" | "transfer"
    draftPoints = [];
    renderDraftOnMap();
    switchTab("tab-map");
    const bar = document.getElementById("pick-bar");
    bar.classList.add("open");
    document.getElementById("pick-title").textContent =
      mode === "transfer"
        ? "🧭 Marca el NUEVO RECINTO destino en el mapa"
        : "📐 Marca las coordenadas del RECINTO en el mapa";
    updatePickBarSubtitle();
  }

  function exitPickMode() {
    pickMode = null;
    draftPoints = [];
    renderDraftOnMap();
    document.getElementById("pick-bar").classList.remove("open");
  }

  function updatePickBarSubtitle() {
    const sub = document.getElementById("pick-sub");
    if (encFormType === "circle") {
      sub.textContent = draftPoints.length
        ? `Centro elegido: ${draftPoints[0][0].toFixed(5)}, ${draftPoints[0][1].toFixed(5)} (R=${document.getElementById("circ-rad").value}m)`
        : "Toca 1 punto en el mapa para situar el centro del recinto circular.";
    } else {
      sub.textContent =
        draftPoints.length === 0
          ? "Toca en el mapa los vértices del recinto (mínimo 3 puntos)."
          : `${draftPoints.length} vértice(s) marcados${draftPoints.length < 3 ? " · faltan " + (3 - draftPoints.length) : " · ¡listo para aplicar o trasladar!"}`;
    }
  }

  function drawEnclosureLayer(enc, styleOpts) {
    if (!enc) return null;
    if (enc.type === "polygon" && Array.isArray(enc.vertices) && enc.vertices.length >= 3) {
      return L.polygon(enc.vertices, styleOpts);
    }
    return L.circle([enc.center_lat, enc.center_lon], { radius: enc.radius_m || 50, ...styleOpts });
  }

  // ---------------- Conexión MQTT por Internet ----------------
  function setConnUI(state, label) {
    const badge = document.getElementById("conn-badge");
    const txt = document.getElementById("conn-text");
    badge.classList.remove("online", "offline");
    if (state === "online") badge.classList.add("online");
    if (state === "offline") badge.classList.add("offline");
    txt.textContent = label;
  }

  function connectMqtt() {
    if (client) {
      try {
        client.end(true);
      } catch (_) {}
      client = null;
    }

    channel = sanitizeChannel(document.getElementById("inp-channel").value || channel);
    brokerUrl = document.getElementById("sel-broker").value || brokerUrl;
    localStorage.setItem("pastor_channel", channel);
    localStorage.setItem("pastor_broker", brokerUrl);
    document.getElementById("inp-channel").value = channel;
    document.getElementById("hdr-channel").textContent = `Canal: ${channel}`;

    setConnUI("connecting", "Conectando...");
    addLog("NET", `Conectando a ${brokerUrl} | Canal: ${channel}`);

    const clientId = `app-pastor-${channel}-${Math.floor(Math.random() * 9000 + 1000)}`;
    client = mqtt.connect(brokerUrl, {
      clientId,
      clean: true,
      connectTimeout: 10000,
      reconnectPeriod: 3000,
    });

    client.on("connect", () => {
      connected = true;
      setConnUI("online", "Internet OK");
      const telTopic = `${TOPIC_PREFIX}/${channel}/telemetry`;
      const smsTopic = `${TOPIC_PREFIX}/${channel}/sms`;
      client.subscribe([telTopic, smsTopic], { qos: 1 }, (err) => {
        if (err) addLog("ERROR", `Error suscribiendo: ${err.message}`);
        else addLog("NET", `Conectado por Internet al canal ${channel}`);
      });
    });

    client.on("reconnect", () => {
      connected = false;
      setConnUI("connecting", "Reconectando...");
    });

    client.on("close", () => {
      connected = false;
      setConnUI("offline", "Desconectado");
    });

    client.on("error", (err) => {
      addLog("ERROR", `Error MQTT: ${err?.message || err}`);
    });

    client.on("message", (topic, payloadBuf) => {
      let data;
      try {
        data = JSON.parse(payloadBuf.toString("utf-8"));
      } catch (_) {
        return;
      }
      if (topic.endsWith("/telemetry")) handleTelemetry(data);
      else if (topic.endsWith("/sms")) handleSms(data);
    });
  }

  function sendCommand(payload) {
    if (!client || !connected) {
      addLog("ERROR", "No conectado a Internet. Revisa la pestaña Red.");
      alert("Aún no estás conectado al servidor MQTT. Revisa la pestaña Red.");
      return false;
    }
    const topic = `${TOPIC_PREFIX}/${channel}/cmd`;
    client.publish(topic, JSON.stringify(payload), { qos: 1 });
    addLog("CMD_TX", `Enviado al collar: ${JSON.stringify(payload)}`);
    return true;
  }

  function applyEnclosureToCollar(enc, moveSheep = true) {
    if (!enc) return;
    if (sendCommand({ cmd: "set_enclosure", enclosure: enc, move_sheep: moveSheep })) {
      addLog("RECINTO", `Recinto '${enc.name}' enviado al collar (${enc.type})`);
      saveOrUpdateEnclosure(enc);
      switchTab("tab-map");
      if (map) map.setView([enc.center_lat, enc.center_lon], 17);
    }
  }

  function startGuidedTransfer(targetEnc) {
    if (!targetEnc) return;
    const speed = Number(document.getElementById("transfer-speed").value || 4.5);
    if (
      sendCommand({
        cmd: "start_transfer",
        target_enclosure: targetEnc,
        speed_mps: speed,
        corridor_width_m: 14,
      })
    ) {
      addLog("TRASLADO", `Orden de traslado guiado hacia '${targetEnc.name}' (${speed} m/s)`);
      saveOrUpdateEnclosure(targetEnc);
      switchTab("tab-map");
      if (map && lastState) {
        const bounds = L.latLngBounds([
          [lastState.meas_lat, lastState.meas_lon],
          [targetEnc.center_lat, targetEnc.center_lon],
        ]);
        map.fitBounds(bounds.pad(0.4));
      }
    }
  }

  function saveOrUpdateEnclosure(enc) {
    const existsIdx = savedEnclosures.findIndex((e) => e.name.toLowerCase() === enc.name.toLowerCase());
    if (existsIdx >= 0) savedEnclosures[existsIdx] = { ...enc, id: savedEnclosures[existsIdx].id };
    else savedEnclosures.unshift(enc);
    persistSavedEnclosures();
    renderSavedEnclosures();
  }

  // ---------------- Procesamiento de Telemetría ----------------
  function handleTelemetry(d) {
    lastState = d;
    const enc = d.enclosure || {
      name: "Recinto Virtual",
      type: "circle",
      center_lat: d.fence_lat,
      center_lon: d.fence_lon,
      radius_m: d.fence_radius_m,
      vertices: [],
    };
    const tr = d.transfer || { active: false };

    // Banner superior
    const banner = document.getElementById("alert-banner");
    const alertText = document.getElementById("alert-text");
    const alertTime = document.getElementById("alert-time");
    alertTime.textContent = d.ts || nowTimeStr();

    banner.classList.remove("ok", "warn", "danger", "transfer");
    if (d.fence_state === "TRASLADO_GUIADO" && tr.target_enclosure) {
      banner.classList.add("transfer");
      alertText.textContent = `🧭 Guiando hacia '${tr.target_enclosure.name}' · ${Math.round(tr.progress_pct || 0)}% (${tr.dist_rem_m || 0} m)`;
    } else if (d.fence_state === "FUERA_VALLA") {
      banner.classList.add("danger");
      alertText.textContent = `🚨 ¡FUERA DE '${enc.name}'! (+${Math.abs(d.dist_border_m).toFixed(1)} m)`;
      if (prevFenceState !== "FUERA_VALLA") {
        addLog("ALARMA", `¡FUGA DETECTADA! Lat=${d.meas_lat}, Lon=${d.meas_lon}`);
        playAlertSound("danger");
      }
    } else if (d.fence_state === "AVISO_BORDE") {
      banner.classList.add("warn");
      alertText.textContent = `⚠ Zumbador activo: a ${d.dist_border_m.toFixed(1)} m del borde`;
      if (prevFenceState !== "AVISO_BORDE") {
        addLog("VALLA", `Aviso acústico en el borde de '${enc.name}'`);
        playAlertSound("warn");
      }
    } else {
      banner.classList.add("ok");
      alertText.textContent = `✔ Dentro de '${enc.name}' (${d.dist_border_m.toFixed(1)} m al borde)`;
      if (prevFenceState === "TRASLADO_GUIADO") {
        addLog("TRASLADO", `¡Traslado completado! El rebaño ya pasta dentro de '${enc.name}'`);
        playAlertSound("success");
      }
    }
    prevFenceState = d.fence_state;

    // Caja de progreso de traslado guiado en el mapa
    const tBox = document.getElementById("transfer-box");
    if (tr.active && tr.target_enclosure) {
      tBox.classList.add("active");
      document.getElementById("transfer-title").textContent = `🧭 Hacia '${tr.target_enclosure.name}' (${Math.round(tr.progress_pct)}%)`;
      document.getElementById("transfer-msg").textContent = tr.guidance_msg || `Faltan ${tr.dist_rem_m} m`;
      document.getElementById("transfer-fill").style.width = `${Math.min(100, Math.max(0, tr.progress_pct || 0))}%`;
    } else {
      tBox.classList.remove("active");
    }

    // HUD del mapa
    document.getElementById("hud-border").textContent = tr.active
      ? `${tr.dist_rem_m} m`
      : `${d.dist_border_m >= 0 ? "+" : ""}${d.dist_border_m.toFixed(1)} m`;
    document.getElementById("hud-csq").textContent = d.csq === 99 ? "Sin red" : `${d.csq}/31`;
    document.getElementById("hud-sats").textContent = `${d.sats} sat`;
    document.getElementById("hud-bat").textContent = `${Math.round(d.battery_pct)}%`;

    // Actualizar capas del mapa
    if (map && typeof d.meas_lat === "number" && typeof d.meas_lon === "number") {
      const fColor = tr.active
        ? "#64748b"
        : d.fence_state === "DENTRO"
        ? "#22c55e"
        : d.fence_state === "AVISO_BORDE"
        ? "#f59e0b"
        : "#ef4444";

      if (activeLayer) map.removeLayer(activeLayer);
      activeLayer = drawEnclosureLayer(enc, {
        color: fColor,
        fillColor: fColor,
        fillOpacity: tr.active ? 0.08 : 0.14,
        weight: tr.active ? 2 : 3,
        dashArray: tr.active ? "6 5" : null,
      }).addTo(map);

      if (!tr.active && enc.type === "circle") {
        warnCircle.setLatLng([enc.center_lat, enc.center_lon]);
        warnCircle.setRadius(Math.max(1, enc.radius_m - (d.warning_margin_m || 8)));
        warnCircle.setStyle({ opacity: 0.9 });
      } else {
        warnCircle.setStyle({ opacity: 0 });
      }

      // Capas de destino y corredor virtual durante traslado guiado
      if (targetLayer) {
        map.removeLayer(targetLayer);
        targetLayer = null;
      }
      if (corridorLine) {
        map.removeLayer(corridorLine);
        corridorLine = null;
      }
      if (corridorBand) {
        map.removeLayer(corridorBand);
        corridorBand = null;
      }

      if (tr.active && tr.target_enclosure) {
        targetLayer = drawEnclosureLayer(tr.target_enclosure, {
          color: "#22d3ee",
          fillColor: "#22d3ee",
          fillOpacity: 0.2,
          weight: 3,
        }).addTo(map);

        const routePts = [
          [tr.start_lat, tr.start_lon],
          [tr.target_enclosure.center_lat, tr.target_enclosure.center_lon],
        ];
        corridorBand = L.polyline(routePts, {
          color: "#38bdf8",
          weight: 22,
          opacity: 0.18,
          lineCap: "round",
        }).addTo(map);
        corridorLine = L.polyline(routePts, {
          color: "#38bdf8",
          weight: 3,
          dashArray: "8 6",
        }).addTo(map);
      }

      p95Circle.setLatLng([d.meas_lat, d.meas_lon]);
      p95Circle.setRadius(Math.max(1, d.exp1?.p95 || 3));

      const pinCol = tr.active ? "#22d3ee" : fColor;
      sheepMarker.setLatLng([d.meas_lat, d.meas_lon]);
      sheepMarker.setIcon(
        L.divIcon({
          className: "sheep-pin",
          html: `<div style="width:32px;height:32px;border-radius:50%;background:#0f172a;border:3px solid ${pinCol};display:flex;align-items:center;justify-content:center;font-size:16px;box-shadow:0 2px 10px rgba(0,0,0,0.65);">🐑</div>`,
          iconSize: [32, 32],
          iconAnchor: [16, 16],
        })
      );
      sheepMarker.setPopupContent(
        `<strong>Collar ${d.collar_id} · ${enc.name}</strong><br/>${d.meas_lat.toFixed(6)}, ${d.meas_lon.toFixed(6)}<br/>Estado: ${d.fence_state}<br/>Zumbador: ${d.buzzer_state}`
      );

      trailCoords.push([d.meas_lat, d.meas_lon]);
      if (trailCoords.length > 90) trailCoords.shift();
      trailLine.setLatLngs(trailCoords);

      if (!firstFixCentered) {
        map.setView([enc.center_lat, enc.center_lon], 17);
        firstFixCentered = true;
      }
    }

    // Pestaña Datos (Experimentos 1, 2 y 3)
    document.getElementById("t-coords").textContent = `${d.meas_lat.toFixed(6)}, ${d.meas_lon.toFixed(6)}`;
    document.getElementById("t-sats-hdop").textContent = `${d.sats} sat · HDOP ${d.hdop}`;
    document.getElementById("t-p50").textContent = `${(d.exp1?.p50 ?? 0).toFixed(2)} m`;
    document.getElementById("t-p95").textContent = `${(d.exp1?.p95 ?? 0).toFixed(2)} m`;

    document.getElementById("t-csq").textContent = d.csq === 99 ? "99 (Sin red)" : `${d.csq} / 31`;
    document.getElementById("t-net").textContent = `${d.network_type} (${d.net_place})`;
    const csqPct = d.csq === 99 ? 0 : Math.min(100, Math.round((d.csq / 31) * 100));
    const fill = document.getElementById("csq-fill");
    fill.style.width = `${csqPct}%`;
    fill.style.background = csqPct >= 60 ? "#22c55e" : csqPct >= 30 ? "#f59e0b" : "#ef4444";
    document.getElementById("t-csq-note").textContent =
      d.csq === 99
        ? "Sin cobertura móvil en este instante (CSQ=99)."
        : `Calidad estimada: ${csqPct}% · Recibidos en sesión: ${d.exp2_ok}/${d.exp2_sent} (${d.exp2_pct}%)`;

    const pm = d.power || {};
    document.getElementById("t-bat").textContent = `${d.battery_pct.toFixed(1)}% (${pm.voltage_v || "--"} V)`;
    document.getElementById("t-power").textContent = `${pm.p_media_w || "--"} W`;
    document.getElementById("t-auton").textContent = `${pm.autonomy_h || "--"} h`;
    document.getElementById("t-mwh").textContent = `${pm.energy_mwh_usb || 0} mWh`;

    syncPills("#gps-env-pills .pill-btn", "env", d.gps_env);
    syncPills("#net-place-pills .pill-btn", "place", d.net_place);
    syncPills("#interval-pills .pill-btn", "iv", String(d.interval_s));
  }

  function syncPills(selector, attr, activeVal) {
    document.querySelectorAll(selector).forEach((btn) => {
      btn.classList.toggle("active", btn.dataset[attr] === activeVal);
    });
  }

  // ---------------- Lista de Recintos Guardados ----------------
  function renderSavedEnclosures() {
    const box = document.getElementById("saved-enclosures-list");
    if (!box) return;
    if (!savedEnclosures.length) {
      box.innerHTML = `<div class="empty-state">No hay recintos guardados. Crea uno arriba tocando el mapa o escribiendo coordenadas.</div>`;
      return;
    }
    const activeName = lastState?.enclosure?.name || "";
    box.innerHTML = savedEnclosures
      .map((enc) => {
        const isCurrent = activeName && activeName.toLowerCase() === enc.name.toLowerCase();
        const kindTxt =
          enc.type === "polygon"
            ? `Polígono (${enc.vertices.length} vértices)`
            : `Círculo (R=${enc.radius_m} m)`;
        return `
          <div class="enc-item ${isCurrent ? "active-enc" : ""}">
            <div class="enc-head">
              <span class="enc-name">${enc.name} ${isCurrent ? "✔" : ""}</span>
              <span class="sms-tag">${kindTxt}</span>
            </div>
            <div class="enc-meta">Centro: ${Number(enc.center_lat).toFixed(6)}, ${Number(enc.center_lon).toFixed(6)}</div>
            <div class="enc-btns">
              <button class="btn btn-sm btn-cyan" data-act="transfer" data-id="${enc.id}" type="button">🧭 Trasladar ovejas aquí</button>
              <button class="btn btn-sm btn-green" data-act="activate" data-id="${enc.id}" type="button">✔ Fijar</button>
              <button class="btn btn-sm btn-secondary" data-act="edit" data-id="${enc.id}" type="button">✏ Cargar</button>
              <button class="btn btn-sm btn-danger" data-act="delete" data-id="${enc.id}" type="button">🗑</button>
            </div>
          </div>
        `;
      })
      .join("");

    box.querySelectorAll("button[data-act]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const enc = savedEnclosures.find((e) => e.id === btn.dataset.id);
        if (!enc) return;
        const act = btn.dataset.act;
        if (act === "transfer") {
          startGuidedTransfer(enc);
        } else if (act === "activate") {
          const mv = document.getElementById("chk-move-sheep")?.checked ?? true;
          applyEnclosureToCollar(enc, mv);
        } else if (act === "edit") {
          loadEnclosureIntoForm(enc);
        } else if (act === "delete") {
          savedEnclosures = savedEnclosures.filter((e) => e.id !== enc.id);
          persistSavedEnclosures();
          renderSavedEnclosures();
        }
      });
    });
  }

  function loadEnclosureIntoForm(enc) {
    document.getElementById("enc-name").value = enc.name;
    setEnclosureFormType(enc.type);
    if (enc.type === "polygon") {
      draftPoints = enc.vertices.map((v) => [Number(v[0]), Number(v[1])]);
      syncDraftToTextarea();
    } else {
      document.getElementById("circ-lat").value = enc.center_lat;
      document.getElementById("circ-lon").value = enc.center_lon;
      document.getElementById("circ-rad").value = enc.radius_m;
      document.getElementById("circ-rad-lbl").textContent = `${enc.radius_m} m`;
      draftPoints = [[enc.center_lat, enc.center_lon]];
    }
    renderDraftOnMap();
  }

  function setEnclosureFormType(type) {
    encFormType = type;
    syncPills("#enc-type-pills .pill-btn", "type", type);
    document.getElementById("form-polygon").style.display = type === "polygon" ? "block" : "none";
    document.getElementById("form-circle").style.display = type === "circle" ? "block" : "none";
  }

  // ---------------- Procesamiento de SMS ----------------
  function handleSms(pkt) {
    const arrivalTime = nowTimeStr();
    const realDelayS = pkt.sent_epoch_ms ? Math.max(0.1, (Date.now() - pkt.sent_epoch_ms) / 1000) : pkt.simulated_delay_s || 1.0;
    const shownDelay = pkt.simulated_delay_s ?? Number(realDelayS.toFixed(1));

    const item = { ...pkt, arrival_time: arrivalTime, delay_s: Number(shownDelay.toFixed(1)) };
    smsHistory.unshift(item);
    if (smsHistory.length > 200) smsHistory.pop();

    addLog("SMS_RX", `${item.sms_text} | Llegada=${arrivalTime} | Retraso=${item.delay_s}s | ${item.reason}`);

    if (item.reason === "ALARMA_VALLA") playAlertSound("danger");
    else if (item.reason === "TRASLADO_COMPLETADO") playAlertSound("success");

    if (activeTab !== "tab-sms") {
      unreadSms++;
      const badge = document.getElementById("sms-badge");
      badge.textContent = unreadSms > 99 ? "99+" : String(unreadSms);
      badge.classList.add("show");
    }
    renderSmsList();
  }

  function renderSmsList() {
    const delays = smsHistory.map((s) => s.delay_s);
    document.getElementById("e2-count").textContent = String(smsHistory.length);
    document.getElementById("e2-p50").textContent = delays.length ? `${percentileInc(delays, 50).toFixed(1)} s` : "-- s";
    document.getElementById("e2-p95").textContent = delays.length ? `${percentileInc(delays, 95).toFixed(1)} s` : "-- s";
    if (smsHistory.length) {
      const latest = smsHistory[0];
      document.getElementById("e2-net").textContent = `${latest.network_type} · CSQ ${latest.csq}`;
    }

    const container = document.getElementById("sms-list");
    if (!smsHistory.length) return;
    container.innerHTML = smsHistory
      .map((s) => {
        const isAlarm = s.reason === "ALARMA_VALLA" || s.fence_state === "FUERA_VALLA";
        return `
          <article class="sms-item ${isAlarm ? "alarm" : ""}">
            <div class="sms-head">
              <strong>SMS #${s.seq} · Lugar ${s.place} (${s.network_type})</strong>
              <span class="sms-tag">${s.reason}</span>
            </div>
            <div class="sms-raw">${s.sms_text}</div>
            <div class="sms-meta">
              <span>Envío: <strong>${s.sent_time}</strong> → Llegada: <strong>${s.arrival_time}</strong> (${s.delay_s} s)</span>
              <a class="maps-link" href="${s.maps_url}" target="_blank" rel="noopener">🗺 Ver mapa</a>
            </div>
          </article>
        `;
      })
      .join("");
  }

  // ---------------- Descarga de archivos ----------------
  function downloadTextFile(filename, content, mime = "text/plain;charset=utf-8") {
    if (window.AndroidBridge && typeof window.AndroidBridge.saveTextFile === "function") {
      window.AndroidBridge.saveTextFile(filename, content);
      addLog("FILE", `Guardado en Descargas: ${filename}`);
      return;
    }
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    addLog("FILE", `Descargado: ${filename}`);
  }

  // ---------------- Eventos UI ----------------
  function bindUI() {
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    document.getElementById("conn-badge").addEventListener("click", () => switchTab("tab-logs"));

    // Mapa controles
    document.getElementById("btn-layer").addEventListener("click", () => {
      if (!map) return;
      if (isSat) {
        map.removeLayer(satLayer);
        osmLayer.addTo(map);
        document.getElementById("btn-layer").textContent = "🗺 Callejero";
      } else {
        map.removeLayer(osmLayer);
        satLayer.addTo(map);
        document.getElementById("btn-layer").textContent = "🛰 Satélite";
      }
      isSat = !isSat;
    });

    document.getElementById("btn-center-map").addEventListener("click", () => {
      if (map && lastState) map.setView([lastState.meas_lat, lastState.meas_lon], 17);
    });

    document.getElementById("btn-ping").addEventListener("click", () => sendCommand({ cmd: "ping" }));
    document.getElementById("btn-buzzer").addEventListener("click", () => sendCommand({ cmd: "buzzer" }));
    document.getElementById("btn-test-escape").addEventListener("click", () => sendCommand({ cmd: "force_escape" }));
    document.getElementById("btn-center-sheep").addEventListener("click", () => sendCommand({ cmd: "center_sheep" }));
    document.getElementById("btn-cancel-transfer").addEventListener("click", () => sendCommand({ cmd: "cancel_transfer" }));

    // Botones del mapa para marcar recinto o iniciar traslado
    document.getElementById("btn-map-draw-recinto").addEventListener("click", () => enterPickMode("enclosure"));
    document.getElementById("btn-map-transfer").addEventListener("click", () => enterPickMode("transfer"));
    document.getElementById("btn-open-map-picker").addEventListener("click", () => enterPickMode("enclosure"));

    // Barra flotante de selección en mapa
    document.getElementById("btn-pick-undo").addEventListener("click", () => {
      draftPoints.pop();
      syncDraftToTextarea();
      renderDraftOnMap();
      updatePickBarSubtitle();
    });
    document.getElementById("btn-pick-clear").addEventListener("click", () => {
      draftPoints = [];
      syncDraftToTextarea();
      renderDraftOnMap();
      updatePickBarSubtitle();
    });
    document.getElementById("btn-pick-cancel").addEventListener("click", exitPickMode);

    document.getElementById("btn-pick-apply-active").addEventListener("click", () => {
      const enc = buildEnclosureFromDraft(`Recinto ${savedEnclosures.length + 1}`);
      if (!enc) return;
      const mv = document.getElementById("chk-move-sheep")?.checked ?? true;
      exitPickMode();
      applyEnclosureToCollar(enc, mv);
    });

    document.getElementById("btn-pick-apply-transfer").addEventListener("click", () => {
      const enc = buildEnclosureFromDraft(`Destino ${savedEnclosures.length + 1}`);
      if (!enc) return;
      exitPickMode();
      startGuidedTransfer(enc);
    });

    // Pestaña Recintos (coordenadas manuales)
    document.querySelectorAll("#enc-type-pills .pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        setEnclosureFormType(btn.dataset.type);
        renderDraftOnMap();
      });
    });

    document.getElementById("circ-rad").addEventListener("input", (e) => {
      document.getElementById("circ-rad-lbl").textContent = `${e.target.value} m`;
      renderDraftOnMap();
    });

    document.getElementById("btn-add-vertex").addEventListener("click", () => {
      const lat = Number(document.getElementById("add-lat").value);
      const lon = Number(document.getElementById("add-lon").value);
      if (Number.isNaN(lat) || Number.isNaN(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) {
        alert("Introduce una latitud y longitud válidas (ej: 43.226800 y -2.941900).");
        return;
      }
      draftPoints = parsePolygonTextarea();
      draftPoints.push([Number(lat.toFixed(6)), Number(lon.toFixed(6))]);
      syncDraftToTextarea();
      renderDraftOnMap();
      document.getElementById("add-lat").value = "";
      document.getElementById("add-lon").value = "";
    });

    document.getElementById("btn-clear-vertices").addEventListener("click", () => {
      draftPoints = [];
      document.getElementById("poly-coords").value = "";
      renderDraftOnMap();
    });

    document.getElementById("btn-form-set-active").addEventListener("click", () => {
      const enc = buildEnclosureFromForm("Recinto Personalizado");
      if (!enc) return;
      const mv = document.getElementById("chk-move-sheep")?.checked ?? true;
      applyEnclosureToCollar(enc, mv);
    });

    document.getElementById("btn-form-transfer").addEventListener("click", () => {
      const enc = buildEnclosureFromForm("Nuevo Recinto Destino");
      if (!enc) return;
      startGuidedTransfer(enc);
    });

    document.getElementById("btn-form-save").addEventListener("click", () => {
      const enc = buildEnclosureFromForm(`Recinto ${savedEnclosures.length + 1}`);
      if (!enc) return;
      saveOrUpdateEnclosure(enc);
      addLog("RECINTO", `Recinto '${enc.name}' guardado en Mis Recintos`);
    });

    document.getElementById("btn-reset-presets").addEventListener("click", () => {
      savedEnclosures = JSON.parse(JSON.stringify(PRESET_ENCLOSURES));
      persistSavedEnclosures();
      renderSavedEnclosures();
    });

    // Pills remotos (Experimentos 1, 2, 3)
    document.querySelectorAll("#gps-env-pills .pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => sendCommand({ cmd: "set_env", gps_env: btn.dataset.env }));
    });
    document.querySelectorAll("#net-place-pills .pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => sendCommand({ cmd: "set_env", net_place: btn.dataset.place }));
    });
    document.querySelectorAll("#interval-pills .pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => sendCommand({ cmd: "set_interval", interval_s: Number(btn.dataset.iv) }));
    });

    // Conexión y Logs
    document.getElementById("inp-channel").value = channel;
    document.getElementById("sel-broker").value = brokerUrl;
    document.getElementById("btn-connect").addEventListener("click", connectMqtt);

    document.getElementById("btn-download-logs").addEventListener("click", () => {
      const header =
        "======================================================================\n" +
        "REGISTRO DE LOGS · APP DEL PASTOR (Collar GPS con SIM · 1º Bach)\n" +
        `Canal: ${channel} | Exportado: ${nowFullStr()}\n` +
        "======================================================================\n";
      downloadTextFile("app_pastor_logs.txt", header + logLines.join("\n") + "\n");
    });

    document.getElementById("btn-clear-logs").addEventListener("click", () => {
      logLines.length = 0;
      document.getElementById("log-console").textContent = "";
    });

    document.getElementById("btn-export-exp2").addEventListener("click", () => {
      const rows = ["Lugar,Dia,Mensaje,Hora_envio,Hora_llegada,Retraso_s,Recibido,CSQ,Tipo_red,Notas"];
      [...smsHistory].reverse().forEach((s) => {
        rows.push(`${s.place},1,${s.seq},${s.sent_time},${s.arrival_time},${s.delay_s},Sí,${s.csq},${s.network_type},${s.reason}`);
      });
      downloadTextFile("experimento2_sms.csv", rows.join("\n") + "\n", "text/csv;charset=utf-8");
    });
  }

  // ---------------- Arranque ----------------
  window.addEventListener("DOMContentLoaded", () => {
    initMap();
    bindUI();
    renderSavedEnclosures();
    // Cargar ejemplo de coordenadas iniciales en el textarea para referencia rápida
    loadEnclosureIntoForm(savedEnclosures[1] || PRESET_ENCLOSURES[1]);
    draftPoints = [];
    renderDraftOnMap();
    addLog("BOOT", "App del Pastor v2 iniciada · Control de recintos por coordenadas y traslado guiado");
    connectMqtt();

    if ("serviceWorker" in navigator && (location.protocol === "https:" || location.hostname === "localhost")) {
      navigator.serviceWorker.register("./sw.js").catch(() => {});
    }
  });
})();
