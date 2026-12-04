(() => {
  "use strict";

  const TOPIC_PREFIX = "collar-gps-bizkaia";
  const DEFAULT_CHANNEL = "COLLAR-BIZKAIA-01";
  const DEFAULT_BROKER = "wss://broker.emqx.io:8084/mqtt";
  const STORAGE_ENCLOSURES_KEY = "pastor_saved_enclosures_v3";

  // Utilidad local para construir vértices de distintas formas en metros
  function xyToLatLon(refLat, refLon, xM, yM) {
    const lat = refLat + yM / 110540;
    const cosLat = Math.max(0.01, Math.cos((refLat * Math.PI) / 180));
    const lon = refLon + xM / (111320 * cosLat);
    return [Number(lat.toFixed(6)), Number(lon.toFixed(6))];
  }

  function buildShapeVertices(shape, cLat, cLon, widthM = 100, heightM = 70, rotDeg = 0) {
    const hw = Math.max(12, widthM / 2);
    const hh = Math.max(12, heightM / 2);
    const r = Math.max(hw, hh);
    let local = [];
    if (shape === "rectangle") {
      local = [[-hw, hh], [hw, hh], [hw, -hh], [-hw, -hh]];
    } else if (shape === "triangle") {
      local = [[0, r], [r * 0.92, -r * 0.68], [-r * 0.92, -r * 0.68]];
    } else if (shape === "hexagon") {
      for (let k = 0; k < 6; k++) {
        const a = (60 * k * Math.PI) / 180;
        local.push([r * Math.cos(a), r * Math.sin(a)]);
      }
    } else if (shape === "l_shape") {
      local = [[-hw, hh], [0, hh], [0, 0], [hw, 0], [hw, -hh], [-hw, -hh]];
    }
    const rad = (rotDeg * Math.PI) / 180;
    const ca = Math.cos(rad);
    const sa = Math.sin(rad);
    return local.map(([lx, ly]) => xyToLatLon(cLat, cLon, lx * ca - ly * sa, lx * sa + ly * ca));
  }

  function makePresetEnclosure(id, name, shape, cLat, cLon, wM, hM, rotDeg = 0) {
    if (shape === "circle") {
      return { id, name, type: "circle", shape: "circle", center_lat: cLat, center_lon: cLon, radius_m: wM / 2, vertices: [] };
    }
    const vertices = buildShapeVertices(shape, cLat, cLon, wM, hM, rotDeg);
    return {
      id,
      name,
      type: "polygon",
      shape,
      center_lat: cLat,
      center_lon: cLon,
      radius_m: Math.round(Math.max(wM, hM) / 2),
      width_m: wM,
      height_m: hM,
      rotation_deg: rotDeg,
      vertices,
    };
  }

  // 4 recintos iniciales de DISTINTAS FORMAS en Monte Pagasarri (Bilbao)
  const PRESET_ENCLOSURES = [
    makePresetEnclosure("preset-rect", "Cortafuegos Oeste (Rectángulo)", "rectangle", 43.2265, -2.9428, 100, 72, 0),
    makePresetEnclosure("preset-l", "Parcela Este (Forma en L)", "l_shape", 43.2271, -2.9412, 105, 90, 0),
    makePresetEnclosure("preset-hex", "Prado Norte (Hexágono)", "hexagon", 43.2277, -2.9426, 95, 95, 15),
    makePresetEnclosure("preset-tri", "Ladera Sur (Triángulo)", "triangle", 43.2255, -2.9417, 105, 105, 0),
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
  let showIndividualSheep = true;

  const smsHistory = [];
  const meshHistory = [];
  const logLines = [];
  let savedEnclosures = loadSavedEnclosures();

  // Estado del selector / creador de formas
  let encFormShape = "polygon"; // polygon | rectangle | triangle | hexagon | l_shape | circle
  let pickMode = null; // null | "enclosure" | "transfer"
  let draftPoints = [];

  // Capas de Leaflet
  let map = null;
  let osmLayer = null;
  let satLayer = null;
  let isSat = true;
  let activeLayer = null;
  let targetLayer = null;
  let corridorLine = null;
  let corridorBand = null;
  let flockQuadLayer = null;
  let flockCornersGroup = null;
  let sheepLayerGroup = null;
  let meshLinksGroup = null;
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
      gain.gain.value = 0.12;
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
    if (tabId === "tab-map" && map) setTimeout(() => map.invalidateSize(), 120);
    if (tabId === "tab-sms") {
      unreadSms = 0;
      document.getElementById("sms-badge").classList.remove("show");
    }
  }

  // ---------------- Construcción de recintos de cualquier forma ----------------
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

  function syncDraftToForm() {
    if (encFormShape === "polygon") {
      document.getElementById("poly-coords").value = draftPoints.map((p) => `${p[0].toFixed(6)}, ${p[1].toFixed(6)}`).join("\n");
    } else if (draftPoints.length > 0) {
      const c = draftPoints[draftPoints.length - 1];
      document.getElementById("geom-lat").value = c[0].toFixed(6);
      document.getElementById("geom-lon").value = c[1].toFixed(6);
    }
  }

  function buildEnclosureObject(name, shape, centerLat, centerLon, verts, wM, hM, rotDeg) {
    if (shape === "circle") {
      return {
        id: `enc-${Date.now()}`,
        name,
        type: "circle",
        shape: "circle",
        center_lat: Number(centerLat.toFixed(6)),
        center_lon: Number(centerLon.toFixed(6)),
        radius_m: Number((wM / 2).toFixed(1)),
        vertices: [],
      };
    }
    const finalVerts =
      shape === "polygon" ? verts : buildShapeVertices(shape, centerLat, centerLon, wM, hM, rotDeg);
    if (!finalVerts || finalVerts.length < 3) return null;
    const cLat = finalVerts.reduce((s, v) => s + v[0], 0) / finalVerts.length;
    const cLon = finalVerts.reduce((s, v) => s + v[1], 0) / finalVerts.length;
    const maxR = Math.max(...finalVerts.map((v) => haversineM(cLat, cLon, v[0], v[1])));
    return {
      id: `enc-${Date.now()}`,
      name,
      type: "polygon",
      shape,
      center_lat: Number(cLat.toFixed(6)),
      center_lon: Number(cLon.toFixed(6)),
      radius_m: Number(Math.max(12, maxR).toFixed(1)),
      width_m: wM,
      height_m: hM,
      rotation_deg: rotDeg,
      vertices: finalVerts,
    };
  }

  function buildEnclosureFromForm(fallbackName = "Recinto Personalizado") {
    const name = (document.getElementById("enc-name").value || fallbackName).trim();
    if (encFormShape === "polygon") {
      const verts = parsePolygonTextarea();
      if (verts.length < 3) {
        alert("Un polígono libre necesita al menos 3 vértices (lat, lon). Toca el mapa o escríbelos.");
        return null;
      }
      return buildEnclosureObject(name, "polygon", 0, 0, verts, 100, 70, 0);
    }
    const lat = Number(document.getElementById("geom-lat").value);
    const lon = Number(document.getElementById("geom-lon").value);
    const wM = Number(document.getElementById("geom-width").value || 100);
    const hM = Number(document.getElementById("geom-height").value || 70);
    const rot = Number(document.getElementById("geom-rot").value || 0);
    if (Number.isNaN(lat) || Number.isNaN(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) {
      alert("Introduce una latitud y longitud válidas.");
      return null;
    }
    return buildEnclosureObject(name, encFormShape, lat, lon, [], wM, hM, rot);
  }

  function buildEnclosureFromDraft(defaultName) {
    const typedName = (document.getElementById("enc-name").value || "").trim();
    const name = typedName && typedName !== "Recinto Nuevo" ? typedName : defaultName;
    if (encFormShape === "polygon") {
      if (draftPoints.length < 3) {
        alert(`Has marcado ${draftPoints.length} punto(s). Toca al menos 3 puntos en el mapa para cerrar la forma.`);
        return null;
      }
      return buildEnclosureObject(name, "polygon", 0, 0, draftPoints, 100, 70, 0);
    }
    if (!draftPoints.length) {
      alert("Toca un punto en el mapa para colocar el centro de la forma seleccionada.");
      return null;
    }
    const c = draftPoints[draftPoints.length - 1];
    const wM = Number(document.getElementById("geom-width").value || 100);
    const hM = Number(document.getElementById("geom-height").value || 70);
    const rot = Number(document.getElementById("geom-rot").value || 0);
    return buildEnclosureObject(name, encFormShape, c[0], c[1], [], wM, hM, rot);
  }

  function setEnclosureShape(shape) {
    encFormShape = shape;
    syncPills("#enc-shape-pills .pill-btn", "shape", shape);
    const isPoly = shape === "polygon";
    document.getElementById("form-polygon").style.display = isPoly ? "block" : "none";
    document.getElementById("form-geom").style.display = isPoly ? "none" : "block";
    const needsHeight = shape === "rectangle" || shape === "l_shape";
    document.getElementById("geom-h-wrap").style.display = needsHeight ? "block" : "none";
    document.getElementById("geom-rot-wrap").style.display = shape === "circle" ? "none" : "block";
    renderDraftOnMap();
  }

  // ---------------- Mapa Leaflet ----------------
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

    flockCornersGroup = L.layerGroup().addTo(map);
    sheepLayerGroup = L.layerGroup().addTo(map);
    meshLinksGroup = L.layerGroup().addTo(map);
    draftLayerGroup = L.layerGroup().addTo(map);

    map.on("click", (e) => {
      if (!pickMode) return;
      const lat = Number(e.latlng.lat.toFixed(6));
      const lon = Number(e.latlng.lng.toFixed(6));
      if (encFormShape === "polygon") draftPoints.push([lat, lon]);
      else draftPoints = [[lat, lon]];
      syncDraftToForm();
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
        html: `<div style="width:22px;height:22px;border-radius:50%;background:#0284c7;border:2px solid #fff;color:#fff;font-size:11px;font-weight:700;display:flex;align-items:center;justify-content:center;">${idx + 1}</div>`,
        iconSize: [22, 22],
        iconAnchor: [11, 11],
      });
      L.marker(pt, { icon: markerIcon }).addTo(draftLayerGroup);
    });

    if (encFormShape === "polygon") {
      if (draftPoints.length >= 3) {
        L.polygon(draftPoints, { color: "#22d3ee", fillColor: "#22d3ee", fillOpacity: 0.18, weight: 2.5, dashArray: "6 4" }).addTo(draftLayerGroup);
      } else if (draftPoints.length === 2) {
        L.polyline(draftPoints, { color: "#22d3ee", weight: 2.5, dashArray: "6 4" }).addTo(draftLayerGroup);
      }
    } else {
      const c = draftPoints[draftPoints.length - 1];
      const wM = Number(document.getElementById("geom-width").value || 100);
      const hM = Number(document.getElementById("geom-height").value || 70);
      const rot = Number(document.getElementById("geom-rot").value || 0);
      const preview = buildEnclosureObject("Preview", encFormShape, c[0], c[1], [], wM, hM, rot);
      const lyr = drawEnclosureLayer(preview, { color: "#22d3ee", fillColor: "#22d3ee", fillOpacity: 0.2, weight: 2.5, dashArray: "6 4" });
      if (lyr) lyr.addTo(draftLayerGroup);
    }
  }

  function enterPickMode(mode) {
    pickMode = mode;
    draftPoints = [];
    renderDraftOnMap();
    switchTab("tab-map");
    document.getElementById("pick-bar").classList.add("open");
    document.getElementById("pick-title").textContent =
      mode === "transfer"
        ? `🧭 Marca destino (${encFormShape}) para trasladar TODO el conjunto`
        : `📐 Marca recinto (${encFormShape}) tocando el mapa`;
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
    if (encFormShape === "polygon") {
      sub.textContent =
        draftPoints.length === 0
          ? "Toca en el mapa los vértices del recinto (mínimo 3 puntos)."
          : `${draftPoints.length} vértice(s)${draftPoints.length < 3 ? " · faltan " + (3 - draftPoints.length) : " · ¡listo!"}`;
    } else {
      sub.textContent = draftPoints.length
        ? `Centro de '${encFormShape}' marcado · puedes ajustar tamaño en Recintos o aplicar ya.`
        : `Toca 1 punto en el mapa para colocar la forma '${encFormShape}'.`;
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
    badge.classList.remove("online", "offline");
    if (state === "online") badge.classList.add("online");
    if (state === "offline") badge.classList.add("offline");
    document.getElementById("conn-text").textContent = label;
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
    client = mqtt.connect(brokerUrl, { clientId, clean: true, connectTimeout: 10000, reconnectPeriod: 3000 });

    client.on("connect", () => {
      connected = true;
      setConnUI("online", "Internet OK");
      const subs = [
        `${TOPIC_PREFIX}/${channel}/telemetry`,
        `${TOPIC_PREFIX}/${channel}/sms`,
        `${TOPIC_PREFIX}/${channel}/mesh/#`,
      ];
      client.subscribe(subs, { qos: 1 }, (err) => {
        if (err) addLog("ERROR", `Error suscribiendo: ${err.message}`);
        else addLog("NET", `Suscrito a telemetría, SMS y malla entre collares (${channel})`);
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
    client.on("error", (err) => addLog("ERROR", `Error MQTT: ${err?.message || err}`));

    client.on("message", (topic, payloadBuf) => {
      let data;
      try {
        data = JSON.parse(payloadBuf.toString("utf-8"));
      } catch (_) {
        return;
      }
      if (topic.endsWith("/telemetry")) handleTelemetry(data);
      else if (topic.endsWith("/sms")) handleSms(data);
      else if (topic.includes("/mesh/")) handleMeshPacket(data);
    });
  }

  function sendCommand(payload) {
    if (!client || !connected) {
      alert("Aún no estás conectado a Internet. Revisa la pestaña Red.");
      return false;
    }
    client.publish(`${TOPIC_PREFIX}/${channel}/cmd`, JSON.stringify(payload), { qos: 1 });
    addLog("CMD_TX", `Enviado al conjunto: ${JSON.stringify(payload)}`);
    return true;
  }

  function applyEnclosureToCollar(enc, moveSheep = true) {
    if (!enc) return;
    if (sendCommand({ cmd: "set_enclosure", enclosure: enc, move_sheep: moveSheep })) {
      addLog("RECINTO", `Recinto '${enc.name}' [${enc.shape || enc.type}] enviado al conjunto`);
      saveOrUpdateEnclosure(enc);
      switchTab("tab-map");
      if (map) map.setView([enc.center_lat, enc.center_lon], 17);
    }
  }

  function startGuidedTransfer(targetEnc) {
    if (!targetEnc) return;
    const speed = Number(document.getElementById("transfer-speed").value || 4.5);
    if (sendCommand({ cmd: "start_transfer", target_enclosure: targetEnc, speed_mps: speed, corridor_width_m: 16 })) {
      addLog("TRASLADO", `Traslado guiado del conjunto hacia '${targetEnc.name}' (${speed} m/s)`);
      saveOrUpdateEnclosure(targetEnc);
      switchTab("tab-map");
      if (map && lastState) {
        const bounds = L.latLngBounds([
          [lastState.meas_lat, lastState.meas_lon],
          [targetEnc.center_lat, targetEnc.center_lon],
        ]);
        map.fitBounds(bounds.pad(0.45));
      }
    }
  }

  function saveOrUpdateEnclosure(enc) {
    const idx = savedEnclosures.findIndex((e) => e.name.toLowerCase() === enc.name.toLowerCase());
    if (idx >= 0) savedEnclosures[idx] = { ...enc, id: savedEnclosures[idx].id };
    else savedEnclosures.unshift(enc);
    persistSavedEnclosures();
    renderSavedEnclosures();
  }

  // ---------------- Procesamiento de Malla entre Collares (Internet) ----------------
  function handleMeshPacket(pkt) {
    const latency = pkt.sent_ms ? Math.max(1, Date.now() - pkt.sent_ms) : 0;
    const item = {
      seq: pkt.seq || meshHistory.length + 1,
      ts: pkt.ts || nowTimeStr(),
      from_id: pkt.from_id || "C1",
      to_id: pkt.to_id || "TODOS",
      type: pkt.type || "SYNC",
      info: pkt.info || "",
      latency_ms: latency,
    };
    meshHistory.unshift(item);
    if (meshHistory.length > 40) meshHistory.pop();
    addLog("MESH_NET", `${item.from_id} → ${item.to_id} [${item.type}] (${item.latency_ms} ms) · ${item.info}`);
    renderMeshFeed();
  }

  function renderMeshFeed() {
    const box = document.getElementById("mesh-list");
    if (!box || !meshHistory.length) return;
    document.getElementById("m-lat").textContent = `${meshHistory[0].latency_ms} ms`;
    box.innerHTML = meshHistory
      .slice(0, 12)
      .map(
        (m) => `
        <div class="mesh-item">
          <div class="mh">
            <span>🔗 ${m.from_id} → ${m.to_id} · ${m.type}</span>
            <span>${m.ts} · ${m.latency_ms} ms</span>
          </div>
          <div class="mb">${m.info}</div>
        </div>
      `
      )
      .join("");
  }

  // ---------------- Procesamiento de Telemetría (Conjunto + 4 Esquinas + Mesh) ----------------
  function handleTelemetry(d) {
    lastState = d;
    const enc = d.enclosure || {
      name: "Recinto",
      type: "circle",
      shape: "circle",
      center_lat: d.fence_lat,
      center_lon: d.fence_lon,
      radius_m: d.fence_radius_m,
      vertices: [],
    };
    const fl = d.flock || {
      count: 1,
      center_lat: d.meas_lat,
      center_lon: d.meas_lon,
      width_m: 0,
      height_m: 0,
      inside_count: 1,
      outside_count: 0,
      state: d.fence_state,
      min_border_m: d.dist_border_m,
      corners: {
        izq_abajo: { id: "C1", lat: d.meas_lat, lon: d.meas_lon },
        izq_arriba: { id: "C1", lat: d.meas_lat, lon: d.meas_lon },
        der_arriba: { id: "C1", lat: d.meas_lat, lon: d.meas_lon },
        der_abajo: { id: "C1", lat: d.meas_lat, lon: d.meas_lon },
      },
      quad: [],
    };
    const tr = d.transfer || { active: false };
    const ms = d.mesh || { tx_count: 0, rx_count: 0, active_links: [], recent_events: [] };

    // Banner superior
    const banner = document.getElementById("alert-banner");
    const alertText = document.getElementById("alert-text");
    document.getElementById("alert-time").textContent = d.ts || nowTimeStr();

    banner.classList.remove("ok", "warn", "danger", "transfer");
    if (fl.state === "TRASLADO_GUIADO" && tr.target_enclosure) {
      banner.classList.add("transfer");
      alertText.textContent = `🧭 Guiando conjunto (${fl.count} ov) → '${tr.target_enclosure.name}' · ${Math.round(tr.progress_pct || 0)}%`;
    } else if (fl.state === "FUERA_VALLA") {
      banner.classList.add("danger");
      alertText.textContent = `🚨 ¡CONJUNTO FUERA! ${fl.outside_count}/${fl.count} oveja(s) fuera de '${enc.name}'`;
      if (prevFenceState !== "FUERA_VALLA") {
        addLog("ALARMA", `¡FUGA EN EL CONJUNTO! ${fl.outside_count} fuera de '${enc.name}'`);
        playAlertSound("danger");
      }
    } else if (fl.state === "AVISO_BORDE") {
      banner.classList.add("warn");
      alertText.textContent = `⚠ Borde del recinto: conjunto a ${fl.min_border_m.toFixed(1)} m del límite`;
      if (prevFenceState !== "AVISO_BORDE") playAlertSound("warn");
    } else {
      banner.classList.add("ok");
      alertText.textContent = `✔ Conjunto completo (${fl.count} ov) dentro de '${enc.name}'`;
      if (prevFenceState === "TRASLADO_GUIADO") {
        addLog("TRASLADO", `¡Conjunto completo dentro de '${enc.name}'!`);
        playAlertSound("success");
      }
    }
    prevFenceState = fl.state;

    // Caja de traslado guiado
    const tBox = document.getElementById("transfer-box");
    if (tr.active && tr.target_enclosure) {
      tBox.classList.add("active");
      document.getElementById("transfer-title").textContent = `🧭 Conjunto → '${tr.target_enclosure.name}' (${Math.round(tr.progress_pct)}%)`;
      document.getElementById("transfer-msg").textContent = tr.guidance_msg || `Faltan ${tr.dist_rem_m} m`;
      document.getElementById("transfer-fill").style.width = `${Math.min(100, Math.max(0, tr.progress_pct || 0))}%`;
    } else {
      tBox.classList.remove("active");
    }

    // HUD del mapa
    document.getElementById("hud-flock").textContent = `${fl.count} ov · ${Math.round(fl.width_m)}×${Math.round(fl.height_m)}m`;
    document.getElementById("hud-border").textContent = tr.active
      ? `${tr.dist_rem_m} m`
      : `${fl.min_border_m >= 0 ? "+" : ""}${fl.min_border_m.toFixed(1)} m`;
    document.getElementById("hud-mesh").textContent = `${ms.rx_count} pkt`;
    document.getElementById("hud-bat").textContent = `${Math.round(d.battery_pct)}%`;

    // Tarjeta del Conjunto y 4 esquinas (Pestaña Recintos)
    document.getElementById("flock-count-lbl").textContent = `${fl.count} ovejas (C1..C${fl.count})`;
    document.getElementById("flock-dim-badge").textContent = `${fl.width_m} × ${fl.height_m} m`;
    const cn = fl.corners;
    document.getElementById("c-nw-lbl").textContent = `↖ Izq. Arriba (${cn.izq_arriba.id})`;
    document.getElementById("c-nw-val").textContent = `${cn.izq_arriba.lat.toFixed(5)}, ${cn.izq_arriba.lon.toFixed(5)}`;
    document.getElementById("c-ne-lbl").textContent = `↗ Der. Arriba (${cn.der_arriba.id})`;
    document.getElementById("c-ne-val").textContent = `${cn.der_arriba.lat.toFixed(5)}, ${cn.der_arriba.lon.toFixed(5)}`;
    document.getElementById("c-sw-lbl").textContent = `↙ Izq. Abajo (${cn.izq_abajo.id})`;
    document.getElementById("c-sw-val").textContent = `${cn.izq_abajo.lat.toFixed(5)}, ${cn.izq_abajo.lon.toFixed(5)}`;
    document.getElementById("c-se-lbl").textContent = `↘ Der. Abajo (${cn.der_abajo.id})`;
    document.getElementById("c-se-val").textContent = `${cn.der_abajo.lat.toFixed(5)}, ${cn.der_abajo.lon.toFixed(5)}`;

    // Contadores Mesh
    document.getElementById("m-counts").textContent = `TX ${ms.tx_count} · RX ${ms.rx_count}`;
    if (!meshHistory.length && Array.isArray(ms.recent_events) && ms.recent_events.length) {
      ms.recent_events.forEach((ev) => meshHistory.push(ev));
      renderMeshFeed();
    }

    // ---------------- Renderizar mapa ----------------
    if (map) {
      const fColor = tr.active
        ? "#64748b"
        : fl.state === "DENTRO"
        ? "#22c55e"
        : fl.state === "AVISO_BORDE"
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

      // Destino y corredor de traslado
      [targetLayer, corridorLine, corridorBand].forEach((l) => l && map.removeLayer(l));
      targetLayer = corridorLine = corridorBand = null;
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
        corridorBand = L.polyline(routePts, { color: "#38bdf8", weight: 24, opacity: 0.18, lineCap: "round" }).addTo(map);
        corridorLine = L.polyline(routePts, { color: "#38bdf8", weight: 3, dashArray: "8 6" }).addTo(map);
      }

      // Polígono del CONJUNTO (las 4 esquinas: Izq-Abajo, Izq-Arriba, Der-Arriba, Der-Abajo)
      if (flockQuadLayer) map.removeLayer(flockQuadLayer);
      flockQuadLayer = null;
      if (Array.isArray(fl.quad) && fl.quad.length >= 3) {
        flockQuadLayer = L.polygon(fl.quad, {
          color: "#facc15",
          fillColor: "#facc15",
          fillOpacity: 0.16,
          weight: 2.5,
          dashArray: "5 4",
        }).addTo(map);
      }

      // Etiquetas de las 4 esquinas del conjunto
      flockCornersGroup.clearLayers();
      const cornerSpecs = [
        { key: "izq_abajo", label: "↙SO" },
        { key: "izq_arriba", label: "↖NO" },
        { key: "der_arriba", label: "↗NE" },
        { key: "der_abajo", label: "↘SE" },
      ];
      cornerSpecs.forEach(({ key, label }) => {
        const pt = cn[key];
        if (!pt) return;
        const ic = L.divIcon({
          className: "corner-tag",
          html: `<div style="background:rgba(15,23,42,0.88);border:1.5px solid #facc15;color:#fef08a;font-size:9.5px;font-weight:700;padding:1px 4px;border-radius:5px;white-space:nowrap;">${label} ${pt.id}</div>`,
          iconSize: [44, 16],
          iconAnchor: [22, -6],
        });
        L.marker([pt.lat, pt.lon], { icon: ic, interactive: false }).addTo(flockCornersGroup);
      });

      // Enlaces activos Mesh entre collares por Internet (morado)
      meshLinksGroup.clearLayers();
      (ms.active_links || []).forEach((lk) => {
        L.polyline(
          [
            [lk.from_lat, lk.from_lon],
            [lk.to_lat, lk.to_lon],
          ],
          { color: "#e879f9", weight: 2.2, opacity: 0.85, dashArray: "4 4" }
        ).addTo(meshLinksGroup);
      });

      // Ovejas individuales (o solo centroide del conjunto si se oculta vista individual)
      sheepLayerGroup.clearLayers();
      if (showIndividualSheep && Array.isArray(d.sheep)) {
        d.sheep.forEach((sh) => {
          const scol = tr.active
            ? "#22d3ee"
            : sh.state === "DENTRO"
            ? "#22c55e"
            : sh.state === "AVISO_BORDE"
            ? "#f59e0b"
            : "#ef4444";
          const sIcon = L.divIcon({
            className: "sheep-pin",
            html: `<div style="width:26px;height:26px;border-radius:50%;background:#0f172a;border:2.5px solid ${scol};color:#fff;font-size:10px;font-weight:700;display:flex;align-items:center;justify-content:center;box-shadow:0 2px 6px rgba(0,0,0,0.65);">${sh.id}</div>`,
            iconSize: [26, 26],
            iconAnchor: [13, 13],
          });
          L.marker([sh.lat, sh.lon], { icon: sIcon })
            .bindPopup(
              `<strong>Collar ${sh.id}</strong><br/>${sh.lat.toFixed(6)}, ${sh.lon.toFixed(6)}<br/>Estado: ${sh.state}<br/>CSQ: ${sh.csq} | Bat: ${sh.bat}%`
            )
            .addTo(sheepLayerGroup);
        });
      } else {
        // Centroide del conjunto
        const cIcon = L.divIcon({
          className: "flock-center",
          html: `<div style="width:36px;height:36px;border-radius:50%;background:#0f172a;border:3px solid #facc15;display:flex;align-items:center;justify-content:center;font-size:16px;box-shadow:0 2px 10px rgba(0,0,0,0.7);">🐑</div>`,
          iconSize: [36, 36],
          iconAnchor: [18, 18],
        });
        L.marker([fl.center_lat, fl.center_lon], { icon: cIcon })
          .bindPopup(`<strong>Conjunto (${fl.count} ovejas)</strong><br/>${fl.width_m} × ${fl.height_m} m`)
          .addTo(sheepLayerGroup);
      }

      if (!firstFixCentered) {
        map.setView([enc.center_lat, enc.center_lon], 17);
        firstFixCentered = true;
      }
    }

    // Pestaña Datos (Experimentos 1, 2 y 3)
    document.getElementById("t-coords").textContent = `${fl.center_lat.toFixed(6)}, ${fl.center_lon.toFixed(6)}`;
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
        ? "Sin cobertura móvil (CSQ=99)."
        : `Calidad: ${csqPct}% · SMS recibidos: ${d.exp2_ok}/${d.exp2_sent} (${d.exp2_pct}%)`;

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
      box.innerHTML = `<div class="empty-state">No hay recintos guardados.</div>`;
      return;
    }
    const shapeNames = {
      polygon: "Polígono",
      rectangle: "Rectángulo",
      triangle: "Triángulo",
      hexagon: "Hexágono",
      l_shape: "Forma en L",
      circle: "Círculo",
    };
    const activeName = lastState?.enclosure?.name || "";
    box.innerHTML = savedEnclosures
      .map((enc) => {
        const isCurrent = activeName && activeName.toLowerCase() === enc.name.toLowerCase();
        const tag = shapeNames[enc.shape || enc.type] || enc.type;
        return `
          <div class="enc-item ${isCurrent ? "active-enc" : ""}">
            <div class="enc-head">
              <span class="enc-name">${enc.name} ${isCurrent ? "✔" : ""}</span>
              <span class="sms-tag">${tag}</span>
            </div>
            <div class="enc-meta">Centro: ${Number(enc.center_lat).toFixed(5)}, ${Number(enc.center_lon).toFixed(5)} · ${enc.vertices?.length ? enc.vertices.length + " vértices" : "R=" + enc.radius_m + "m"}</div>
            <div class="enc-btns">
              <button class="btn btn-sm btn-cyan" data-act="transfer" data-id="${enc.id}" type="button">🧭 Trasladar conjunto aquí</button>
              <button class="btn btn-sm btn-green" data-act="activate" data-id="${enc.id}" type="button">✔ Fijar</button>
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
        if (btn.dataset.act === "transfer") startGuidedTransfer(enc);
        else if (btn.dataset.act === "activate") {
          const mv = document.getElementById("chk-move-sheep")?.checked ?? true;
          applyEnclosureToCollar(enc, mv);
        } else if (btn.dataset.act === "delete") {
          savedEnclosures = savedEnclosures.filter((e) => e.id !== enc.id);
          persistSavedEnclosures();
          renderSavedEnclosures();
        }
      });
    });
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

    document.getElementById("btn-toggle-view").addEventListener("click", () => {
      showIndividualSheep = !showIndividualSheep;
      document.getElementById("btn-toggle-view").textContent = showIndividualSheep ? "🐑 Conjunto+Ov" : "🟨 Solo Conjunto";
      if (lastState) handleTelemetry(lastState);
    });

    // Acciones de conjunto y malla
    document.getElementById("btn-regroup").addEventListener("click", () => sendCommand({ cmd: "regroup_flock" }));
    document.getElementById("btn-regroup-2").addEventListener("click", () => sendCommand({ cmd: "regroup_flock" }));
    document.getElementById("btn-buzzer").addEventListener("click", () => sendCommand({ cmd: "buzzer" }));
    document.getElementById("btn-ping-2").addEventListener("click", () => sendCommand({ cmd: "ping" }));
    document.getElementById("btn-mesh-test").addEventListener("click", () => sendCommand({ cmd: "mesh_ping" }));
    document.getElementById("btn-mesh-test-2").addEventListener("click", () => sendCommand({ cmd: "mesh_ping" }));
    document.getElementById("btn-test-escape").addEventListener("click", () => sendCommand({ cmd: "force_escape", scope: "single" }));
    document.getElementById("btn-center-sheep").addEventListener("click", () => sendCommand({ cmd: "center_sheep" }));
    document.getElementById("btn-cancel-transfer").addEventListener("click", () => sendCommand({ cmd: "cancel_transfer" }));

    document.getElementById("btn-flock-plus").addEventListener("click", () => {
      const cur = lastState?.flock?.count || 6;
      sendCommand({ cmd: "set_flock_size", count: Math.min(20, cur + 1) });
    });
    document.getElementById("btn-flock-minus").addEventListener("click", () => {
      const cur = lastState?.flock?.count || 6;
      sendCommand({ cmd: "set_flock_size", count: Math.max(2, cur - 1) });
    });

    // Selector en mapa
    document.getElementById("btn-map-draw-recinto").addEventListener("click", () => enterPickMode("enclosure"));
    document.getElementById("btn-map-transfer").addEventListener("click", () => enterPickMode("transfer"));
    document.getElementById("btn-open-map-picker").addEventListener("click", () => enterPickMode("enclosure"));

    document.getElementById("btn-pick-undo").addEventListener("click", () => {
      draftPoints.pop();
      syncDraftToForm();
      renderDraftOnMap();
      updatePickBarSubtitle();
    });
    document.getElementById("btn-pick-clear").addEventListener("click", () => {
      draftPoints = [];
      syncDraftToForm();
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

    // Selector de formas de recinto
    document.querySelectorAll("#enc-shape-pills .pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => setEnclosureShape(btn.dataset.shape));
    });

    document.getElementById("geom-width").addEventListener("input", (e) => {
      document.getElementById("geom-w-lbl").textContent = `${e.target.value} m`;
      renderDraftOnMap();
    });
    document.getElementById("geom-height").addEventListener("input", (e) => {
      document.getElementById("geom-h-lbl").textContent = `${e.target.value} m`;
      renderDraftOnMap();
    });
    document.getElementById("geom-rot").addEventListener("input", (e) => {
      document.getElementById("geom-rot-lbl").textContent = `${e.target.value}°`;
      renderDraftOnMap();
    });

    document.getElementById("btn-add-vertex").addEventListener("click", () => {
      const lat = Number(document.getElementById("add-lat").value);
      const lon = Number(document.getElementById("add-lon").value);
      if (Number.isNaN(lat) || Number.isNaN(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) {
        alert("Introduce latitud y longitud válidas.");
        return;
      }
      draftPoints = parsePolygonTextarea();
      draftPoints.push([Number(lat.toFixed(6)), Number(lon.toFixed(6))]);
      syncDraftToForm();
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
      addLog("RECINTO", `Recinto '${enc.name}' [${enc.shape}] guardado`);
    });

    document.getElementById("btn-reset-presets").addEventListener("click", () => {
      savedEnclosures = JSON.parse(JSON.stringify(PRESET_ENCLOSURES));
      persistSavedEnclosures();
      renderSavedEnclosures();
    });

    // Experimentos remotos
    document.querySelectorAll("#gps-env-pills .pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => sendCommand({ cmd: "set_env", gps_env: btn.dataset.env }));
    });
    document.querySelectorAll("#net-place-pills .pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => sendCommand({ cmd: "set_env", net_place: btn.dataset.place }));
    });
    document.querySelectorAll("#interval-pills .pill-btn").forEach((btn) => {
      btn.addEventListener("click", () => sendCommand({ cmd: "set_interval", interval_s: Number(btn.dataset.iv) }));
    });

    // Red y logs
    document.getElementById("inp-channel").value = channel;
    document.getElementById("sel-broker").value = brokerUrl;
    document.getElementById("btn-connect").addEventListener("click", connectMqtt);

    document.getElementById("btn-download-logs").addEventListener("click", () => {
      const header =
        "======================================================================\n" +
        "REGISTRO DE LOGS · APP DEL PASTOR v3 (Rebaño + Malla Internet)\n" +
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
    setEnclosureShape("polygon");
    addLog("BOOT", "App del Pastor v3 iniciada · Recintos multiforma, conjunto 4 esquinas y malla Internet");
    connectMqtt();

    if ("serviceWorker" in navigator && (location.protocol === "https:" || location.hostname === "localhost")) {
      navigator.serviceWorker.register("./sw.js").catch(() => {});
    }
  });
})();
