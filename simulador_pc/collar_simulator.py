#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Collar GPS con SIM (LilyGO T-SIM7000G) - Simulador de PC (.exe)
Proyecto 1º Bachillerato · Bizkaia / Bilbao
"El pastor en el bolsillo: precisión, cobertura y autonomía de un collar GPS con SIM"

Funciones:
- Microcontrolador ESP32 + Módem LTE-M / NB-IoT SIM7000G + Receptor GNSS + Zumbador pasivo + Batería 18650
- Recintos de Valla Virtual por coordenadas (Círculo o Polígono de vértices lat/lon)
- Traslado guiado del rebaño de un recinto existente a uno nuevo mediante corredor virtual y pitidos de guía
- Experimento 1: Error GPS en entornos A (abierto), B (junto a edificios), C (bajo árboles) con P50 y P95
- Experimento 2: Cobertura móvil y retraso en lugares U (urbano), V (valle), M (monte) con tramas SMS exactas del dossier
- Experimento 3: Consumo eléctrico (medidor USB, mWh, P_media) y autonomía estimada según intervalo (1, 5, 15 min)
- Comunicación por Internet mediante MQTT sobre WebSockets seguros (WSS) con la App del Pastor (APK / Web)
- Registro continuo de logs en archivo .txt (collar_gps_logs.txt)
"""

import csv
import datetime
import json
import math
import os
import random
import ssl
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    import winsound
except ImportError:
    winsound = None

import paho.mqtt.client as mqtt

# ---------------------------------------------------------------------------
# Constantes del proyecto (fieles al dossier de 1º Bachillerato · Bizkaia)
# ---------------------------------------------------------------------------
APP_TITLE = "Collar GPS con SIM · Simulador LilyGO T-SIM7000G (1º Bach · Bizkaia)"
DEFAULT_CHANNEL = "COLLAR-BIZKAIA-01"
TOPIC_PREFIX = "collar-gps-bizkaia"

BROKERS = {
    "EMQX Público (WSS 8084)": {
        "host": "broker.emqx.io",
        "port": 8084,
        "path": "/mqtt",
        "tls": True,
    },
    "Mosquitto Público (WSS 8081)": {
        "host": "test.mosquitto.org",
        "port": 8081,
        "path": "/mqtt",
        "tls": True,
    },
}

LOCATION_PRESETS = {
    "M": {"name": "Monte Pagasarri (M)", "lat": 43.226500, "lon": -2.942800},
    "V": {"name": "Valle de Asua (V)", "lat": 43.289400, "lon": -2.921600},
    "U": {"name": "Colegio Bilbao (U)", "lat": 43.263012, "lon": -2.934985},
}

GPS_ENV_PROFILES = {
    "A": {
        "label": "A · Campo abierto",
        "sigma_m": 2.1,
        "corr": 0.78,
        "sats_range": (9, 13),
        "hdop_range": (0.85, 1.35),
    },
    "B": {
        "label": "B · Junto a edificios",
        "sigma_m": 5.4,
        "corr": 0.85,
        "sats_range": (5, 8),
        "hdop_range": (1.80, 3.30),
    },
    "C": {
        "label": "C · Bajo árboles",
        "sigma_m": 4.4,
        "corr": 0.82,
        "sats_range": (4, 8),
        "hdop_range": (1.90, 3.60),
    },
}

NET_PLACE_PROFILES = {
    "U": {
        "label": "U · Urbano (Colegio)",
        "csq_range": (20, 29),
        "loss_prob": 0.02,
        "delay_range": (1.0, 4.0),
        "networks": ["LTE-M", "LTE-M", "NB-IoT"],
    },
    "V": {
        "label": "V · Valle",
        "csq_range": (11, 19),
        "loss_prob": 0.12,
        "delay_range": (4.0, 14.0),
        "networks": ["LTE-M", "NB-IoT", "NB-IoT"],
    },
    "M": {
        "label": "M · Monte",
        "csq_range": (3, 12),
        "loss_prob": 0.30,
        "delay_range": (8.0, 32.0),
        "networks": ["NB-IoT", "LTE-M", "GPRS"],
    },
}

BATTERY_CAPACITY_AH = 3.0
BATTERY_NOMINAL_V = 3.7
BASE_POWER_W = 0.34
TX_ENERGY_J = 9.5


def get_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(here)


# ---------------------------------------------------------------------------
# Geometría geodésica y de recintos (Círculo y Polígono)
# ---------------------------------------------------------------------------
def haversine_m(lat1, lon1, lat2, lon2):
    """Fórmula exacta del dossier (Sección 5): distancia en metros entre coordenadas."""
    r = 6371000.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlon / 2.0) ** 2
    )
    return r * 2.0 * math.asin(min(1.0, math.sqrt(a)))


def xy_to_latlon(ref_lat, ref_lon, x_m, y_m):
    lat = ref_lat + (y_m / 110540.0)
    cos_lat = max(0.01, math.cos(math.radians(ref_lat)))
    lon = ref_lon + (x_m / (111320.0 * cos_lat))
    return lat, lon


def latlon_to_xy(ref_lat, ref_lon, lat, lon):
    x_m = (lon - ref_lon) * 111320.0 * math.cos(math.radians(ref_lat))
    y_m = (lat - ref_lat) * 110540.0
    return x_m, y_m


def point_to_segment_distance(px, py, ax, ay, bx, by):
    """Distancia euclídea mínima de un punto P a un segmento AB y proyección t en [0,1]."""
    dx = bx - ax
    dy = by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq < 1e-9:
        return math.hypot(px - ax, py - ay), 0.0
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_len_sq))
    proj_x = ax + t * dx
    proj_y = ay + t * dy
    return math.hypot(px - proj_x, py - proj_y), t


def point_in_polygon_xy(px, py, poly_xy):
    """Algoritmo ray-casting para comprobar si (px, py) está dentro del polígono."""
    inside = False
    n = len(poly_xy)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = poly_xy[i]
        xj, yj = poly_xy[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def normalize_enclosure(raw, fallback_name="Recinto"):
    """Normaliza un recinto (circle o polygon) con centroide y radio efectivo."""
    if not isinstance(raw, dict):
        return None
    enc_type = raw.get("type", "circle")
    name = str(raw.get("name") or fallback_name).strip()[:40]

    if enc_type == "polygon":
        verts = raw.get("vertices") or []
        clean_verts = []
        for v in verts:
            if isinstance(v, (list, tuple)) and len(v) >= 2:
                clean_verts.append([round(float(v[0]), 6), round(float(v[1]), 6)])
            elif isinstance(v, dict) and "lat" in v and "lon" in v:
                clean_verts.append([round(float(v["lat"]), 6), round(float(v["lon"]), 6)])
        if len(clean_verts) < 3:
            return None
        c_lat = sum(v[0] for v in clean_verts) / len(clean_verts)
        c_lon = sum(v[1] for v in clean_verts) / len(clean_verts)
        max_r = max(haversine_m(c_lat, c_lon, v[0], v[1]) for v in clean_verts)
        return {
            "name": name,
            "type": "polygon",
            "center_lat": round(c_lat, 6),
            "center_lon": round(c_lon, 6),
            "radius_m": round(max(10.0, max_r), 1),
            "vertices": clean_verts,
        }

    # Circle
    c_lat = float(raw.get("center_lat", raw.get("lat", 43.226500)))
    c_lon = float(raw.get("center_lon", raw.get("lon", -2.942800)))
    rad = max(10.0, min(1000.0, float(raw.get("radius_m", 50.0))))
    return {
        "name": name,
        "type": "circle",
        "center_lat": round(c_lat, 6),
        "center_lon": round(c_lon, 6),
        "radius_m": round(rad, 1),
        "vertices": [],
    }


def evaluate_enclosure(enclosure, lat, lon):
    """Devuelve (is_inside, dist_center_m, signed_dist_border_m)."""
    c_lat = enclosure["center_lat"]
    c_lon = enclosure["center_lon"]
    dist_center = haversine_m(c_lat, c_lon, lat, lon)

    if enclosure["type"] == "polygon" and len(enclosure.get("vertices", [])) >= 3:
        poly_xy = [latlon_to_xy(c_lat, c_lon, v[0], v[1]) for v in enclosure["vertices"]]
        px, py = latlon_to_xy(c_lat, c_lon, lat, lon)
        inside = point_in_polygon_xy(px, py, poly_xy)
        min_edge = float("inf")
        n = len(poly_xy)
        for i in range(n):
            ax, ay = poly_xy[i]
            bx, by = poly_xy[(i + 1) % n]
            d, _ = point_to_segment_distance(px, py, ax, ay, bx, by)
            if d < min_edge:
                min_edge = d
        signed_border = min_edge if inside else -min_edge
        return inside, dist_center, signed_border

    rad = enclosure["radius_m"]
    signed_border = rad - dist_center
    return signed_border >= 0.0, dist_center, signed_border


def percentile_inc(values, pct):
    if not values:
        return 0.0
    ordered = sorted(values)
    n = len(ordered)
    if n == 1:
        return ordered[0]
    rank = (pct / 100.0) * (n - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (rank - lo) * (ordered[hi] - ordered[lo])


def sanitize_channel(raw):
    clean = "".join(c for c in raw.strip().upper() if c.isalnum() or c in ("-", "_"))
    return clean or DEFAULT_CHANNEL


# ---------------------------------------------------------------------------
# Gestor de archivo de logs .txt
# ---------------------------------------------------------------------------
class TxtLogger:
    def __init__(self, filepath):
        self.filepath = filepath
        self.lock = threading.Lock()
        os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
        if not os.path.exists(filepath):
            with open(filepath, "w", encoding="utf-8") as f:
                f.write("=" * 78 + "\n")
                f.write("REGISTRO DE LOGS · COLLAR GPS CON SIM (LilyGO T-SIM7000G)\n")
                f.write("Proyecto 1º Bachillerato · Pastoreo preventivo de incendios (Bizkaia)\n")
                f.write("=" * 78 + "\n")

    def log(self, tag, message):
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{now}] [{tag:<8}] {message}"
        with self.lock:
            with open(self.filepath, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        return line


# ---------------------------------------------------------------------------
# Motor de simulación del Collar GPS + Recintos + Traslado Guiado + MQTT
# ---------------------------------------------------------------------------
class CollarEngine:
    def __init__(self, logger, on_log=None, on_state=None, on_mqtt_status=None):
        self.logger = logger
        self.on_log = on_log
        self.on_state = on_state
        self.on_mqtt_status = on_mqtt_status

        self.collar_id = "C1"
        self.channel = DEFAULT_CHANNEL
        self.broker_name = list(BROKERS.keys())[0]

        # Recinto activo inicial (Monte Pagasarri, Bilbao)
        preset = LOCATION_PRESETS["M"]
        self.active_enclosure = normalize_enclosure(
            {"name": "Monte Pagasarri", "type": "circle", "center_lat": preset["lat"], "center_lon": preset["lon"], "radius_m": 50.0}
        )
        self.warning_margin_m = 8.0

        # Estado de traslado guiado a un nuevo recinto
        self.transfer_active = False
        self.target_enclosure = None
        self.transfer_start_lat = preset["lat"]
        self.transfer_start_lon = preset["lon"]
        self.transfer_total_dist_m = 0.0
        self.transfer_dist_rem_m = 0.0
        self.transfer_progress_pct = 0.0
        self.transfer_corridor_half_w_m = 14.0
        self.transfer_speed_mps = 3.5
        self.transfer_guidance_msg = ""

        # Posición real de la oveja en coordenadas absolutas (lat/lon)
        self.true_lat = preset["lat"]
        self.true_lon = preset["lon"]
        self.heading_rad = random.uniform(0, 2 * math.pi)
        self.auto_graze = True
        self.sound_enabled = True

        # Ruido GPS autocorrelacionado (Experimento 1)
        self.gps_env = "A"
        self.noise_x = 0.0
        self.noise_y = 0.0
        self.meas_lat = self.true_lat
        self.meas_lon = self.true_lon
        self.sats = 10
        self.hdop = 1.1
        self.last_error_m = 0.0
        self.exp1_samples = []

        # Cobertura SIM (Experimento 2)
        self.net_place = "U"
        self.csq = 24
        self.network_type = "LTE-M"
        self.sms_seq = 0
        self.exp2_sent = 0
        self.exp2_ok = 0
        self.exp2_delays = []
        self.exp2_batch_running = False

        # Batería 18650 y consumo (Experimento 3)
        self.interval_s = 5
        self.battery_pct = 100.0
        self.energy_mwh_usb = 0.0
        self.elapsed_s = 0.0
        self.last_periodic_tx = time.time()

        # Estado valla y zumbador
        self.fence_state = "DENTRO"  # DENTRO, AVISO_BORDE, FUERA_VALLA, TRASLADO_GUIADO
        self.prev_fence_state = "DENTRO"
        self.dist_center_m = 0.0
        self.dist_border_m = 50.0
        self.buzzer_state = "SILENCIO"
        self.trail_latlon = []
        self.last_alarm_tx = 0.0

        # MQTT
        self.mqtt_client = None
        self.mqtt_connected = False
        self.running = False
        self._lock = threading.Lock()
        self._sim_thread = None

    @property
    def fence_lat(self):
        return self.active_enclosure["center_lat"]

    @property
    def fence_lon(self):
        return self.active_enclosure["center_lon"]

    @property
    def fence_radius_m(self):
        return self.active_enclosure["radius_m"]

    def emit_log(self, tag, msg):
        line = self.logger.log(tag, msg)
        if self.on_log:
            self.on_log(tag, line)

    # ---------------- MQTT sobre Internet (WSS) ----------------
    def connect_mqtt(self, channel=None, broker_name=None):
        if channel is not None:
            self.channel = sanitize_channel(channel)
        if broker_name is not None and broker_name in BROKERS:
            self.broker_name = broker_name

        self.disconnect_mqtt()
        cfg = BROKERS[self.broker_name]
        client_id = f"collar-pc-{self.channel}-{random.randint(1000, 9999)}"

        try:
            client = mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                client_id=client_id,
                transport="websockets",
            )
        except TypeError:
            client = mqtt.Client(client_id=client_id, transport="websockets")

        client.ws_set_options(path=cfg["path"])
        if cfg["tls"]:
            client.tls_set(cert_reqs=ssl.CERT_REQUIRED)

        client.on_connect = self._on_mqtt_connect
        client.on_disconnect = self._on_mqtt_disconnect
        client.on_message = self._on_mqtt_message

        self.mqtt_client = client
        self.emit_log(
            "NET",
            f"Conectando por Internet a wss://{cfg['host']}:{cfg['port']}{cfg['path']} | Canal: {self.channel}",
        )
        try:
            client.connect_async(cfg["host"], cfg["port"], keepalive=45)
            client.loop_start()
        except Exception as exc:
            self.emit_log("ERROR", f"No se pudo iniciar conexión MQTT: {exc}")
            if self.on_mqtt_status:
                self.on_mqtt_status(False, f"Error: {exc}")

    def disconnect_mqtt(self):
        if self.mqtt_client is not None:
            try:
                self.mqtt_client.loop_stop()
                self.mqtt_client.disconnect()
            except Exception:
                pass
            self.mqtt_client = None
        self.mqtt_connected = False

    def _on_mqtt_connect(self, client, userdata, flags, reason_code, properties=None):
        ok = (reason_code == 0) or (str(reason_code) == "Success")
        self.mqtt_connected = ok
        if ok:
            cmd_topic = f"{TOPIC_PREFIX}/{self.channel}/cmd"
            client.subscribe(cmd_topic, qos=1)
            self.emit_log("NET", f"CONECTADO a Internet · Suscrito a {cmd_topic}")
            if self.on_mqtt_status:
                self.on_mqtt_status(True, f"Conectado ({self.broker_name.split()[0]})")
            self.publish_telemetry()
        else:
            self.emit_log("ERROR", f"Conexión MQTT rechazada: {reason_code}")
            if self.on_mqtt_status:
                self.on_mqtt_status(False, f"Rechazado ({reason_code})")

    def _on_mqtt_disconnect(self, client, userdata, *args):
        self.mqtt_connected = False
        self.emit_log("NET", "Desconectado del broker MQTT (reintentando automáticamente...)")
        if self.on_mqtt_status:
            self.on_mqtt_status(False, "Desconectado")

    def _on_mqtt_message(self, client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except Exception as exc:
            self.emit_log("APP_CMD", f"Comando inválido recibido: {exc}")
            return

        cmd = payload.get("cmd", "")
        self.emit_log("APP_CMD", f"Comando recibido desde App del Pastor: {json.dumps(payload, ensure_ascii=False)}")

        with self._lock:
            if cmd == "ping":
                threading.Thread(
                    target=self.send_sms_packet,
                    kwargs={"reason": "SOLICITUD_PASTOR", "respect_delay": False},
                    daemon=True,
                ).start()
            elif cmd == "buzzer":
                self.buzzer_state = "TEST REMOTO (2400 Hz)"
                self._play_beep(2400, 350)
                self.emit_log("ZUMBADOR", "Pitido de prueba activado remotamente desde la App del Pastor")
            elif cmd == "set_fence":
                lat = float(payload.get("lat", self.fence_lat))
                lon = float(payload.get("lon", self.fence_lon))
                rad = max(10.0, min(1000.0, float(payload.get("radius_m", self.fence_radius_m))))
                self.active_enclosure = normalize_enclosure(
                    {"name": payload.get("name", "Recinto Circular"), "type": "circle", "center_lat": lat, "center_lon": lon, "radius_m": rad}
                )
                if "margin_m" in payload:
                    self.warning_margin_m = max(2.0, min(rad - 2.0, float(payload["margin_m"])))
                if payload.get("move_sheep", False):
                    self.true_lat = lat
                    self.true_lon = lon
                self.transfer_active = False
                self.target_enclosure = None
                self.emit_log(
                    "VALLA",
                    f"Valla actualizada desde móvil -> Centro ({lat:.6f}, {lon:.6f}), Radio={rad:.1f} m",
                )
            elif cmd == "set_enclosure":
                enc = normalize_enclosure(payload.get("enclosure", payload), fallback_name="Recinto Personalizado")
                if enc is not None:
                    self.active_enclosure = enc
                    self.transfer_active = False
                    self.target_enclosure = None
                    if payload.get("move_sheep", True):
                        self.true_lat = enc["center_lat"]
                        self.true_lon = enc["center_lon"]
                        self.trail_latlon.clear()
                    desc = (
                        f"Polígono ({len(enc['vertices'])} vértices)"
                        if enc["type"] == "polygon"
                        else f"Círculo (R={enc['radius_m']} m)"
                    )
                    self.emit_log(
                        "VALLA",
                        f"Nuevo recinto establecido desde App: '{enc['name']}' [{desc}] centro ({enc['center_lat']:.6f}, {enc['center_lon']:.6f})",
                    )
            elif cmd == "start_transfer":
                target = normalize_enclosure(payload.get("target_enclosure", payload), fallback_name="Nuevo Recinto")
                if target is not None:
                    self.target_enclosure = target
                    self.transfer_active = True
                    self.transfer_start_lat = self.true_lat
                    self.transfer_start_lon = self.true_lon
                    self.transfer_total_dist_m = max(
                        1.0, haversine_m(self.true_lat, self.true_lon, target["center_lat"], target["center_lon"])
                    )
                    self.transfer_dist_rem_m = self.transfer_total_dist_m
                    self.transfer_progress_pct = 0.0
                    self.transfer_corridor_half_w_m = max(8.0, min(40.0, float(payload.get("corridor_width_m", 14.0))))
                    self.transfer_speed_mps = max(1.0, min(15.0, float(payload.get("speed_mps", 4.0))))
                    self.transfer_guidance_msg = "Iniciando traslado guiado hacia el nuevo recinto..."
                    self.emit_log(
                        "TRASLADO",
                        f"Iniciado TRASLADO GUIADO -> '{target['name']}' ({target['center_lat']:.6f}, {target['center_lon']:.6f}) | Distancia={self.transfer_total_dist_m:.1f} m | Vel={self.transfer_speed_mps:.1f} m/s",
                    )
                    self._play_beep(1600, 220)
            elif cmd == "cancel_transfer":
                if self.transfer_active:
                    self.transfer_active = False
                    self.target_enclosure = None
                    self.transfer_guidance_msg = "Traslado cancelado por el pastor"
                    self.emit_log("TRASLADO", "Traslado guiado cancelado desde la App del Pastor")
            elif cmd == "set_interval":
                iv = int(payload.get("interval_s", 60))
                if iv in (5, 60, 300, 900):
                    self.interval_s = iv
                    self.emit_log("EXP3", f"Intervalo de envío cambiado desde móvil a {iv} s")
            elif cmd == "set_env":
                ge = payload.get("gps_env")
                np_ = payload.get("net_place")
                if ge in GPS_ENV_PROFILES:
                    self.gps_env = ge
                if np_ in NET_PLACE_PROFILES:
                    self.net_place = np_
                self.emit_log("APP_CMD", f"Entorno actualizado -> GPS={self.gps_env}, Red={self.net_place}")
            elif cmd == "force_escape":
                self.transfer_active = False
                self.target_enclosure = None
                self.true_lat, self.true_lon = xy_to_latlon(
                    self.fence_lat, self.fence_lon, self.fence_radius_m + 14.0, 6.0
                )
                self.emit_log("VALLA", "Simulación de fuga activada desde App del Pastor")
            elif cmd == "center_sheep":
                self.transfer_active = False
                self.target_enclosure = None
                self.true_lat = self.fence_lat
                self.true_lon = self.fence_lon
                self.emit_log("VALLA", "Oveja devuelta al centro de la valla desde App del Pastor")

        self.publish_telemetry()

    # ---------------- Cálculo eléctrico (Experimento 3) ----------------
    def get_power_metrics(self):
        eff_interval = max(5.0, float(self.interval_s))
        p_tx_avg = TX_ENERGY_J / eff_interval
        p_media_w = BASE_POWER_W + p_tx_avg
        p_usb_w = p_media_w * 1.10
        bat_wh = BATTERY_CAPACITY_AH * BATTERY_NOMINAL_V
        autonomy_h = bat_wh / p_media_w
        voltage_v = 3.25 + (self.battery_pct / 100.0) * 0.92
        return {
            "p_media_w": round(p_media_w, 3),
            "p_usb_w": round(p_usb_w, 3),
            "autonomy_h": round(autonomy_h, 1),
            "voltage_v": round(voltage_v, 2),
            "current_ma": round((p_media_w / max(3.0, voltage_v)) * 1000.0, 1),
            "energy_mwh_usb": round(self.energy_mwh_usb, 2),
        }

    def get_exp1_stats(self):
        errs = [s["error_m"] for s in self.exp1_samples]
        if not errs:
            return {"count": 0, "p50": 0.0, "p95": 0.0, "mean": 0.0}
        return {
            "count": len(errs),
            "p50": round(percentile_inc(errs, 50), 2),
            "p95": round(percentile_inc(errs, 95), 2),
            "mean": round(sum(errs) / len(errs), 2),
        }

    # ---------------- Bucle principal (1 Hz) ----------------
    def start(self):
        if self.running:
            return
        self.running = True
        self.emit_log("BOOT", "Iniciando LilyGO T-SIM7000G (ESP32 + SIM7000G + GNSS + Zumbador pasivo)")
        self.emit_log(
            "BOOT",
            f"Recinto inicial: '{self.active_enclosure['name']}' ({self.fence_lat:.6f}, {self.fence_lon:.6f}) | Radio={self.fence_radius_m:.0f} m",
        )
        self.connect_mqtt()
        self._sim_thread = threading.Thread(target=self._loop, daemon=True)
        self._sim_thread.start()

    def stop(self):
        self.running = False
        self.disconnect_mqtt()
        self.emit_log("BOOT", "Simulador detenido correctamente.")

    def _loop(self):
        tick_count = 0
        while self.running:
            t0 = time.time()
            self.step_simulation(dt=1.0, tick_count=tick_count)
            tick_count += 1
            sleep_for = max(0.05, 1.0 - (time.time() - t0))
            time.sleep(sleep_for)

    def _play_beep(self, freq, dur_ms):
        if not self.sound_enabled or winsound is None:
            return
        def _run():
            try:
                winsound.Beep(int(freq), int(dur_ms))
            except Exception:
                pass
        threading.Thread(target=_run, daemon=True).start()

    def step_simulation(self, dt=1.0, tick_count=0):
        transfer_completed_now = False
        guidance_beep_now = False
        completed_target_name = ""

        with self._lock:
            # 1. Movimiento de la oveja: TRASLADO GUIADO o PASTOREO NORMAL
            if self.transfer_active and self.target_enclosure is not None:
                tgt = self.target_enclosure
                t_lat = tgt["center_lat"]
                t_lon = tgt["center_lon"]

                # Coordenadas locales relativas al punto de inicio del traslado
                sx, sy = 0.0, 0.0
                tx, ty = latlon_to_xy(self.transfer_start_lat, self.transfer_start_lon, t_lat, t_lon)
                cx, cy = latlon_to_xy(self.transfer_start_lat, self.transfer_start_lon, self.true_lat, self.true_lon)

                dist_to_target = math.hypot(tx - cx, ty - cy)
                perp_dist, _ = point_to_segment_distance(cx, cy, sx, sy, tx, ty)

                # Comprobar llegada dentro del nuevo recinto (con margen de al menos 3m o cerca del centro)
                in_target, _, target_border = evaluate_enclosure(tgt, self.true_lat, self.true_lon)
                if (in_target and target_border >= 3.0) or dist_to_target <= 4.0:
                    self.active_enclosure = tgt
                    self.target_enclosure = None
                    self.transfer_active = False
                    self.transfer_dist_rem_m = 0.0
                    self.transfer_progress_pct = 100.0
                    self.transfer_guidance_msg = f"¡Traslado completado! Rebaño dentro de '{tgt['name']}'"
                    completed_target_name = tgt["name"]
                    transfer_completed_now = True
                else:
                    # Dirección hacia el centro del nuevo recinto + ligera deriva natural del rebaño
                    desired_angle = math.atan2(ty - cy, tx - cx)
                    lateral_jitter = random.gauss(0.0, 0.28)
                    if perp_dist > self.transfer_corridor_half_w_m * 0.55:
                        # El zumbador pasivo guía a la oveja de vuelta al eje del corredor virtual
                        guidance_beep_now = True
                        self.buzzer_state = "PITIDO GUÍA · CORREGIR RUMBO (1700 Hz)"
                        self.transfer_guidance_msg = (
                            f"🔊 Pitido guía acústico (desvío {perp_dist:.1f} m) -> corrigiendo rumbo hacia '{tgt['name']}'"
                        )
                        steer_angle = desired_angle
                    else:
                        self.buzzer_state = "GUÍA ACTIVA (EN CORREDOR)"
                        self.transfer_guidance_msg = (
                            f"Guiando por corredor virtual hacia '{tgt['name']}' (faltan {dist_to_target:.0f} m)"
                        )
                        steer_angle = desired_angle + lateral_jitter

                    step_m = min(dist_to_target, self.transfer_speed_mps * dt)
                    nx = cx + math.cos(steer_angle) * step_m
                    ny = cy + math.sin(steer_angle) * step_m
                    self.true_lat, self.true_lon = xy_to_latlon(self.transfer_start_lat, self.transfer_start_lon, nx, ny)
                    self.transfer_dist_rem_m = round(
                        haversine_m(self.true_lat, self.true_lon, t_lat, t_lon), 1
                    )
                    self.transfer_progress_pct = round(
                        max(0.0, min(99.0, (1.0 - self.transfer_dist_rem_m / max(1.0, self.transfer_total_dist_m)) * 100.0)),
                        1,
                    )
            elif self.auto_graze:
                self.heading_rad += random.gauss(0.0, 0.35)
                speed_mps = random.uniform(0.4, 1.7)
                in_enc, _, true_border = evaluate_enclosure(self.active_enclosure, self.true_lat, self.true_lon)
                if (not in_enc or true_border < self.warning_margin_m) and random.random() < 0.76:
                    # Gira hacia el centroide del recinto al oír el zumbador
                    rx, ry = latlon_to_xy(self.fence_lat, self.fence_lon, self.true_lat, self.true_lon)
                    self.heading_rad = math.atan2(-ry, -rx) + random.gauss(0.0, 0.35)
                rx, ry = latlon_to_xy(self.fence_lat, self.fence_lon, self.true_lat, self.true_lon)
                nx = rx + math.cos(self.heading_rad) * speed_mps * dt
                ny = ry + math.sin(self.heading_rad) * speed_mps * dt
                max_r = max(90.0, self.fence_radius_m * 2.1)
                d_lim = math.hypot(nx, ny)
                if d_lim > max_r:
                    nx *= max_r / d_lim
                    ny *= max_r / d_lim
                self.true_lat, self.true_lon = xy_to_latlon(self.fence_lat, self.fence_lon, nx, ny)

            # 2. Simulación receptor GNSS (Experimento 1)
            prof_gps = GPS_ENV_PROFILES[self.gps_env]
            c = prof_gps["corr"]
            s_innov = prof_gps["sigma_m"] * math.sqrt(max(0.01, 1.0 - c * c))
            self.noise_x = c * self.noise_x + random.gauss(0.0, s_innov)
            self.noise_y = c * self.noise_y + random.gauss(0.0, s_innov)

            self.meas_lat, self.meas_lon = xy_to_latlon(self.true_lat, self.true_lon, self.noise_x, self.noise_y)
            self.last_error_m = haversine_m(self.true_lat, self.true_lon, self.meas_lat, self.meas_lon)
            self.sats = random.randint(*prof_gps["sats_range"])
            self.hdop = round(random.uniform(*prof_gps["hdop_range"]), 2)

            mx, my = latlon_to_xy(self.fence_lat, self.fence_lon, self.meas_lat, self.meas_lon)
            self.exp1_samples.append(
                {
                    "time": datetime.datetime.now().strftime("%H:%M:%S"),
                    "env": self.gps_env,
                    "lat": self.meas_lat,
                    "lon": self.meas_lon,
                    "x": mx,
                    "y": my,
                    "error_m": self.last_error_m,
                    "sats": self.sats,
                    "hdop": self.hdop,
                }
            )
            if len(self.exp1_samples) > 1800:
                self.exp1_samples.pop(0)

            self.trail_latlon.append((self.meas_lat, self.meas_lon))
            if len(self.trail_latlon) > 120:
                self.trail_latlon.pop(0)

            # 3. Evaluación Valla Virtual (Círculo o Polígono) o estado de Traslado Guiado
            inside, self.dist_center_m, self.dist_border_m = evaluate_enclosure(
                self.active_enclosure, self.meas_lat, self.meas_lon
            )
            self.prev_fence_state = self.fence_state
            if self.transfer_active:
                self.fence_state = "TRASLADO_GUIADO"
            else:
                if not inside:
                    self.fence_state = "FUERA_VALLA"
                    self.buzzer_state = "ALARMA CONTINUA (2800 Hz)"
                elif self.dist_border_m < self.warning_margin_m:
                    self.fence_state = "AVISO_BORDE"
                    self.buzzer_state = "PITIDO AVISO (2000 Hz)"
                else:
                    self.fence_state = "DENTRO"
                    self.buzzer_state = "SILENCIO"

            # 4. Señal móvil (Experimento 2)
            prof_net = NET_PLACE_PROFILES[self.net_place]
            if random.random() < (0.08 if self.net_place == "M" else 0.01):
                self.csq = 99
                self.network_type = "Sin red"
            else:
                self.csq = random.randint(*prof_net["csq_range"])
                self.network_type = random.choice(prof_net["networks"])

            # 5. Consumo eléctrico (Experimento 3)
            pm = self.get_power_metrics()
            self.elapsed_s += dt
            self.energy_mwh_usb += (pm["p_usb_w"] * 1000.0) * (dt / 3600.0)
            bat_wh = BATTERY_CAPACITY_AH * BATTERY_NOMINAL_V
            drain_pct = ((pm["p_media_w"] * (dt / 3600.0)) / bat_wh) * 100.0
            self.battery_pct = max(0.0, self.battery_pct - drain_pct)

            state_changed = self.fence_state != self.prev_fence_state
            now_ts = time.time()
            should_periodic_sms = (now_ts - self.last_periodic_tx) >= self.interval_s
            should_alarm_sms = (
                self.fence_state == "FUERA_VALLA"
                and (state_changed or (now_ts - self.last_alarm_tx) >= 12.0)
            )
            if should_periodic_sms:
                self.last_periodic_tx = now_ts
            if should_alarm_sms:
                self.last_alarm_tx = now_ts

            snapshot = self.get_snapshot()

        # Acciones fuera del lock
        if transfer_completed_now:
            self._play_beep(1200, 180)
            self.emit_log(
                "TRASLADO",
                f"¡TRASLADO COMPLETADO! La oveja ha entrado en '{completed_target_name}'. Recinto activado como valla virtual.",
            )
            threading.Thread(
                target=self.send_sms_packet,
                kwargs={"reason": "TRASLADO_COMPLETADO", "respect_delay": False},
                daemon=True,
            ).start()
        elif guidance_beep_now:
            self._play_beep(1700, 120)
            self.emit_log("ZUMBADOR", snapshot["transfer"]["guidance_msg"])
        elif snapshot["fence_state"] == "AVISO_BORDE" and tick_count % 2 == 0:
            self._play_beep(2000, 140)
        elif snapshot["fence_state"] == "FUERA_VALLA":
            self._play_beep(2800, 260)

        if state_changed and not transfer_completed_now:
            if snapshot["fence_state"] == "FUERA_VALLA":
                self.emit_log(
                    "VALLA",
                    f"¡ALARMA! Oveja FUERA de '{snapshot['enclosure']['name']}' (+{abs(snapshot['dist_border_m']):.1f} m)",
                )
            elif snapshot["fence_state"] == "AVISO_BORDE":
                self.emit_log(
                    "ZUMBADOR",
                    f"Aviso acústico: oveja a {snapshot['dist_border_m']:.1f} m del borde",
                )
            elif snapshot["fence_state"] == "DENTRO":
                self.emit_log("VALLA", f"Oveja DENTRO de '{snapshot['enclosure']['name']}' · Zumbador en silencio")

        if tick_count % 5 == 0:
            self.emit_log(
                "GPS",
                f"Entorno={snapshot['gps_env']} | Lat={snapshot['meas_lat']:.6f}, Lon={snapshot['meas_lon']:.6f} | Sats={snapshot['sats']} | HDOP={snapshot['hdop']:.2f} | Err={snapshot['last_error_m']:.2f}m | Estado={snapshot['fence_state']}",
            )

        if should_alarm_sms:
            threading.Thread(
                target=self.send_sms_packet,
                kwargs={"reason": "ALARMA_VALLA", "respect_delay": False},
                daemon=True,
            ).start()
        elif should_periodic_sms:
            threading.Thread(
                target=self.send_sms_packet,
                kwargs={"reason": "PERIODICO", "respect_delay": True},
                daemon=True,
            ).start()

        self.publish_telemetry(snapshot)
        if self.on_state:
            self.on_state(snapshot)

    def get_snapshot(self):
        pm = self.get_power_metrics()
        e1 = self.get_exp1_stats()
        e2_pct = round((self.exp2_ok / self.exp2_sent) * 100.0, 1) if self.exp2_sent else 100.0
        e2_med = round(percentile_inc(self.exp2_delays, 50), 1) if self.exp2_delays else 0.0
        tx, ty = latlon_to_xy(self.fence_lat, self.fence_lon, self.true_lat, self.true_lon)
        mx, my = latlon_to_xy(self.fence_lat, self.fence_lon, self.meas_lat, self.meas_lon)
        return {
            "collar_id": self.collar_id,
            "channel": self.channel,
            "ts": datetime.datetime.now().strftime("%H:%M:%S"),
            "epoch_ms": int(time.time() * 1000),
            "fence_lat": self.fence_lat,
            "fence_lon": self.fence_lon,
            "fence_radius_m": self.fence_radius_m,
            "warning_margin_m": self.warning_margin_m,
            "enclosure": dict(self.active_enclosure),
            "transfer": {
                "active": self.transfer_active,
                "target_enclosure": dict(self.target_enclosure) if self.target_enclosure else None,
                "start_lat": round(self.transfer_start_lat, 6),
                "start_lon": round(self.transfer_start_lon, 6),
                "total_dist_m": round(self.transfer_total_dist_m, 1),
                "dist_rem_m": round(self.transfer_dist_rem_m, 1),
                "progress_pct": round(self.transfer_progress_pct, 1),
                "corridor_width_m": self.transfer_corridor_half_w_m,
                "guidance_msg": self.transfer_guidance_msg,
            },
            "true_lat": round(self.true_lat, 6),
            "true_lon": round(self.true_lon, 6),
            "true_x": tx,
            "true_y": ty,
            "meas_lat": round(self.meas_lat, 6),
            "meas_lon": round(self.meas_lon, 6),
            "meas_x": mx,
            "meas_y": my,
            "dist_center_m": round(self.dist_center_m, 2),
            "dist_border_m": round(self.dist_border_m, 2),
            "fence_state": self.fence_state,
            "buzzer_state": self.buzzer_state,
            "gps_env": self.gps_env,
            "sats": self.sats,
            "hdop": self.hdop,
            "last_error_m": round(self.last_error_m, 2),
            "exp1": e1,
            "net_place": self.net_place,
            "csq": self.csq,
            "network_type": self.network_type,
            "exp2_sent": self.exp2_sent,
            "exp2_ok": self.exp2_ok,
            "exp2_pct": e2_pct,
            "exp2_med_delay_s": e2_med,
            "interval_s": self.interval_s,
            "battery_pct": round(self.battery_pct, 2),
            "power": pm,
            "trail_latlon": list(self.trail_latlon[-80:]),
            "exp1_xy": [(s["x"], s["y"]) for s in self.exp1_samples[-120:]],
        }

    def publish_telemetry(self, snapshot=None):
        if not self.mqtt_connected or self.mqtt_client is None:
            return
        if snapshot is None:
            with self._lock:
                snapshot = self.get_snapshot()
        payload = {k: v for k, v in snapshot.items() if k not in ("trail_latlon", "exp1_xy")}
        topic = f"{TOPIC_PREFIX}/{self.channel}/telemetry"
        try:
            self.mqtt_client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=0, retain=True)
        except Exception:
            pass

    def send_sms_packet(self, reason="PERIODICO", respect_delay=True, fast_demo_scale=1.0):
        with self._lock:
            self.sms_seq += 1
            seq = self.sms_seq
            place = self.net_place
            prof = NET_PLACE_PROFILES[place]
            csq = self.csq
            net_type = self.network_type
            lat = self.meas_lat
            lon = self.meas_lon
            fence_state = self.fence_state
            dist_border = round(self.dist_border_m, 1)
            sent_time_str = datetime.datetime.now().strftime("%H:%M:%S")
            sent_epoch_ms = int(time.time() * 1000)
            self.exp2_sent += 1

        sms_text = f"{self.collar_id};{seq};{sent_time_str};{lat:.6f};{lon:.6f};CSQ={csq}"

        always_deliver = reason in ("SOLICITUD_PASTOR", "TRASLADO_COMPLETADO")
        lost = (not always_deliver) and ((csq == 99) or (random.random() < prof["loss_prob"]))
        sim_delay_s = round(random.uniform(*prof["delay_range"]), 1)

        if lost:
            self.emit_log(
                "SMS_TX",
                f"FALLO envío ({place}/{net_type}) -> {sms_text} | Motivo={reason} (sin cobertura/pérdida)",
            )
            return False

        self.emit_log(
            "SMS_TX",
            f"ENVIADO ({place}/{net_type}, retraso ~{sim_delay_s}s) -> {sms_text} | Motivo={reason}",
        )

        if respect_delay:
            wait_s = min(6.0, sim_delay_s * fast_demo_scale)
            time.sleep(wait_s)

        with self._lock:
            self.exp2_ok += 1
            self.exp2_delays.append(sim_delay_s)

        packet = {
            "collar_id": self.collar_id,
            "seq": seq,
            "sms_text": sms_text,
            "sent_time": sent_time_str,
            "sent_epoch_ms": sent_epoch_ms,
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "csq": csq,
            "network_type": net_type,
            "place": place,
            "reason": reason,
            "fence_state": fence_state,
            "dist_border_m": dist_border,
            "simulated_delay_s": sim_delay_s,
            "maps_url": f"https://maps.google.com/?q={lat:.6f},{lon:.6f}",
        }

        if self.mqtt_connected and self.mqtt_client is not None:
            topic = f"{TOPIC_PREFIX}/{self.channel}/sms"
            try:
                self.mqtt_client.publish(topic, json.dumps(packet, ensure_ascii=False), qos=1)
            except Exception as exc:
                self.emit_log("ERROR", f"Error publicando SMS por MQTT: {exc}")
        return True

    def run_exp2_batch(self, count=20):
        if self.exp2_batch_running:
            return
        self.exp2_batch_running = True

        def _worker():
            place = self.net_place
            self.emit_log("EXP2", f"=== Iniciando lote Experimento 2 ({count} SMS) en lugar {place} ===")
            ok_before = self.exp2_ok
            sent_before = self.exp2_sent
            for i in range(1, count + 1):
                if not self.running:
                    break
                self.send_sms_packet(reason=f"EXP2_{place}_{i}/{count}", respect_delay=True, fast_demo_scale=0.06)
                time.sleep(0.35)
            sent_n = self.exp2_sent - sent_before
            ok_n = self.exp2_ok - ok_before
            pct = (ok_n / sent_n * 100.0) if sent_n else 0.0
            self.emit_log("EXP2", f"=== Fin lote Experimento 2 ({place}): {ok_n}/{sent_n} recibidos ({pct:.1f}%) ===")
            self.exp2_batch_running = False

        threading.Thread(target=_worker, daemon=True).start()


# ---------------------------------------------------------------------------
# Interfaz Gráfica de Escritorio (Tkinter) para el .exe de Windows
# ---------------------------------------------------------------------------
class CollarSimulatorApp:
    BG = "#0f172a"
    PANEL = "#1e293b"
    CARD = "#263449"
    TEXT = "#f8fafc"
    MUTED = "#94a3b8"
    GREEN = "#22c55e"
    AMBER = "#f59e0b"
    RED = "#ef4444"
    CYAN = "#38bdf8"

    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1340x820")
        self.root.minsize(1160, 720)
        self.root.configure(bg=self.BG)

        self.base_dir = get_base_dir()
        self.log_path = os.path.join(self.base_dir, "collar_gps_logs.txt")
        self.logger = TxtLogger(self.log_path)

        # Vista radar (auto-encuadre para soportar polígonos y traslados largos)
        self._view_ref_lat = LOCATION_PRESETS["M"]["lat"]
        self._view_ref_lon = LOCATION_PRESETS["M"]["lon"]
        self._view_scale = 2.0

        self.engine = CollarEngine(
            logger=self.logger,
            on_log=self._schedule_log,
            on_state=self._schedule_state,
            on_mqtt_status=self._schedule_mqtt_status,
        )

        self._setup_styles()
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.engine.start()

    def _setup_styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TFrame", background=self.BG)
        style.configure("TLabel", background=self.PANEL, foreground=self.TEXT, font=("Segoe UI", 9))

    def _build_ui(self):
        header = tk.Frame(self.root, bg="#0b1220", pady=8, padx=12)
        header.pack(fill="x")

        tk.Label(
            header,
            text="🐑 COLLAR GPS CON SIM · SIMULADOR LILYGO T-SIM7000G",
            bg="#0b1220",
            fg=self.TEXT,
            font=("Segoe UI", 13, "bold"),
        ).pack(side="left")

        conn_frame = tk.Frame(header, bg="#0b1220")
        conn_frame.pack(side="right")

        tk.Label(conn_frame, text="Canal Internet:", bg="#0b1220", fg=self.MUTED, font=("Segoe UI", 9)).pack(
            side="left", padx=(0, 4)
        )
        self.channel_var = tk.StringVar(value=DEFAULT_CHANNEL)
        tk.Entry(
            conn_frame,
            textvariable=self.channel_var,
            width=20,
            bg="#1e293b",
            fg=self.CYAN,
            insertbackground=self.TEXT,
            relief="flat",
            font=("Consolas", 10, "bold"),
        ).pack(side="left", padx=(0, 8), ipady=3)

        self.broker_var = tk.StringVar(value=list(BROKERS.keys())[0])
        ttk.Combobox(
            conn_frame, textvariable=self.broker_var, values=list(BROKERS.keys()), state="readonly", width=26
        ).pack(side="left", padx=(0, 6))

        tk.Button(
            conn_frame,
            text="Reconectar",
            bg="#0284c7",
            fg="white",
            relief="flat",
            padx=10,
            pady=3,
            font=("Segoe UI", 9, "bold"),
            command=self._reconnect_mqtt,
        ).pack(side="left", padx=(0, 10))

        self.mqtt_pill = tk.Label(
            conn_frame, text="● Conectando...", bg="#334155", fg=self.AMBER, font=("Segoe UI", 9, "bold"), padx=10, pady=3
        )
        self.mqtt_pill.pack(side="left")

        body = tk.Frame(self.root, bg=self.BG, padx=10, pady=8)
        body.pack(fill="both", expand=True)
        body.grid_columnconfigure(0, weight=4)
        body.grid_columnconfigure(1, weight=3)
        body.grid_columnconfigure(2, weight=4)
        body.grid_rowconfigure(0, weight=1)

        # ========= COLUMNA 0: RADAR VALLA VIRTUAL + TRASLADO =========
        left = tk.Frame(body, bg=self.PANEL, padx=10, pady=10)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

        tk.Label(
            left,
            text="MAPA TÁCTICO · RECINTO Y TRASLADO GUIADO (Clic para mover oveja)",
            bg=self.PANEL,
            fg=self.CYAN,
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        self.canvas = tk.Canvas(
            left, width=440, height=420, bg="#0b1324", highlightthickness=1, highlightbackground="#334155"
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", self._on_canvas_drag)
        self.canvas.bind("<B1-Motion>", self._on_canvas_drag)

        self.status_banner = tk.Label(
            left, text="✔ DENTRO DEL RECINTO VIRTUAL", bg="#14532d", fg="#bbf7d0", font=("Segoe UI", 10, "bold"), pady=7
        )
        self.status_banner.pack(fill="x", pady=(8, 6))

        ctrl_row1 = tk.Frame(left, bg=self.PANEL)
        ctrl_row1.pack(fill="x", pady=2)
        for text, dx, dy in [("↑ N", 0, 8), ("↓ S", 0, -8), ("← O", -8, 0), ("→ E", 8, 0)]:
            tk.Button(
                ctrl_row1,
                text=text,
                width=5,
                bg=self.CARD,
                fg=self.TEXT,
                relief="flat",
                command=lambda x=dx, y=dy: self._nudge_sheep(x, y),
            ).pack(side="left", padx=2)
        tk.Button(
            ctrl_row1, text="Centrar", bg="#334155", fg=self.TEXT, relief="flat", padx=8, command=self._center_sheep
        ).pack(side="left", padx=4)
        tk.Button(
            ctrl_row1,
            text="⚠ Simular Fuga",
            bg="#b91c1c",
            fg="white",
            relief="flat",
            padx=8,
            font=("Segoe UI", 9, "bold"),
            command=self._force_escape,
        ).pack(side="right")

        ctrl_row2 = tk.Frame(left, bg=self.PANEL)
        ctrl_row2.pack(fill="x", pady=(6, 2))
        self.auto_graze_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            ctrl_row2,
            text="Pastoreo automático",
            variable=self.auto_graze_var,
            bg=self.PANEL,
            fg=self.TEXT,
            selectcolor=self.BG,
            activebackground=self.PANEL,
            command=self._toggle_auto_graze,
        ).pack(side="left")

        self.sound_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            ctrl_row2,
            text="Sonido zumbador (PC)",
            variable=self.sound_var,
            bg=self.PANEL,
            fg=self.TEXT,
            selectcolor=self.BG,
            activebackground=self.PANEL,
            command=self._toggle_sound,
        ).pack(side="left", padx=12)

        preset_row = tk.Frame(left, bg=self.PANEL)
        preset_row.pack(fill="x", pady=(6, 0))
        tk.Label(preset_row, text="Zona Bizkaia:", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 8)).pack(side="left")
        for key in ("M", "V", "U"):
            tk.Button(
                preset_row,
                text=LOCATION_PRESETS[key]["name"],
                bg=self.CARD,
                fg=self.CYAN,
                relief="flat",
                font=("Segoe UI", 8),
                padx=6,
                command=lambda k=key: self._apply_location_preset(k),
            ).pack(side="left", padx=3)

        # ========= COLUMNA 1: HARDWARE Y EXPERIMENTOS 1, 2, 3 =========
        mid = tk.Frame(body, bg=self.PANEL, padx=10, pady=10)
        mid.grid(row=0, column=1, sticky="nsew", padx=(0, 8))

        self._section_title(mid, "1. RECINTO VIRTUAL Y TRASLADO")
        self.lbl_enclosure = tk.Label(mid, text="Recinto: Monte Pagasarri (Círculo)", bg=self.PANEL, fg=self.CYAN, font=("Segoe UI", 9, "bold"))
        self.lbl_enclosure.pack(anchor="w")
        self.lbl_coords = tk.Label(mid, text="GPS: --  --", bg=self.PANEL, fg=self.TEXT, font=("Consolas", 9))
        self.lbl_coords.pack(anchor="w")
        self.lbl_dist = tk.Label(mid, text="Centro: -- m | Borde: -- m", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 9))
        self.lbl_dist.pack(anchor="w")
        self.lbl_buzzer = tk.Label(mid, text="Zumbador: SILENCIO", bg=self.PANEL, fg=self.GREEN, font=("Segoe UI", 9, "bold"))
        self.lbl_buzzer.pack(anchor="w", pady=(0, 4))

        rad_frame = tk.Frame(mid, bg=self.PANEL)
        rad_frame.pack(fill="x")
        tk.Label(rad_frame, text="Radio (círculo):", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 8)).pack(side="left")
        self.radius_var = tk.DoubleVar(value=50.0)
        tk.Scale(
            rad_frame,
            from_=15,
            to=250,
            orient="horizontal",
            variable=self.radius_var,
            bg=self.PANEL,
            fg=self.TEXT,
            highlightthickness=0,
            troughcolor=self.BG,
            command=self._on_radius_change,
        ).pack(side="right", fill="x", expand=True, padx=(8, 0))

        self._section_title(mid, "2. EXPERIMENTO 1 · PRECISIÓN GPS (H1)")
        self.gps_env_var = tk.StringVar(value="A")
        env_row = tk.Frame(mid, bg=self.PANEL)
        env_row.pack(fill="x", pady=2)
        for k, prof in GPS_ENV_PROFILES.items():
            tk.Radiobutton(
                env_row,
                text=f"{k}: {prof['label'].split('· ')[1]}",
                value=k,
                variable=self.gps_env_var,
                bg=self.PANEL,
                fg=self.TEXT,
                selectcolor=self.BG,
                activebackground=self.PANEL,
                font=("Segoe UI", 8),
                command=self._on_gps_env_change,
            ).pack(anchor="w")

        self.lbl_exp1 = tk.Label(
            mid, text="Sats: -- | HDOP: -- | P50: -- m | P95: -- m", bg=self.CARD, fg=self.CYAN, font=("Consolas", 9), pady=4, padx=6, anchor="w"
        )
        self.lbl_exp1.pack(fill="x", pady=4)

        e1_btns = tk.Frame(mid, bg=self.PANEL)
        e1_btns.pack(fill="x")
        tk.Button(e1_btns, text="Reiniciar Exp.1", bg=self.CARD, fg=self.TEXT, relief="flat", font=("Segoe UI", 8), command=self._reset_exp1).pack(
            side="left", padx=(0, 4)
        )
        tk.Button(e1_btns, text="Exportar CSV Exp.1", bg="#0369a1", fg="white", relief="flat", font=("Segoe UI", 8), command=self._export_exp1_csv).pack(
            side="left"
        )

        self._section_title(mid, "3. EXPERIMENTO 2 · COBERTURA SIM (H2)")
        self.net_place_var = tk.StringVar(value="U")
        net_row = tk.Frame(mid, bg=self.PANEL)
        net_row.pack(fill="x")
        for k in ("U", "V", "M"):
            tk.Radiobutton(
                net_row,
                text=NET_PLACE_PROFILES[k]["label"],
                value=k,
                variable=self.net_place_var,
                bg=self.PANEL,
                fg=self.TEXT,
                selectcolor=self.BG,
                activebackground=self.PANEL,
                font=("Segoe UI", 8),
                command=self._on_net_place_change,
            ).pack(anchor="w")

        self.lbl_exp2 = tk.Label(
            mid, text="Red: LTE-M | CSQ: --/31 | Recibidos: 100%", bg=self.CARD, fg=self.AMBER, font=("Consolas", 9), pady=4, padx=6, anchor="w"
        )
        self.lbl_exp2.pack(fill="x", pady=4)

        e2_btns = tk.Frame(mid, bg=self.PANEL)
        e2_btns.pack(fill="x")
        tk.Button(
            e2_btns,
            text="Enviar SMS ahora",
            bg="#15803d",
            fg="white",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            command=lambda: threading.Thread(
                target=self.engine.send_sms_packet, kwargs={"reason": "MANUAL", "respect_delay": False}, daemon=True
            ).start(),
        ).pack(side="left", padx=(0, 4))
        tk.Button(
            e2_btns,
            text="Lote 20 SMS (Exp.2)",
            bg="#d97706",
            fg="white",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            command=lambda: self.engine.run_exp2_batch(20),
        ).pack(side="left")

        self._section_title(mid, "4. EXPERIMENTO 3 · BATERÍA 18650 (H3)")
        iv_row = tk.Frame(mid, bg=self.PANEL)
        iv_row.pack(fill="x")
        self.interval_var = tk.IntVar(value=5)
        for lbl, sec in [("Demo 5s", 5), ("1 min", 60), ("5 min", 300), ("15 min", 900)]:
            tk.Radiobutton(
                iv_row,
                text=lbl,
                value=sec,
                variable=self.interval_var,
                bg=self.PANEL,
                fg=self.TEXT,
                selectcolor=self.BG,
                activebackground=self.PANEL,
                font=("Segoe UI", 8),
                command=self._on_interval_change,
            ).pack(side="left", padx=2)

        self.lbl_exp3 = tk.Label(
            mid, text="Bat: 100% (4.17V) | P_med: -- W | Autonomía: -- h", bg=self.CARD, fg=self.GREEN, font=("Consolas", 9), pady=4, padx=6, anchor="w"
        )
        self.lbl_exp3.pack(fill="x", pady=4)
        tk.Button(mid, text="🔋 Recargar batería 18650 al 100%", bg=self.CARD, fg=self.TEXT, relief="flat", font=("Segoe UI", 8), command=self._recharge_battery).pack(
            anchor="w"
        )

        # ========= COLUMNA 2: MONITOR SERIE Y LOGS .TXT =========
        right = tk.Frame(body, bg=self.PANEL, padx=10, pady=10)
        right.grid(row=0, column=2, sticky="nsew")

        tk.Label(right, text="MONITOR SERIE ESP32 Y LOGS EN TIEMPO REAL (.txt)", bg=self.PANEL, fg=self.CYAN, font=("Segoe UI", 9, "bold")).pack(
            anchor="w"
        )
        tk.Label(
            right, text=f"Guardando en: {self.log_path}", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 8), wraplength=400, justify="left"
        ).pack(anchor="w", pady=(0, 6))

        log_box_frame = tk.Frame(right, bg=self.BG)
        log_box_frame.pack(fill="both", expand=True)

        self.log_text = tk.Text(
            log_box_frame, bg="#090f1d", fg="#e2e8f0", font=("Consolas", 8), wrap="word", relief="flat", state="disabled"
        )
        scroll = ttk.Scrollbar(log_box_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

        for tag, col in [
            ("BOOT", "#38bdf8"),
            ("NET", "#a78bfa"),
            ("GPS", "#94a3b8"),
            ("VALLA", "#ef4444"),
            ("TRASLADO", "#22d3ee"),
            ("ZUMBADOR", "#f59e0b"),
            ("SMS_TX", "#4ade80"),
            ("APP_CMD", "#f472b6"),
            ("EXP2", "#fbbf24"),
            ("EXP3", "#2dd4bf"),
            ("ERROR", "#fb7185"),
        ]:
            self.log_text.tag_configure(tag, foreground=col)

        log_btns = tk.Frame(right, bg=self.PANEL)
        log_btns.pack(fill="x", pady=(8, 0))
        tk.Button(
            log_btns,
            text="📄 Abrir collar_gps_logs.txt",
            bg="#0284c7",
            fg="white",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            command=self._open_log_file,
        ).pack(side="left", padx=(0, 4))
        tk.Button(log_btns, text="Guardar resumen", bg="#334155", fg="white", relief="flat", font=("Segoe UI", 8), padx=8, command=self._log_summary_now).pack(
            side="left", padx=(0, 4)
        )
        tk.Button(log_btns, text="Limpiar vista", bg=self.CARD, fg=self.MUTED, relief="flat", font=("Segoe UI", 8), command=self._clear_console).pack(
            side="right"
        )

    def _section_title(self, parent, text):
        tk.Label(parent, text=text, bg=self.PANEL, fg=self.CYAN, font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(10, 3))

    # ---------------- Callbacks UI ----------------
    def _reconnect_mqtt(self):
        ch = sanitize_channel(self.channel_var.get())
        self.channel_var.set(ch)
        self.engine.connect_mqtt(channel=ch, broker_name=self.broker_var.get())

    def _on_canvas_drag(self, event):
        w = max(1, self.canvas.winfo_width())
        h = max(1, self.canvas.winfo_height())
        cx, cy = w / 2.0, h / 2.0
        x_m = (event.x - cx) / max(0.05, self._view_scale)
        y_m = -(event.y - cy) / max(0.05, self._view_scale)
        lat, lon = xy_to_latlon(self._view_ref_lat, self._view_ref_lon, x_m, y_m)
        with self.engine._lock:
            self.engine.true_lat = lat
            self.engine.true_lon = lon

    def _nudge_sheep(self, dx, dy):
        with self.engine._lock:
            self.engine.true_lat, self.engine.true_lon = xy_to_latlon(self.engine.true_lat, self.engine.true_lon, dx, dy)

    def _center_sheep(self):
        with self.engine._lock:
            self.engine.transfer_active = False
            self.engine.target_enclosure = None
            self.engine.true_lat = self.engine.fence_lat
            self.engine.true_lon = self.engine.fence_lon
        self.engine.emit_log("VALLA", "Oveja movida al centro del recinto virtual")

    def _force_escape(self):
        with self.engine._lock:
            self.engine.transfer_active = False
            self.engine.target_enclosure = None
            self.engine.true_lat, self.engine.true_lon = xy_to_latlon(
                self.engine.fence_lat, self.engine.fence_lon, self.engine.fence_radius_m + 15.0, 8.0
            )
        self.engine.emit_log("VALLA", "Simulación manual de fuga fuera de la valla virtual")

    def _toggle_auto_graze(self):
        self.engine.auto_graze = self.auto_graze_var.get()

    def _toggle_sound(self):
        self.engine.sound_enabled = self.sound_var.get()

    def _apply_location_preset(self, key):
        p = LOCATION_PRESETS[key]
        with self.engine._lock:
            self.engine.active_enclosure = normalize_enclosure(
                {"name": p["name"], "type": "circle", "center_lat": p["lat"], "center_lon": p["lon"], "radius_m": 50.0}
            )
            self.engine.transfer_active = False
            self.engine.target_enclosure = None
            self.engine.net_place = key
            self.engine.true_lat = p["lat"]
            self.engine.true_lon = p["lon"]
            self.engine.trail_latlon.clear()
        self.net_place_var.set(key)
        self.engine.emit_log("BOOT", f"Zona cambiada a {p['name']} ({p['lat']:.6f}, {p['lon']:.6f})")

    def _on_radius_change(self, _val):
        r = float(self.radius_var.get())
        with self.engine._lock:
            if self.engine.active_enclosure["type"] == "circle":
                self.engine.active_enclosure["radius_m"] = r
                self.engine.warning_margin_m = min(self.engine.warning_margin_m, max(3.0, r * 0.25))

    def _on_gps_env_change(self):
        env = self.gps_env_var.get()
        with self.engine._lock:
            self.engine.gps_env = env
            self.engine.exp1_samples.clear()
        self.engine.emit_log("EXP1", f"Entorno GPS cambiado a {GPS_ENV_PROFILES[env]['label']} (muestras reiniciadas)")

    def _reset_exp1(self):
        with self.engine._lock:
            self.engine.exp1_samples.clear()
        self.engine.emit_log("EXP1", "Muestras del Experimento 1 reiniciadas")

    def _export_exp1_csv(self):
        with self.engine._lock:
            rows = list(self.engine.exp1_samples)
        if not rows:
            messagebox.showinfo("Experimento 1", "Aún no hay muestras GPS registradas.")
            return
        default_name = f"E1_{self.engine.gps_env}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        path = filedialog.asksaveasfilename(
            initialdir=self.base_dir,
            initialfile=default_name,
            defaultextension=".csv",
            filetypes=[("CSV para Excel / Calc", "*.csv")],
        )
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Hora", "Entorno", "Latitud", "Longitud", "X_m", "Y_m", "Error_m", "Satelites", "HDOP"])
            for r in rows:
                writer.writerow(
                    [r["time"], r["env"], f"{r['lat']:.6f}", f"{r['lon']:.6f}", f"{r['x']:.2f}", f"{r['y']:.2f}", f"{r['error_m']:.2f}", r["sats"], r["hdop"]]
                )
        self.engine.emit_log("EXP1", f"Datos Experimento 1 exportados a {path} ({len(rows)} filas)")

    def _on_net_place_change(self):
        pl = self.net_place_var.get()
        with self.engine._lock:
            self.engine.net_place = pl
        self.engine.emit_log("EXP2", f"Lugar de cobertura cambiado a {NET_PLACE_PROFILES[pl]['label']}")

    def _on_interval_change(self):
        iv = int(self.interval_var.get())
        with self.engine._lock:
            self.engine.interval_s = iv
            self.engine.last_periodic_tx = time.time()
        pm = self.engine.get_power_metrics()
        self.engine.emit_log("EXP3", f"Intervalo -> {iv}s | P_media={pm['p_media_w']} W | Autonomía est.={pm['autonomy_h']} h")

    def _recharge_battery(self):
        with self.engine._lock:
            self.engine.battery_pct = 100.0
            self.engine.energy_mwh_usb = 0.0
            self.engine.elapsed_s = 0.0
        self.engine.emit_log("EXP3", "Batería 18650 recargada al 100% y contador USB puesto a cero")

    def _open_log_file(self):
        try:
            os.startfile(self.log_path)
        except Exception as exc:
            messagebox.showerror("Error", f"No se pudo abrir el archivo de logs:\n{exc}")

    def _log_summary_now(self):
        snap = self.engine.get_snapshot()
        e1 = snap["exp1"]
        pm = snap["power"]
        self.engine.emit_log(
            "RESUMEN",
            f"Recinto='{snap['enclosure']['name']}' | Exp1({snap['gps_env']}): n={e1['count']} P50={e1['p50']}m P95={e1['p95']}m | "
            f"Exp2({snap['net_place']}): {snap['exp2_ok']}/{snap['exp2_sent']} ({snap['exp2_pct']}%) | "
            f"Exp3(iv={snap['interval_s']}s): P={pm['p_media_w']}W Auton={pm['autonomy_h']}h Bat={snap['battery_pct']}%",
        )

    def _clear_console(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    # ---------------- Actualización thread-safe ----------------
    def _schedule_log(self, tag, line):
        self.root.after(0, self._append_log, tag, line)

    def _append_log(self, tag, line):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n", tag)
        if int(self.log_text.index("end-1c").split(".")[0]) > 450:
            self.log_text.delete("1.0", "60.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _schedule_mqtt_status(self, ok, text):
        self.root.after(0, self._update_mqtt_pill, ok, text)

    def _update_mqtt_pill(self, ok, text):
        if ok:
            self.mqtt_pill.configure(text=f"● {text}", bg="#14532d", fg="#86efac")
        else:
            self.mqtt_pill.configure(text=f"○ {text}", bg="#450a0a", fg="#fca5a5")

    def _schedule_state(self, snap):
        self.root.after(0, self._render_state, snap)

    def _render_state(self, s):
        enc = s["enclosure"]
        tr = s["transfer"]
        if enc["type"] == "circle" and abs(self.radius_var.get() - enc["radius_m"]) >= 1.0:
            self.radius_var.set(min(250.0, max(15.0, enc["radius_m"])))
        if self.interval_var.get() != s["interval_s"]:
            self.interval_var.set(s["interval_s"])
        if self.gps_env_var.get() != s["gps_env"]:
            self.gps_env_var.set(s["gps_env"])
        if self.net_place_var.get() != s["net_place"]:
            self.net_place_var.set(s["net_place"])

        enc_kind = f"Polígono ({len(enc['vertices'])} pts)" if enc["type"] == "polygon" else f"Círculo R={enc['radius_m']:.0f}m"
        self.lbl_enclosure.configure(text=f"Recinto: {enc['name']} [{enc_kind}]")

        st = s["fence_state"]
        if st == "TRASLADO_GUIADO" and tr["target_enclosure"]:
            tgt_name = tr["target_enclosure"]["name"]
            self.status_banner.configure(
                text=f"🧭 TRASLADO GUIADO → '{tgt_name}' ({tr['progress_pct']:.0f}% · {tr['dist_rem_m']:.0f} m)",
                bg="#164e63",
                fg="#a5f3fc",
            )
            self.lbl_buzzer.configure(text=f"Zumbador: {s['buzzer_state']}", fg=self.CYAN)
        elif st == "DENTRO":
            self.status_banner.configure(text=f"✔ DENTRO DE '{enc['name']}'", bg="#14532d", fg="#bbf7d0")
            self.lbl_buzzer.configure(text=f"Zumbador: {s['buzzer_state']}", fg=self.GREEN)
        elif st == "AVISO_BORDE":
            self.status_banner.configure(text="⚠ AVISO: ACERCÁNDOSE AL BORDE (ZUMBADOR)", bg="#78350f", fg="#fde68a")
            self.lbl_buzzer.configure(text=f"Zumbador: {s['buzzer_state']}", fg=self.AMBER)
        else:
            self.status_banner.configure(text="🚨 ¡ALARMA: OVEJA FUERA DEL RECINTO!", bg="#7f1d1d", fg="#fecaca")
            self.lbl_buzzer.configure(text=f"Zumbador: {s['buzzer_state']}", fg=self.RED)

        self.lbl_coords.configure(text=f"GPS: {s['meas_lat']:.6f}, {s['meas_lon']:.6f}")
        self.lbl_dist.configure(text=f"Centro: {s['dist_center_m']:.1f} m | Al borde: {s['dist_border_m']:+.1f} m")

        e1 = s["exp1"]
        self.lbl_exp1.configure(
            text=f"Sats:{s['sats']} | HDOP:{s['hdop']:.2f} | P50:{e1['p50']:.1f}m | P95:{e1['p95']:.1f}m (n={e1['count']})"
        )
        self.lbl_exp2.configure(
            text=f"{s['network_type']} | CSQ:{s['csq']}/31 | OK:{s['exp2_ok']}/{s['exp2_sent']} ({s['exp2_pct']}%) | Med:{s['exp2_med_delay_s']}s"
        )
        pm = s["power"]
        self.lbl_exp3.configure(
            text=f"Bat:{s['battery_pct']:.1f}% ({pm['voltage_v']}V) | P:{pm['p_media_w']}W | USB:{pm['energy_mwh_usb']:.1f}mWh | Aut:{pm['autonomy_h']}h"
        )

        self._draw_radar(s)

    def _draw_enclosure_shape(self, c, enc, ref_lat, ref_lon, cx, cy, scale, outline, width=3, dash=None):
        if enc["type"] == "polygon" and len(enc.get("vertices", [])) >= 3:
            pts = []
            for vlat, vlon in enc["vertices"]:
                vx, vy = latlon_to_xy(ref_lat, ref_lon, vlat, vlon)
                pts.extend([cx + vx * scale, cy - vy * scale])
            kwargs = {"outline": outline, "fill": "", "width": width}
            if dash:
                kwargs["dash"] = dash
            c.create_polygon(*pts, **kwargs)
            for i in range(0, len(pts), 2):
                c.create_oval(pts[i] - 3, pts[i + 1] - 3, pts[i] + 3, pts[i + 1] + 3, fill=outline, outline="")
        else:
            ex, ey = latlon_to_xy(ref_lat, ref_lon, enc["center_lat"], enc["center_lon"])
            px, py = cx + ex * scale, cy - ey * scale
            r_px = enc["radius_m"] * scale
            kwargs = {"outline": outline, "width": width}
            if dash:
                kwargs["dash"] = dash
            c.create_oval(px - r_px, py - r_px, px + r_px, py + r_px, **kwargs)

    def _draw_radar(self, s):
        c = self.canvas
        c.delete("all")
        w = max(200, c.winfo_width())
        h = max(200, c.winfo_height())
        cx, cy = w / 2.0, h / 2.0

        enc = s["enclosure"]
        tr = s["transfer"]
        tgt = tr["target_enclosure"] if tr["active"] else None

        # Calcular encuadre automático (cubre recinto activo, recinto destino y oveja)
        lats = [enc["center_lat"], s["true_lat"], s["meas_lat"]]
        lons = [enc["center_lon"], s["true_lon"], s["meas_lon"]]
        for v in enc.get("vertices", []):
            lats.append(v[0])
            lons.append(v[1])
        if tgt:
            lats.append(tgt["center_lat"])
            lons.append(tgt["center_lon"])
            for v in tgt.get("vertices", []):
                lats.append(v[0])
                lons.append(v[1])

        ref_lat = (min(lats) + max(lats)) / 2.0
        ref_lon = (min(lons) + max(lons)) / 2.0

        max_extent = max(65.0, enc["radius_m"] * 1.45)
        for la, lo in zip(lats, lons):
            dx, dy = latlon_to_xy(ref_lat, ref_lon, la, lo)
            max_extent = max(max_extent, abs(dx) + 35.0, abs(dy) + 35.0)
        if tgt:
            dx, dy = latlon_to_xy(ref_lat, ref_lon, tgt["center_lat"], tgt["center_lon"])
            max_extent = max(max_extent, abs(dx) + tgt["radius_m"] + 25.0, abs(dy) + tgt["radius_m"] + 25.0)

        scale = (min(w, h) * 0.44) / max_extent
        self._view_ref_lat = ref_lat
        self._view_ref_lon = ref_lon
        self._view_scale = scale

        # Cuadrícula
        step_m = 20 if max_extent <= 90 else (50 if max_extent <= 240 else 100)
        for m in range(-step_m * 6, step_m * 7, step_m):
            px = cx + m * scale
            py = cy - m * scale
            if 0 <= px <= w:
                c.create_line(px, 0, px, h, fill="#162238")
            if 0 <= py <= h:
                c.create_line(0, py, w, py, fill="#162238")
        c.create_text(cx + 10, 12, text="N", fill=self.MUTED, font=("Segoe UI", 8, "bold"))
        c.create_text(w - 14, cy - 10, text="E", fill=self.MUTED, font=("Segoe UI", 8, "bold"))

        # Dibujar recinto activo
        if tr["active"]:
            self._draw_enclosure_shape(c, enc, ref_lat, ref_lon, cx, cy, scale, outline="#64748b", width=2, dash=(5, 4))
        else:
            fence_color = (
                self.GREEN if s["fence_state"] == "DENTRO" else (self.AMBER if s["fence_state"] == "AVISO_BORDE" else self.RED)
            )
            self._draw_enclosure_shape(c, enc, ref_lat, ref_lon, cx, cy, scale, outline=fence_color, width=3)
            if enc["type"] == "circle":
                ex, ey = latlon_to_xy(ref_lat, ref_lon, enc["center_lat"], enc["center_lon"])
                warn_r = max(0.0, enc["radius_m"] - s["warning_margin_m"]) * scale
                if warn_r > 4:
                    c.create_oval(
                        cx + ex * scale - warn_r,
                        cy - ey * scale - warn_r,
                        cx + ex * scale + warn_r,
                        cy - ey * scale + warn_r,
                        outline="#f59e0b",
                        width=1,
                        dash=(5, 4),
                    )

        # Dibujar recinto destino y corredor virtual de guiado
        if tgt:
            self._draw_enclosure_shape(c, tgt, ref_lat, ref_lon, cx, cy, scale, outline="#22d3ee", width=3)
            sx, sy = latlon_to_xy(ref_lat, ref_lon, tr["start_lat"], tr["start_lon"])
            tx, ty = latlon_to_xy(ref_lat, ref_lon, tgt["center_lat"], tgt["center_lon"])
            c.create_line(
                cx + sx * scale, cy - sy * scale, cx + tx * scale, cy - ty * scale,
                fill="#38bdf8", width=2, dash=(6, 4), arrow=tk.LAST
            )
            c.create_text(
                cx + tx * scale, cy - ty * scale - 10, text=f"🎯 {tgt['name']}", fill="#a5f3fc", font=("Segoe UI", 8, "bold")
            )

        # Estela reciente
        pts = []
        for tla, tlo in s["trail_latlon"]:
            px_m, py_m = latlon_to_xy(ref_lat, ref_lon, tla, tlo)
            pts.extend([cx + px_m * scale, cy - py_m * scale])
        if len(pts) >= 4:
            c.create_line(*pts, fill="#64748b", width=1.5)

        # Posición real y GPS
        tx_m, ty_m = latlon_to_xy(ref_lat, ref_lon, s["true_lat"], s["true_lon"])
        mx_m, my_m = latlon_to_xy(ref_lat, ref_lon, s["meas_lat"], s["meas_lon"])
        tx_px, ty_px = cx + tx_m * scale, cy - ty_m * scale
        mx_px, my_px = cx + mx_m * scale, cy - my_m * scale

        c.create_oval(tx_px - 3, ty_px - 3, tx_px + 3, ty_px + 3, fill="white", outline="#0f172a")
        pin_color = self.CYAN if tr["active"] else (self.GREEN if s["fence_state"] == "DENTRO" else (self.AMBER if s["fence_state"] == "AVISO_BORDE" else self.RED))
        c.create_oval(mx_px - 10, my_px - 10, mx_px + 10, my_px + 10, outline=pin_color, width=2)
        c.create_oval(mx_px - 5, my_px - 5, mx_px + 5, my_px + 5, fill=pin_color, outline="white", width=1)
        c.create_text(mx_px, my_px - 16, text="🐑 C1", fill="white", font=("Segoe UI", 8, "bold"))

        c.create_text(
            8,
            h - 10,
            anchor="w",
            text=f"Escala: cuad={step_m}m | Blanco=Real | Color=GPS | Control total desde App del Pastor",
            fill=self.MUTED,
            font=("Segoe UI", 8),
        )

    def _on_close(self):
        self.engine.stop()
        self.root.destroy()


# ---------------------------------------------------------------------------
# Modo de autoverificación (--headless-test)
# ---------------------------------------------------------------------------
def run_headless_test(channel=DEFAULT_CHANNEL):
    base_dir = get_base_dir()
    log_path = os.path.join(base_dir, "collar_gps_logs.txt")
    logger = TxtLogger(log_path)
    engine = CollarEngine(logger=logger, on_log=lambda tag, line: print(line))
    engine.sound_enabled = False
    engine.channel = sanitize_channel(channel)
    engine.start()
    time.sleep(2.5)
    # Mantener vivo 12s para pruebas remotas (polígono + traslado guiado)
    time.sleep(12.0)
    snap = engine.get_snapshot()
    was_connected = engine.mqtt_connected
    print(
        f"HEADLESS_RESULT connected={was_connected} enclosure={snap['enclosure']['name']} "
        f"type={snap['enclosure']['type']} state={snap['fence_state']} transfer_active={snap['transfer']['active']} sms_seq={engine.sms_seq}"
    )
    engine.stop()
    return 0 if was_connected else 1


def main():
    if "--headless-test" in sys.argv:
        ch = DEFAULT_CHANNEL
        for arg in sys.argv:
            if arg.startswith("--channel="):
                ch = arg.split("=", 1)[1]
        sys.exit(run_headless_test(ch))

    root = tk.Tk()
    CollarSimulatorApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
