(() => {
  "use strict";

  const TOPIC_PREFIX = "collar-gps-bizkaia";
  const DEFAULT_CHANNEL = "COLLAR-BIZKAIA-01";
  const DEFAULT_BROKER = "wss://broker.emqx.io:8084/mqtt";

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

  // Map objects
  let map = null;
  let osmLayer = null;
  let satLayer = null;
  let isSat = true;
  let fenceCircle = null;
  let warnCircle = null;
  let p95Circle = null;
  let sheepMarker = null;
  let trailLine = null;
  let firstFixCentered = false;

  // Helpers
  function sanitizeChannel(raw) {
    const clean = (raw || "").trim().toUpperCase().replace(/[^A-Z0-9_-]/g, "");
    return clean || DEFAULT_CHANNEL;
  }

  function nowTimeStr() {
    const d = new Date();
    return d.toTimeString().slice(0, 8);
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

  function addLog(tag, msg) {
    const line = `[${nowFullStr()}] [${tag.padEnd(7, " ")}] ${msg}`;
    logLines.push(line);
    if (logLines.length > 600) logLines.shift();
    const box = document.getElementById("log-console");
    if (box) {
      box.textContent = logLines.join("\n");
      box.scrollTop = box.scrollHeight;
    }
  }

  function playAlertSound(isDanger) {
    const enabled = document.getElementById("chk-sound")?.checked;
    if (!enabled) return;
    if (navigator.vibrate) {
      navigator.vibrate(isDanger ? [350, 120, 350, 120, 450] : [180, 100, 180]);
    }
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      const ctx = new AudioCtx();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = isDanger ? "sawtooth" : "sine";
      osc.frequency.value = isDanger ? 920 : 660;
      gain.gain.value = 0.14;
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + (isDanger ? 0.35 : 0.18));
    } catch (_) {
      // Ignorar si el navegador bloquea audio antes de interacción
    }
  }

  // ---------------- Inicialización Mapa Leaflet ----------------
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

    fenceCircle = L.circle([initialLat, initialLon], {
      radius: 50,
      color: "#22c55e",
      fillColor: "#22c55e",
      fillOpacity: 0.14,
      weight: 3,
    }).addTo(map);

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

    const sheepIcon = L.divIcon({
      className: "sheep-pin",
      html: `<div style="width:32px;height:32px;border-radius:50%;background:#0f172a;border:3px solid #22c55e;display:flex;align-items:center;justify-content:center;font-size:16px;box-shadow:0 2px 10px rgba(0,0,0,0.6);">🐑</div>`,
      iconSize: [32, 32],
      iconAnchor: [16, 16],
    });
    sheepMarker = L.marker([initialLat, initialLon], { icon: sheepIcon }).addTo(map);
    sheepMarker.bindPopup("Collar C1 · Esperando GPS");

    // Doble clic en el mapa para mover el centro de la valla virtual
    map.on("dblclick", (e) => {
      const r = lastState ? lastState.fence_radius_m : Number(document.getElementById("fence-rad-range").value);
      sendCommand({
        cmd: "set_fence",
        lat: Number(e.latlng.lat.toFixed(6)),
        lon: Number(e.latlng.lng.toFixed(6)),
        radius_m: r,
      });
      addLog("VALLA", `Nuevo centro de valla enviado: (${e.latlng.lat.toFixed(6)}, ${e.latlng.lng.toFixed(6)})`);
    });
  }

  // ---------------- Conexión MQTT por Internet (WSS) ----------------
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
        if (err) {
          addLog("ERROR", `Error suscribiendo tópicos: ${err.message}`);
        } else {
          addLog("NET", `Suscrito por Internet a ${channel} (telemetría y SMS)`);
        }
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
      } catch (e) {
        addLog("ERROR", `Trama JSON inválida en ${topic}`);
        return;
      }

      if (topic.endsWith("/telemetry")) {
        handleTelemetry(data);
      } else if (topic.endsWith("/sms")) {
        handleSms(data);
      }
    });
  }

  function sendCommand(payload) {
    if (!client || !connected) {
      addLog("ERROR", "No conectado a Internet. Revisa la pestaña Logs/Red.");
      return;
    }
    const topic = `${TOPIC_PREFIX}/${channel}/cmd`;
    client.publish(topic, JSON.stringify(payload), { qos: 1 });
    addLog("CMD_TX", `Enviado al collar: ${JSON.stringify(payload)}`);
  }

  // ---------------- Procesamiento de Telemetría ----------------
  function handleTelemetry(d) {
    lastState = d;

    // Banner de estado
    const banner = document.getElementById("alert-banner");
    const alertText = document.getElementById("alert-text");
    const alertTime = document.getElementById("alert-time");
    alertTime.textContent = d.ts || nowTimeStr();

    banner.classList.remove("ok", "warn", "danger");
    if (d.fence_state === "FUERA_VALLA") {
      banner.classList.add("danger");
      alertText.textContent = `🚨 ¡OVEJA FUERA DE LA VALLA! (+${Math.abs(d.dist_border_m).toFixed(1)} m)`;
      if (prevFenceState !== "FUERA_VALLA") {
        addLog("ALARMA", `¡FUGA DETECTADA! Lat=${d.meas_lat}, Lon=${d.meas_lon} (+${Math.abs(d.dist_border_m).toFixed(1)} m)`);
        playAlertSound(true);
      }
    } else if (d.fence_state === "AVISO_BORDE") {
      banner.classList.add("warn");
      alertText.textContent = `⚠ Zumbador activo: a ${d.dist_border_m.toFixed(1)} m del borde`;
      if (prevFenceState !== "AVISO_BORDE") {
        addLog("VALLA", `Aviso acústico en el collar (${d.dist_border_m.toFixed(1)} m del borde)`);
        playAlertSound(false);
      }
    } else {
      banner.classList.add("ok");
      alertText.textContent = `✔ Dentro de la valla virtual (${d.dist_border_m.toFixed(1)} m al borde)`;
      if (prevFenceState && prevFenceState !== "DENTRO") {
        addLog("VALLA", "La oveja ha vuelto dentro de la valla virtual");
      }
    }
    prevFenceState = d.fence_state;

    // HUD del mapa
    document.getElementById("hud-border").textContent = `${d.dist_border_m >= 0 ? "+" : ""}${d.dist_border_m.toFixed(1)} m`;
    document.getElementById("hud-csq").textContent = d.csq === 99 ? "Sin red" : `${d.csq}/31`;
    document.getElementById("hud-sats").textContent = `${d.sats} sat`;
    document.getElementById("hud-bat").textContent = `${Math.round(d.battery_pct)}%`;

    // Actualizar mapa
    if (map && typeof d.meas_lat === "number" && typeof d.meas_lon === "number") {
      const fColor = d.fence_state === "DENTRO" ? "#22c55e" : d.fence_state === "AVISO_BORDE" ? "#f59e0b" : "#ef4444";
      fenceCircle.setLatLng([d.fence_lat, d.fence_lon]);
      fenceCircle.setRadius(d.fence_radius_m);
      fenceCircle.setStyle({ color: fColor, fillColor: fColor });

      warnCircle.setLatLng([d.fence_lat, d.fence_lon]);
      warnCircle.setRadius(Math.max(1, d.fence_radius_m - (d.warning_margin_m || 8)));

      p95Circle.setLatLng([d.meas_lat, d.meas_lon]);
      p95Circle.setRadius(Math.max(1, d.exp1?.p95 || 3));

      sheepMarker.setLatLng([d.meas_lat, d.meas_lon]);
      sheepMarker.setIcon(
        L.divIcon({
          className: "sheep-pin",
          html: `<div style="width:32px;height:32px;border-radius:50%;background:#0f172a;border:3px solid ${fColor};display:flex;align-items:center;justify-content:center;font-size:16px;box-shadow:0 2px 10px rgba(0,0,0,0.65);">🐑</div>`,
          iconSize: [32, 32],
          iconAnchor: [16, 16],
        })
      );
      sheepMarker.setPopupContent(
        `<strong>Collar ${d.collar_id}</strong><br/>${d.meas_lat.toFixed(6)}, ${d.meas_lon.toFixed(6)}<br/>Estado: ${d.fence_state}<br/>Zumbador: ${d.buzzer_state}`
      );

      trailCoords.push([d.meas_lat, d.meas_lon]);
      if (trailCoords.length > 80) trailCoords.shift();
      trailLine.setLatLngs(trailCoords);

      if (!firstFixCentered) {
        map.setView([d.fence_lat, d.fence_lon], 17);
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

    // Sincronizar botones activos
    syncPills("#gps-env-pills .pill-btn", "env", d.gps_env);
    syncPills("#net-place-pills .pill-btn", "place", d.net_place);
    syncPills("#interval-pills .pill-btn", "iv", String(d.interval_s));
  }

  function syncPills(selector, attr, activeVal) {
    document.querySelectorAll(selector).forEach((btn) => {
      btn.classList.toggle("active", btn.dataset[attr] === activeVal);
    });
  }

  // ---------------- Procesamiento de SMS / Avisos ----------------
  function handleSms(pkt) {
    const arrivalTime = nowTimeStr();
    const realDelayS = pkt.sent_epoch_ms
      ? Math.max(0.1, (Date.now() - pkt.sent_epoch_ms) / 1000)
      : pkt.simulated_delay_s || 1.0;
    const shownDelay = pkt.simulated_delay_s ?? Number(realDelayS.toFixed(1));

    const item = {
      ...pkt,
      arrival_time: arrivalTime,
      delay_s: Number(shownDelay.toFixed(1)),
    };
    smsHistory.unshift(item);
    if (smsHistory.length > 200) smsHistory.pop();

    addLog(
      "SMS_RX",
      `${item.sms_text} | Llegada=${arrivalTime} | Retraso=${item.delay_s}s | Red=${item.network_type} | ${item.reason}`
    );

    if (item.reason === "ALARMA_VALLA") {
      playAlertSound(true);
    }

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

  // ---------------- Descarga de archivos (.txt / .csv) ----------------
  function downloadTextFile(filename, content, mime = "text/plain;charset=utf-8") {
    if (window.AndroidBridge && typeof window.AndroidBridge.saveTextFile === "function") {
      window.AndroidBridge.saveTextFile(filename, content);
      addLog("FILE", `Archivo guardado en el teléfono: ${filename}`);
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
    // Tabs
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.tab;
        activeTab = target;
        document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === target));
        if (target === "tab-map" && map) {
          setTimeout(() => map.invalidateSize(), 120);
        }
        if (target === "tab-sms") {
          unreadSms = 0;
          document.getElementById("sms-badge").classList.remove("show");
        }
      });
    });

    document.getElementById("conn-badge").addEventListener("click", () => {
      document.querySelector('.nav-item[data-tab="tab-logs"]').click();
    });

    // Mapa botones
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
      if (map && lastState) {
        map.setView([lastState.meas_lat, lastState.meas_lon], 17);
      }
    });

    document.getElementById("btn-ping").addEventListener("click", () => sendCommand({ cmd: "ping" }));
    document.getElementById("btn-buzzer").addEventListener("click", () => sendCommand({ cmd: "buzzer" }));
    document.getElementById("btn-test-escape").addEventListener("click", () => sendCommand({ cmd: "force_escape" }));
    document.getElementById("btn-center-sheep").addEventListener("click", () => sendCommand({ cmd: "center_sheep" }));

    const drawer = document.getElementById("fence-drawer");
    document.getElementById("btn-toggle-fence").addEventListener("click", () => {
      drawer.classList.toggle("open");
      setTimeout(() => map && map.invalidateSize(), 120);
    });

    const range = document.getElementById("fence-rad-range");
    const radLbl = document.getElementById("fence-rad-label");
    range.addEventListener("input", () => {
      radLbl.textContent = `${range.value} m`;
    });

    document.getElementById("btn-apply-fence").addEventListener("click", () => {
      sendCommand({ cmd: "set_fence", radius_m: Number(range.value) });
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

    // Exportar CSV Experimento 2 (columnas exactas del dossier!)
    document.getElementById("btn-export-exp2").addEventListener("click", () => {
      const rows = ["Lugar,Dia,Mensaje,Hora_envio,Hora_llegada,Retraso_s,Recibido,CSQ,Tipo_red,Notas"];
      [...smsHistory].reverse().forEach((s) => {
        rows.push(
          `${s.place},1,${s.seq},${s.sent_time},${s.arrival_time},${s.delay_s},Sí,${s.csq},${s.network_type},${s.reason}`
        );
      });
      downloadTextFile("experimento2_sms.csv", rows.join("\n") + "\n", "text/csv;charset=utf-8");
    });
  }

  // ---------------- Arranque ----------------
  window.addEventListener("DOMContentLoaded", () => {
    initMap();
    bindUI();
    addLog("BOOT", "App del Pastor iniciada · Lista para conectar con CollarGPS_Simulador.exe por Internet");
    connectMqtt();

    if ("serviceWorker" in navigator && (location.protocol === "https:" || location.hostname === "localhost")) {
      navigator.serviceWorker.register("./sw.js").catch(() => {});
    }
  });
})();
