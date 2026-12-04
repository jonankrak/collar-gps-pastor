#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Collar GPS con SIM (LilyGO T-SIM7000G) - Simulador de PC (.exe) v3
Proyecto 1º Bachillerato · Bizkaia / Bilbao
"El pastor en el bolsillo: precisión, cobertura y autonomía de un collar GPS con SIM"

Novedades v3:
- Recintos de múltiples formas: Polígono libre, Rectángulo (cortafuegos), Triángulo,
  Hexágono, Forma en L (no convexo) y Círculo.
- Rebaño multi-oveja (2 a 20 collares C1..CN) con cálculo del CONJUNTO mediante
  las 4 ovejas extremas en coordenadas del mapa:
    * Más a la izquierda abajo (SO)
    * Más a la izquierda arriba (NO)
    * Más a la derecha arriba (NE)
    * Más a la derecha abajo (SE)
  permitiendo controlar el rebaño como conjunto (traslado grupal, cohesión, zumbador grupal).
- Intercomunicación REAL entre collares a través de Internet (MQTT WSS mesh):
  cada collar publica alertas de borde/fuga, consignas de líder en traslado y cohesión
  en collar-gps-bizkaia/<canal>/mesh/broadcast y el resto de collares las reciben por Internet
  midiendo latencia real en ms y reaccionando de forma coordinada.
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
APP_TITLE = "Collar GPS con SIM · Rebaño & Mesh Internet · LilyGO T-SIM7000G"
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
# Geometría geodésica y generación de recintos de distintas formas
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
    """Algoritmo ray-casting (soporta polígonos convexos y no convexos como Forma en L)."""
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


def _rotate_xy(x, y, deg):
    rad = math.radians(deg)
    ca, sa = math.cos(rad), math.sin(rad)
    return x * ca - y * sa, x * sa + y * ca


def build_shape_vertices(shape, center_lat, center_lon, width_m=90.0, height_m=60.0, rotation_deg=0.0):
    """Genera los vértices [lat, lon] de un recinto según la forma elegida."""
    hw = max(12.0, width_m / 2.0)
    hh = max(12.0, height_m / 2.0)
    r = max(hw, hh)

    if shape == "rectangle":
        local = [(-hw, hh), (hw, hh), (hw, -hh), (-hw, -hh)]
    elif shape == "triangle":
        local = [(0.0, r), (r * 0.92, -r * 0.68), (-r * 0.92, -r * 0.68)]
    elif shape == "hexagon":
        local = [
            (r * math.cos(math.radians(60 * k)), r * math.sin(math.radians(60 * k)))
            for k in range(6)
        ]
    elif shape == "l_shape":
        # Forma en L (polígono cóncavo de 6 vértices)
        local = [
            (-hw, hh),
            (0.0, hh),
            (0.0, 0.0),
            (hw, 0.0),
            (hw, -hh),
            (-hw, -hh),
        ]
    else:
        return []

    verts = []
    for lx, ly in local:
        rx, ry = _rotate_xy(lx, ly, rotation_deg)
        vlat, vlon = xy_to_latlon(center_lat, center_lon, rx, ry)
        verts.append([round(vlat, 6), round(vlon, 6)])
    return verts


def normalize_enclosure(raw, fallback_name="Recinto"):
    """Normaliza cualquier recinto: polygon, rectangle, triangle, hexagon, l_shape o circle."""
    if not isinstance(raw, dict):
        return None
    enc_type = str(raw.get("type", "circle")).lower()
    shape = str(raw.get("shape", enc_type)).lower()
    name = str(raw.get("name") or fallback_name).strip()[:44]

    # Si viene una forma geométrica predefinida sin vértices explícitos, generarlos
    if shape in ("rectangle", "triangle", "hexagon", "l_shape") and not raw.get("vertices"):
        c_lat = float(raw.get("center_lat", raw.get("lat", 43.226500)))
        c_lon = float(raw.get("center_lon", raw.get("lon", -2.942800)))
        width_m = float(raw.get("width_m", raw.get("radius_m", 55.0) * 2.0))
        height_m = float(raw.get("height_m", raw.get("radius_m", 45.0) * 1.6))
        rot = float(raw.get("rotation_deg", 0.0))
        verts = build_shape_vertices(shape, c_lat, c_lon, width_m, height_m, rot)
        raw = dict(raw, type="polygon", shape=shape, vertices=verts)
        enc_type = "polygon"

    if enc_type == "polygon" or shape in ("polygon", "rectangle", "triangle", "hexagon", "l_shape"):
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
        # Para formas no convexas (L-shape), asegurar un punto interior válido como punto objetivo
        poly_xy = [latlon_to_xy(c_lat, c_lon, v[0], v[1]) for v in clean_verts]
        anchor_lat, anchor_lon = c_lat, c_lon
        if not point_in_polygon_xy(0.0, 0.0, poly_xy):
            # Buscar punto interior tomando el punto medio hacia el primer vértice cóncavo / esquina
            for vx, vy in poly_xy:
                tx, ty = vx * 0.55, vy * 0.55
                if point_in_polygon_xy(tx, ty, poly_xy):
                    anchor_lat, anchor_lon = xy_to_latlon(c_lat, c_lon, tx, ty)
                    break
        max_r = max(haversine_m(c_lat, c_lon, v[0], v[1]) for v in clean_verts)
        return {
            "name": name,
            "type": "polygon",
            "shape": shape if shape != "circle" else "polygon",
            "center_lat": round(anchor_lat, 6),
            "center_lon": round(anchor_lon, 6),
            "radius_m": round(max(12.0, max_r), 1),
            "vertices": clean_verts,
        }

    c_lat = float(raw.get("center_lat", raw.get("lat", 43.226500)))
    c_lon = float(raw.get("center_lon", raw.get("lon", -2.942800)))
    rad = max(10.0, min(1000.0, float(raw.get("radius_m", 55.0))))
    return {
        "name": name,
        "type": "circle",
        "shape": "circle",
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
# Modelo de cada collar individual del rebaño (C1..CN)
# ---------------------------------------------------------------------------
class SheepCollar:
    def __init__(self, collar_id, lat, lon):
        self.collar_id = collar_id
        self.true_lat = lat
        self.true_lon = lon
        self.heading_rad = random.uniform(0.0, 2.0 * math.pi)
        self.noise_x = 0.0
        self.noise_y = 0.0
        self.meas_lat = lat
        self.meas_lon = lon
        self.sats = 10
        self.hdop = 1.1
        self.last_error_m = 0.0
        self.csq = 24
        self.network_type = "LTE-M"
        self.battery_pct = round(random.uniform(94.0, 100.0), 2)
        self.fence_state = "DENTRO"
        self.prev_fence_state = "DENTRO"
        self.dist_center_m = 0.0
        self.dist_border_m = 25.0
        self.buzzer_state = "SILENCIO"
        self.mesh_steer_until = 0.0
        self.mesh_steer_lat = lat
        self.mesh_steer_lon = lon
        self.last_mesh_tx = 0.0
        self.trail_latlon = [(lat, lon)]


# ---------------------------------------------------------------------------
# Motor de simulación Multi-Oveja + Conjunto 4 Esquinas + Mesh Internet
# ---------------------------------------------------------------------------
class CollarEngine:
    def __init__(self, logger, on_log=None, on_state=None, on_mqtt_status=None):
        self.logger = logger
        self.on_log = on_log
        self.on_state = on_state
        self.on_mqtt_status = on_mqtt_status

        self.channel = DEFAULT_CHANNEL
        self.broker_name = list(BROKERS.keys())[0]
        self.instance_id = f"pc-{random.randint(1000, 9999)}"

        # Recinto activo inicial: Rectángulo cortafuegos en Monte Pagasarri
        preset = LOCATION_PRESETS["M"]
        self.active_enclosure = normalize_enclosure(
            {
                "name": "Cortafuegos Oeste (Rectángulo)",
                "type": "polygon",
                "shape": "rectangle",
                "center_lat": preset["lat"],
                "center_lon": preset["lon"],
                "width_m": 100.0,
                "height_m": 72.0,
                "rotation_deg": 0.0,
            }
        )
        self.warning_margin_m = 8.0

        # Rebaño de collares (por defecto 6 ovejas: C1..C6)
        self.sheep = []
        self._init_flock(6, preset["lat"], preset["lon"])
        self.auto_graze = True
        self.sound_enabled = True
        self.regroup_until = 0.0

        # Traslado guiado del CONJUNTO a un nuevo recinto
        self.transfer_active = False
        self.target_enclosure = None
        self.transfer_start_lat = preset["lat"]
        self.transfer_start_lon = preset["lon"]
        self.transfer_total_dist_m = 0.0
        self.transfer_dist_rem_m = 0.0
        self.transfer_progress_pct = 0.0
        self.transfer_corridor_half_w_m = 16.0
        self.transfer_speed_mps = 4.5
        self.transfer_guidance_msg = ""

        # Experimento 1 (GPS), 2 (SIM), 3 (Batería)
        self.gps_env = "A"
        self.exp1_samples = []
        self.net_place = "U"
        self.sms_seq = 0
        self.exp2_sent = 0
        self.exp2_ok = 0
        self.exp2_delays = []
        self.exp2_batch_running = False

        self.interval_s = 5
        self.energy_mwh_usb = 0.0
        self.elapsed_s = 0.0
        self.last_periodic_tx = time.time()
        self.last_alarm_tx = 0.0

        # Intercomunicación entre collares por Internet (MQTT Mesh)
        self.mesh_events = []  # últimos eventos recibidos REALMENTE por MQTT desde Internet
        self.mesh_tx_count = 0
        self.mesh_rx_count = 0
        self.mesh_last_sync = 0.0
        self.active_mesh_links = []  # enlaces activos visuales [{from_id, to_id, kind, ts_ms, latency_ms}]

        # Estado de conjunto
        self.flock_state = "DENTRO"
        self.prev_flock_state = "DENTRO"

        # MQTT
        self.mqtt_client = None
        self.mqtt_connected = False
        self.running = False
        self._lock = threading.Lock()
        self._sim_thread = None

    def _init_flock(self, count, center_lat, center_lon):
        self.sheep = []
        for i in range(count):
            angle = (2.0 * math.pi * i) / max(1, count)
            dist = 0.0 if count == 1 else random.uniform(6.0, 18.0)
            lat, lon = xy_to_latlon(center_lat, center_lon, math.cos(angle) * dist, math.sin(angle) * dist)
            self.sheep.append(SheepCollar(f"C{i + 1}", lat, lon))

    def set_flock_size(self, count):
        count = max(1, min(20, int(count)))
        with self._lock:
            cur = len(self.sheep)
            if count > cur:
                fc_lat, fc_lon = self._get_flock_centroid_true()
                for i in range(cur, count):
                    ang = random.uniform(0, 2 * math.pi)
                    dist = random.uniform(4.0, 14.0)
                    la, lo = xy_to_latlon(fc_lat, fc_lon, math.cos(ang) * dist, math.sin(ang) * dist)
                    self.sheep.append(SheepCollar(f"C{i + 1}", la, lo))
            elif count < cur:
                self.sheep = self.sheep[:count]
        self.emit_log("REBANO", f"Tamaño del rebaño actualizado a {len(self.sheep)} ovejas (C1..C{len(self.sheep)})")
        self.publish_telemetry()

    def _get_flock_centroid_true(self):
        if not self.sheep:
            return self.fence_lat, self.fence_lon
        return (
            sum(s.true_lat for s in self.sheep) / len(self.sheep),
            sum(s.true_lon for s in self.sheep) / len(self.sheep),
        )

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

    # ---------------- Cálculo del CONJUNTO (4 esquinas del mapa) ----------------
    def compute_flock_bounds(self):
        """
        Calcula el conjunto de ovejas usando las coordenadas de:
        - oveja más a la izquierda abajo (SO: min lon, min lat)
        - oveja más a la izquierda arriba (NO: min lon, max lat)
        - oveja más a la derecha arriba (NE: max lon, max lat)
        - oveja más a la derecha abajo (SE: max lon, min lat)
        """
        if not self.sheep:
            return {}

        c_lat = sum(s.meas_lat for s in self.sheep) / len(self.sheep)
        c_lon = sum(s.meas_lon for s in self.sheep) / len(self.sheep)

        # Proyección local en metros para comparar esquinas sin sesgo lat/lon
        pts = []
        for s in self.sheep:
            x, y = latlon_to_xy(c_lat, c_lon, s.meas_lat, s.meas_lon)
            pts.append((s, x, y))

        # 4 ovejas extremas en las 4 diagonales del mapa
        sw_s = min(pts, key=lambda p: (p[1] + p[2]))[0]       # izquierda abajo (min X, min Y)
        nw_s = min(pts, key=lambda p: (p[1] - p[2]))[0]       # izquierda arriba (min X, max Y)
        ne_s = max(pts, key=lambda p: (p[1] + p[2]))[0]       # derecha arriba (max X, max Y)
        se_s = max(pts, key=lambda p: (p[1] - p[2]))[0]       # derecha abajo (max X, min Y)

        min_lat = min(s.meas_lat for s in self.sheep)
        max_lat = max(s.meas_lat for s in self.sheep)
        min_lon = min(s.meas_lon for s in self.sheep)
        max_lon = max(s.meas_lon for s in self.sheep)

        # Cuadrilátero de las 4 ovejas extremas (ordenado SO -> NO -> NE -> SE)
        quad_pts = [
            [round(sw_s.meas_lat, 6), round(sw_s.meas_lon, 6)],
            [round(nw_s.meas_lat, 6), round(nw_s.meas_lon, 6)],
            [round(ne_s.meas_lat, 6), round(ne_s.meas_lon, 6)],
            [round(se_s.meas_lat, 6), round(se_s.meas_lon, 6)],
        ]
        # Envolvente rectangular exacta (útil cuando hay < 4 ovejas o esquinas coincidentes)
        bbox_pts = [
            [round(min_lat, 6), round(min_lon, 6)],  # Izq Abajo
            [round(max_lat, 6), round(min_lon, 6)],  # Izq Arriba
            [round(max_lat, 6), round(max_lon, 6)],  # Der Arriba
            [round(min_lat, 6), round(max_lon, 6)],  # Der Abajo
        ]

        width_m = haversine_m(c_lat, min_lon, c_lat, max_lon)
        height_m = haversine_m(min_lat, c_lon, max_lat, c_lon)

        # Evaluar las 4 esquinas del conjunto frente al recinto activo
        outside_cnt = sum(1 for s in self.sheep if s.fence_state == "FUERA_VALLA")
        warn_cnt = sum(1 for s in self.sheep if s.fence_state == "AVISO_BORDE")
        inside_cnt = sum(1 for s in self.sheep if s.fence_state == "DENTRO")
        min_border = min(s.dist_border_m for s in self.sheep)

        # También comprobar si las 4 esquinas del conjunto están dentro del recinto
        corners_in = all(evaluate_enclosure(self.active_enclosure, pt[0], pt[1])[0] for pt in quad_pts)

        if self.transfer_active:
            group_state = "TRASLADO_GUIADO"
        elif outside_cnt > 0 or not corners_in:
            group_state = "FUERA_VALLA"
        elif warn_cnt > 0:
            group_state = "AVISO_BORDE"
        else:
            group_state = "DENTRO"

        return {
            "count": len(self.sheep),
            "center_lat": round(c_lat, 6),
            "center_lon": round(c_lon, 6),
            "width_m": round(width_m, 1),
            "height_m": round(height_m, 1),
            "area_m2": round(width_m * height_m, 0),
            "inside_count": inside_cnt,
            "warn_count": warn_cnt,
            "outside_count": outside_cnt,
            "min_border_m": round(min_border, 2),
            "state": group_state,
            "corners": {
                "izq_abajo": {"id": sw_s.collar_id, "lat": round(sw_s.meas_lat, 6), "lon": round(sw_s.meas_lon, 6)},
                "izq_arriba": {"id": nw_s.collar_id, "lat": round(nw_s.meas_lat, 6), "lon": round(nw_s.meas_lon, 6)},
                "der_arriba": {"id": ne_s.collar_id, "lat": round(ne_s.meas_lat, 6), "lon": round(ne_s.meas_lon, 6)},
                "der_abajo": {"id": se_s.collar_id, "lat": round(se_s.meas_lat, 6), "lon": round(se_s.meas_lon, 6)},
            },
            "quad": quad_pts,
            "bbox": bbox_pts,
        }

    # ---------------- MQTT sobre Internet (Telemetría + Comandos + MESH) ----------------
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
            mesh_topic = f"{TOPIC_PREFIX}/{self.channel}/mesh/#"
            client.subscribe([(cmd_topic, 1), (mesh_topic, 0)])
            self.emit_log("NET", f"CONECTADO a Internet · Suscrito a {cmd_topic} y malla {mesh_topic}")
            if self.on_mqtt_status:
                self.on_mqtt_status(True, f"Conectado ({self.broker_name.split()[0]})")
            self.publish_telemetry()
            # Primer saludo de malla entre collares por Internet
            self.publish_mesh_message("C1", "TODOS", "MESH_SYNC", "Red de collares sincronizada por Internet")
        else:
            self.emit_log("ERROR", f"Conexión MQTT rechazada: {reason_code}")
            if self.on_mqtt_status:
                self.on_mqtt_status(False, f"Rechazado ({reason_code})")

    def _on_mqtt_disconnect(self, client, userdata, *args):
        self.mqtt_connected = False
        self.emit_log("NET", "Desconectado del broker MQTT (reintentando automáticamente...)")
        if self.on_mqtt_status:
            self.on_mqtt_status(False, "Desconectado")

    def publish_mesh_message(self, from_id, to_id, msg_type, info, extra=None):
        """Envía un mensaje REAL entre collares a través de Internet (MQTT WSS)."""
        if not self.mqtt_connected or self.mqtt_client is None:
            return
        with self._lock:
            sender = next((s for s in self.sheep if s.collar_id == from_id), self.sheep[0] if self.sheep else None)
            if sender is None:
                return
            self.mesh_tx_count += 1
            pkt = {
                "seq": self.mesh_tx_count,
                "instance": self.instance_id,
                "from_id": sender.collar_id,
                "to_id": to_id,
                "type": msg_type,
                "info": info,
                "lat": round(sender.meas_lat, 6),
                "lon": round(sender.meas_lon, 6),
                "csq": sender.csq,
                "sent_ms": int(time.time() * 1000),
                "ts": datetime.datetime.now().strftime("%H:%M:%S"),
            }
            if extra:
                pkt.update(extra)

        topic = f"{TOPIC_PREFIX}/{self.channel}/mesh/{sender.collar_id}"
        try:
            self.mqtt_client.publish(topic, json.dumps(pkt, ensure_ascii=False), qos=0)
        except Exception as exc:
            self.emit_log("ERROR", f"Error enviando paquete Mesh por Internet: {exc}")

    def _handle_mesh_packet(self, payload):
        """Procesa un mensaje recibido REALMENTE desde Internet por la malla entre collares."""
        now_ms = int(time.time() * 1000)
        sent_ms = int(payload.get("sent_ms", now_ms))
        latency_ms = max(1, now_ms - sent_ms)
        from_id = str(payload.get("from_id", "C?"))
        to_id = str(payload.get("to_id", "TODOS"))
        msg_type = str(payload.get("type", "SYNC"))
        info = str(payload.get("info", ""))

        with self._lock:
            self.mesh_rx_count += 1
            peers = [s for s in self.sheep if s.collar_id != from_id]
            receivers = peers if to_id == "TODOS" else [s for s in peers if s.collar_id == to_id]

            # Reacción coordinada de los collares receptores tras recibir el paquete por Internet
            if msg_type in ("ALERTA_FUGA", "ALERTA_BORDE"):
                # Los demás collares se alejan preventivamente hacia el centro del recinto
                for peer in receivers:
                    peer.mesh_steer_lat = self.fence_lat
                    peer.mesh_steer_lon = self.fence_lon
                    peer.mesh_steer_until = time.time() + 4.0
            elif msg_type == "COHESION":
                target_lat = float(payload.get("target_lat", self.fence_lat))
                target_lon = float(payload.get("target_lon", self.fence_lon))
                for peer in receivers:
                    peer.mesh_steer_lat = target_lat
                    peer.mesh_steer_lon = target_lon
                    peer.mesh_steer_until = time.time() + 5.0
            elif msg_type == "GUIA_LIDER" and self.transfer_active and self.target_enclosure:
                for peer in receivers:
                    peer.mesh_steer_lat = self.target_enclosure["center_lat"]
                    peer.mesh_steer_lon = self.target_enclosure["center_lon"]
                    peer.mesh_steer_until = time.time() + 3.0

            # Guardar enlaces visuales activos durante 3.5s
            sender = next((s for s in self.sheep if s.collar_id == from_id), None)
            if sender is not None:
                for peer in receivers[:5]:
                    dist_m = round(haversine_m(sender.meas_lat, sender.meas_lon, peer.meas_lat, peer.meas_lon), 1)
                    self.active_mesh_links.append(
                        {
                            "from_id": from_id,
                            "to_id": peer.collar_id,
                            "from_lat": round(sender.meas_lat, 6),
                            "from_lon": round(sender.meas_lon, 6),
                            "to_lat": round(peer.meas_lat, 6),
                            "to_lon": round(peer.meas_lon, 6),
                            "type": msg_type,
                            "dist_m": dist_m,
                            "latency_ms": latency_ms,
                            "expires_ms": now_ms + 3800,
                        }
                    )
            self.active_mesh_links = [lk for lk in self.active_mesh_links if lk["expires_ms"] > now_ms][-14:]

            evt = {
                "seq": payload.get("seq", self.mesh_rx_count),
                "ts": datetime.datetime.now().strftime("%H:%M:%S"),
                "from_id": from_id,
                "to_id": to_id,
                "type": msg_type,
                "info": info,
                "latency_ms": latency_ms,
                "peers_reached": len(receivers),
            }
            self.mesh_events.insert(0, evt)
            if len(self.mesh_events) > 35:
                self.mesh_events.pop()

        self.emit_log(
            "MESH_NET",
            f"{from_id} → {to_id} [{msg_type}] ({latency_ms} ms Internet, {len(receivers)} collares) · {info}",
        )

    def _on_mqtt_message(self, client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except Exception as exc:
            self.emit_log("APP_CMD", f"Trama JSON inválida en {msg.topic}: {exc}")
            return

        if "/mesh/" in msg.topic:
            self._handle_mesh_packet(payload)
            return

        cmd = payload.get("cmd", "")
        self.emit_log("APP_CMD", f"Comando desde App del Pastor: {json.dumps(payload, ensure_ascii=False)}")

        with self._lock:
            if cmd == "ping":
                threading.Thread(
                    target=self.send_sms_packet,
                    kwargs={"reason": "SOLICITUD_PASTOR", "respect_delay": False},
                    daemon=True,
                ).start()
            elif cmd == "buzzer":
                for s in self.sheep:
                    s.buzzer_state = "TEST GRUPAL (2400 Hz)"
                self._play_beep(2400, 320)
                self.emit_log("ZUMBADOR", f"Pitido grupal activado en {len(self.sheep)} collares desde la App del Pastor")
            elif cmd == "set_flock_size":
                cnt = int(payload.get("count", len(self.sheep)))
                # liberar lock antes de llamar set_flock_size
                threading.Thread(target=self.set_flock_size, args=(cnt,), daemon=True).start()
                return
            elif cmd == "regroup_flock":
                self.regroup_until = time.time() + 10.0
                fc_lat, fc_lon = self._get_flock_centroid_true()
                threading.Thread(
                    target=self.publish_mesh_message,
                    args=("C1", "TODOS", "COHESION", "Orden de reagrupamiento del conjunto enviada por Internet"),
                    kwargs={"extra": {"target_lat": round(fc_lat, 6), "target_lon": round(fc_lon, 6)}},
                    daemon=True,
                ).start()
            elif cmd == "mesh_ping":
                threading.Thread(
                    target=self.publish_mesh_message,
                    args=("C1", "TODOS", "MESH_TEST", "Comprobación manual de enlace entre collares por Internet"),
                    daemon=True,
                ).start()
            elif cmd == "set_enclosure" or cmd == "set_fence":
                enc_raw = payload.get("enclosure", payload)
                enc = normalize_enclosure(enc_raw, fallback_name="Recinto Personalizado")
                if enc is not None:
                    self.active_enclosure = enc
                    self.transfer_active = False
                    self.target_enclosure = None
                    if payload.get("move_sheep", True):
                        self._reposition_flock_inside(enc)
                    shape_lbl = enc.get("shape", enc["type"])
                    self.emit_log(
                        "VALLA",
                        f"Recinto activo: '{enc['name']}' [forma={shape_lbl}] centro ({enc['center_lat']:.6f}, {enc['center_lon']:.6f})",
                    )
            elif cmd == "start_transfer":
                target = normalize_enclosure(payload.get("target_enclosure", payload), fallback_name="Nuevo Recinto")
                if target is not None:
                    fc_lat, fc_lon = self._get_flock_centroid_true()
                    self.target_enclosure = target
                    self.transfer_active = True
                    self.transfer_start_lat = fc_lat
                    self.transfer_start_lon = fc_lon
                    self.transfer_total_dist_m = max(
                        1.0, haversine_m(fc_lat, fc_lon, target["center_lat"], target["center_lon"])
                    )
                    self.transfer_dist_rem_m = self.transfer_total_dist_m
                    self.transfer_progress_pct = 0.0
                    self.transfer_corridor_half_w_m = max(10.0, min(40.0, float(payload.get("corridor_width_m", 16.0))))
                    self.transfer_speed_mps = max(1.0, min(15.0, float(payload.get("speed_mps", 4.5))))
                    self.transfer_guidance_msg = f"Guiando conjunto ({len(self.sheep)} ovejas) hacia '{target['name']}'..."
                    self.emit_log(
                        "TRASLADO",
                        f"TRASLADO GUIADO DEL CONJUNTO ({len(self.sheep)} ovejas) -> '{target['name']}' [{target.get('shape')}] Dist={self.transfer_total_dist_m:.1f}m",
                    )
                    self._play_beep(1600, 220)
                    threading.Thread(
                        target=self.publish_mesh_message,
                        args=(
                            "C1",
                            "TODOS",
                            "GUIA_LIDER",
                            f"Traslado grupal iniciado hacia '{target['name']}' ({self.transfer_total_dist_m:.0f} m)",
                        ),
                        daemon=True,
                    ).start()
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
                    self.emit_log("EXP3", f"Intervalo de envío cambiado a {iv} s")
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
                # Sacar una oveja (o todo el grupo si scope='flock') fuera del recinto
                scope = payload.get("scope", "single")
                targets = self.sheep if scope == "flock" else [self.sheep[-1]]
                for idx, s in enumerate(targets):
                    s.true_lat, s.true_lon = xy_to_latlon(
                        self.fence_lat,
                        self.fence_lon,
                        self.fence_radius_m + 14.0 + (idx % 3) * 4.0,
                        6.0 + (idx // 3) * 4.0,
                    )
                self.emit_log("VALLA", f"Simulación de fuga ({'conjunto' if scope == 'flock' else targets[0].collar_id})")
            elif cmd == "center_sheep":
                self.transfer_active = False
                self.target_enclosure = None
                self._reposition_flock_inside(self.active_enclosure)
                self.emit_log("VALLA", "Todo el conjunto devuelto dentro del recinto activo")

        self.publish_telemetry()

    def _reposition_flock_inside(self, enc):
        c_lat, c_lon = enc["center_lat"], enc["center_lon"]
        n = len(self.sheep)
        max_spread = max(5.0, min(18.0, enc["radius_m"] * 0.32))
        for i, s in enumerate(self.sheep):
            ang = (2.0 * math.pi * i) / max(1, n)
            dist = 0.0 if n == 1 else random.uniform(3.0, max_spread)
            la, lo = xy_to_latlon(c_lat, c_lon, math.cos(ang) * dist, math.sin(ang) * dist)
            if not evaluate_enclosure(enc, la, lo)[0]:
                la, lo = c_lat, c_lon
            s.true_lat, s.true_lon = la, lo
            s.trail_latlon = [(la, lo)]

    # ---------------- Cálculo eléctrico (Experimento 3) ----------------
    def get_power_metrics(self):
        eff_interval = max(5.0, float(self.interval_s))
        p_tx_avg = TX_ENERGY_J / eff_interval
        p_media_w = BASE_POWER_W + p_tx_avg
        p_usb_w = p_media_w * 1.10
        bat_wh = BATTERY_CAPACITY_AH * BATTERY_NOMINAL_V
        autonomy_h = bat_wh / p_media_w
        avg_bat = sum(s.battery_pct for s in self.sheep) / max(1, len(self.sheep))
        voltage_v = 3.25 + (avg_bat / 100.0) * 0.92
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
        self.emit_log(
            "BOOT",
            f"Iniciando simulador multi-collar ({len(self.sheep)} collares LilyGO T-SIM7000G con malla Internet)",
        )
        self.emit_log(
            "BOOT",
            f"Recinto inicial: '{self.active_enclosure['name']}' [forma={self.active_enclosure.get('shape')}]",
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
        pending_mesh = []

        now_ts = time.time()
        with self._lock:
            fc_lat, fc_lon = self._get_flock_centroid_true()
            prof_gps = GPS_ENV_PROFILES[self.gps_env]
            prof_net = NET_PLACE_PROFILES[self.net_place]
            c_corr = prof_gps["corr"]
            s_innov = prof_gps["sigma_m"] * math.sqrt(max(0.01, 1.0 - c_corr * c_corr))

            # 1. Movimiento de todas las ovejas (Traslado guiado del CONJUNTO o Pastoreo cohesionado)
            if self.transfer_active and self.target_enclosure is not None:
                tgt = self.target_enclosure
                t_lat, t_lon = tgt["center_lat"], tgt["center_lon"]
                sx, sy = 0.0, 0.0
                tx, ty = latlon_to_xy(self.transfer_start_lat, self.transfer_start_lon, t_lat, t_lon)

                all_inside = True
                for idx, s in enumerate(self.sheep):
                    # Punto objetivo ligeramente desplazado por oveja para mantener formación natural dentro del destino
                    ang_off = (2.0 * math.pi * idx) / max(1, len(self.sheep))
                    off_r = 0.0 if len(self.sheep) == 1 else min(10.0, tgt["radius_m"] * 0.22)
                    goal_lat, goal_lon = xy_to_latlon(t_lat, t_lon, math.cos(ang_off) * off_r, math.sin(ang_off) * off_r)
                    if not evaluate_enclosure(tgt, goal_lat, goal_lon)[0]:
                        goal_lat, goal_lon = t_lat, t_lon

                    in_tgt, _, tgt_border = evaluate_enclosure(tgt, s.true_lat, s.true_lon)
                    gx, gy = latlon_to_xy(self.transfer_start_lat, self.transfer_start_lon, goal_lat, goal_lon)
                    cx, cy = latlon_to_xy(self.transfer_start_lat, self.transfer_start_lon, s.true_lat, s.true_lon)
                    dist_goal = math.hypot(gx - cx, gy - cy)
                    perp_dist, _ = point_to_segment_distance(cx, cy, sx, sy, tx, ty)

                    if not (in_tgt and tgt_border >= 2.0) and dist_goal > 3.5:
                        all_inside = False
                        desired_ang = math.atan2(gy - cy, gx - cx)
                        if perp_dist > self.transfer_corridor_half_w_m * 0.65:
                            guidance_beep_now = True
                            s.buzzer_state = "PITIDO GUÍA · CORREGIR RUMBO (1700 Hz)"
                            steer_ang = desired_ang
                        else:
                            s.buzzer_state = "GUÍA CONJUNTO (EN CORREDOR)"
                            steer_ang = desired_ang + random.gauss(0.0, 0.22)
                        step_m = min(dist_goal, self.transfer_speed_mps * random.uniform(0.88, 1.12) * dt)
                        nx = cx + math.cos(steer_ang) * step_m
                        ny = cy + math.sin(steer_ang) * step_m
                        s.true_lat, s.true_lon = xy_to_latlon(self.transfer_start_lat, self.transfer_start_lon, nx, ny)
                    else:
                        s.buzzer_state = "EN DESTINO (ESPERANDO REBAÑO)"

                fc_lat, fc_lon = self._get_flock_centroid_true()
                self.transfer_dist_rem_m = round(haversine_m(fc_lat, fc_lon, t_lat, t_lon), 1)
                self.transfer_progress_pct = round(
                    max(0.0, min(99.0, (1.0 - self.transfer_dist_rem_m / max(1.0, self.transfer_total_dist_m)) * 100.0)),
                    1,
                )
                in_cnt = sum(1 for s in self.sheep if evaluate_enclosure(tgt, s.true_lat, s.true_lon)[0])
                self.transfer_guidance_msg = (
                    f"Guiando conjunto hacia '{tgt['name']}': {in_cnt}/{len(self.sheep)} dentro · faltan {self.transfer_dist_rem_m:.0f} m"
                )

                # Líder C1 retransmite rumbo a los demás collares por Internet cada 3s
                if (now_ts - self.mesh_last_sync) >= 3.0:
                    self.mesh_last_sync = now_ts
                    pending_mesh.append(
                        (
                            "C1",
                            "TODOS",
                            "GUIA_LIDER",
                            f"Consigna traslado -> '{tgt['name']}' ({self.transfer_progress_pct:.0f}%)",
                            None,
                        )
                    )

                if all_inside:
                    self.active_enclosure = tgt
                    self.target_enclosure = None
                    self.transfer_active = False
                    self.transfer_dist_rem_m = 0.0
                    self.transfer_progress_pct = 100.0
                    self.transfer_guidance_msg = f"¡Traslado completado! Todo el conjunto dentro de '{tgt['name']}'"
                    completed_target_name = tgt["name"]
                    transfer_completed_now = True
                    pending_mesh.append(
                        ("C1", "TODOS", "DESTINO_OK", f"Todo el conjunto ha llegado a '{tgt['name']}'", None)
                    )
            elif self.auto_graze:
                regrouping = now_ts < self.regroup_until
                for s in self.sheep:
                    s.heading_rad += random.gauss(0.0, 0.35)
                    speed_mps = random.uniform(0.35, 1.5)
                    in_enc, _, true_border = evaluate_enclosure(self.active_enclosure, s.true_lat, s.true_lon)
                    dist_flock = haversine_m(fc_lat, fc_lon, s.true_lat, s.true_lon)

                    if now_ts < s.mesh_steer_until:
                        # Obedece la consigna recibida por Internet de otro collar
                        rx, ry = latlon_to_xy(s.mesh_steer_lat, s.mesh_steer_lon, s.true_lat, s.true_lon)
                        s.heading_rad = math.atan2(-ry, -rx) + random.gauss(0.0, 0.25)
                        speed_mps = 1.9
                    elif regrouping and dist_flock > 5.0:
                        rx, ry = latlon_to_xy(fc_lat, fc_lon, s.true_lat, s.true_lon)
                        s.heading_rad = math.atan2(-ry, -rx) + random.gauss(0.0, 0.2)
                        speed_mps = 2.4
                    elif (not in_enc or true_border < self.warning_margin_m) and random.random() < 0.78:
                        rx, ry = latlon_to_xy(self.fence_lat, self.fence_lon, s.true_lat, s.true_lon)
                        s.heading_rad = math.atan2(-ry, -rx) + random.gauss(0.0, 0.32)
                    elif dist_flock > 24.0:
                        # Cohesión natural del rebaño + aviso mesh si se aleja demasiado
                        rx, ry = latlon_to_xy(fc_lat, fc_lon, s.true_lat, s.true_lon)
                        s.heading_rad = math.atan2(-ry, -rx) + random.gauss(0.0, 0.4)
                        if (now_ts - s.last_mesh_tx) >= 8.0 and (now_ts - self.mesh_last_sync) >= 3.0:
                            s.last_mesh_tx = now_ts
                            self.mesh_last_sync = now_ts
                            pending_mesh.append(
                                (
                                    s.collar_id,
                                    "TODOS",
                                    "COHESION",
                                    f"{s.collar_id} se alejó {dist_flock:.0f} m del conjunto -> reagrupando",
                                    {"target_lat": round(fc_lat, 6), "target_lon": round(fc_lon, 6)},
                                )
                            )

                    s.true_lat, s.true_lon = xy_to_latlon(
                        s.true_lat, s.true_lon, math.cos(s.heading_rad) * speed_mps * dt, math.sin(s.heading_rad) * speed_mps * dt
                    )

            # 2. Actualizar GNSS, valla y cobertura para cada collar
            pm = self.get_power_metrics()
            bat_wh = BATTERY_CAPACITY_AH * BATTERY_NOMINAL_V
            drain_pct = ((pm["p_media_w"] * (dt / 3600.0)) / bat_wh) * 100.0

            for idx, s in enumerate(self.sheep):
                s.noise_x = c_corr * s.noise_x + random.gauss(0.0, s_innov)
                s.noise_y = c_corr * s.noise_y + random.gauss(0.0, s_innov)
                s.meas_lat, s.meas_lon = xy_to_latlon(s.true_lat, s.true_lon, s.noise_x, s.noise_y)
                s.last_error_m = haversine_m(s.true_lat, s.true_lon, s.meas_lat, s.meas_lon)
                s.sats = random.randint(*prof_gps["sats_range"])
                s.hdop = round(random.uniform(*prof_gps["hdop_range"]), 2)
                s.battery_pct = max(0.0, s.battery_pct - drain_pct)

                s.trail_latlon.append((s.meas_lat, s.meas_lon))
                if len(s.trail_latlon) > 65:
                    s.trail_latlon.pop(0)

                if random.random() < (0.08 if self.net_place == "M" else 0.01):
                    s.csq = 99
                    s.network_type = "Sin red"
                else:
                    s.csq = random.randint(*prof_net["csq_range"])
                    s.network_type = random.choice(prof_net["networks"])

                inside, s.dist_center_m, s.dist_border_m = evaluate_enclosure(self.active_enclosure, s.meas_lat, s.meas_lon)
                s.prev_fence_state = s.fence_state
                if self.transfer_active:
                    s.fence_state = "TRASLADO_GUIADO"
                elif not inside:
                    s.fence_state = "FUERA_VALLA"
                    s.buzzer_state = "ALARMA (2800 Hz)"
                    if s.prev_fence_state != "FUERA_VALLA" and (now_ts - s.last_mesh_tx) >= 4.0:
                        s.last_mesh_tx = now_ts
                        pending_mesh.append(
                            (
                                s.collar_id,
                                "TODOS",
                                "ALERTA_FUGA",
                                f"{s.collar_id} salió del recinto (+{abs(s.dist_border_m):.1f} m) -> avisando al resto",
                                None,
                            )
                        )
                elif s.dist_border_m < self.warning_margin_m:
                    s.fence_state = "AVISO_BORDE"
                    s.buzzer_state = "AVISO (2000 Hz)"
                    if s.prev_fence_state == "DENTRO" and (now_ts - s.last_mesh_tx) >= 6.0 and (now_ts - self.mesh_last_sync) >= 3.0:
                        s.last_mesh_tx = now_ts
                        self.mesh_last_sync = now_ts
                        pending_mesh.append(
                            (
                                s.collar_id,
                                "TODOS",
                                "ALERTA_BORDE",
                                f"{s.collar_id} tocó el borde ({s.dist_border_m:.1f} m) -> alerta preventiva",
                                None,
                            )
                        )
                else:
                    s.fence_state = "DENTRO"
                    s.buzzer_state = "SILENCIO"

                # Muestras del Experimento 1 registradas sobre el collar C1
                if idx == 0:
                    mx, my = latlon_to_xy(self.fence_lat, self.fence_lon, s.meas_lat, s.meas_lon)
                    self.exp1_samples.append(
                        {
                            "time": datetime.datetime.now().strftime("%H:%M:%S"),
                            "env": self.gps_env,
                            "lat": s.meas_lat,
                            "lon": s.meas_lon,
                            "x": mx,
                            "y": my,
                            "error_m": s.last_error_m,
                            "sats": s.sats,
                            "hdop": s.hdop,
                        }
                    )
                    if len(self.exp1_samples) > 1800:
                        self.exp1_samples.pop(0)

            # Heartbeat periódico de malla entre collares por Internet (cada 7s si no hubo tráfico reciente)
            if len(self.sheep) >= 2 and not pending_mesh and (now_ts - self.mesh_last_sync) >= 7.0:
                self.mesh_last_sync = now_ts
                sender = self.sheep[tick_count % len(self.sheep)]
                pending_mesh.append(
                    (
                        sender.collar_id,
                        "TODOS",
                        "HEARTBEAT_MESH",
                        f"Posición compartida por Internet ({sender.meas_lat:.5f}, {sender.meas_lon:.5f}) CSQ={sender.csq}",
                        None,
                    )
                )

            # Consumo USB acumulado (Experimento 3)
            self.elapsed_s += dt
            self.energy_mwh_usb += (pm["p_usb_w"] * 1000.0) * (dt / 3600.0)

            # Evaluar estado global del conjunto (4 esquinas)
            flock = self.compute_flock_bounds()
            self.prev_flock_state = self.flock_state
            self.flock_state = flock["state"]

            state_changed = self.flock_state != self.prev_flock_state
            should_periodic_sms = (now_ts - self.last_periodic_tx) >= self.interval_s
            should_alarm_sms = (
                self.flock_state == "FUERA_VALLA"
                and (state_changed or (now_ts - self.last_alarm_tx) >= 12.0)
            )
            if should_periodic_sms:
                self.last_periodic_tx = now_ts
            if should_alarm_sms:
                self.last_alarm_tx = now_ts

            snapshot = self.get_snapshot()

        # Acciones fuera del lock (MQTT mesh real, sonido, logs, SMS)
        for fid, tid, mtype, minfo, mextra in pending_mesh:
            self.publish_mesh_message(fid, tid, mtype, minfo, extra=mextra)

        if transfer_completed_now:
            self._play_beep(1200, 180)
            self.emit_log(
                "TRASLADO",
                f"¡TRASLADO COMPLETADO! Conjunto completo ({len(self.sheep)} ovejas) dentro de '{completed_target_name}'.",
            )
            threading.Thread(
                target=self.send_sms_packet,
                kwargs={"reason": "TRASLADO_COMPLETADO", "respect_delay": False},
                daemon=True,
            ).start()
        elif guidance_beep_now:
            self._play_beep(1700, 120)
        elif snapshot["fence_state"] == "AVISO_BORDE" and tick_count % 2 == 0:
            self._play_beep(2000, 140)
        elif snapshot["fence_state"] == "FUERA_VALLA":
            self._play_beep(2800, 260)

        if state_changed and not transfer_completed_now:
            if snapshot["fence_state"] == "FUERA_VALLA":
                self.emit_log(
                    "VALLA",
                    f"¡ALARMA CONJUNTO! {snapshot['flock']['outside_count']}/{snapshot['flock']['count']} ovejas fuera de '{snapshot['enclosure']['name']}'",
                )
            elif snapshot["fence_state"] == "DENTRO":
                self.emit_log("VALLA", f"Conjunto completo DENTRO de '{snapshot['enclosure']['name']}'")

        if tick_count % 5 == 0:
            fl = snapshot["flock"]
            cn = fl["corners"]
            self.emit_log(
                "GPS",
                f"Conjunto({fl['count']}): {fl['width_m']}x{fl['height_m']}m | SO={cn['izq_abajo']['id']} NO={cn['izq_arriba']['id']} NE={cn['der_arriba']['id']} SE={cn['der_abajo']['id']} | Estado={fl['state']}",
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
        flock = self.compute_flock_bounds()
        c1 = self.sheep[0]
        now_ms = int(time.time() * 1000)
        links = [lk for lk in self.active_mesh_links if lk["expires_ms"] > now_ms]

        sheep_payload = [
            {
                "id": s.collar_id,
                "lat": round(s.meas_lat, 6),
                "lon": round(s.meas_lon, 6),
                "true_lat": round(s.true_lat, 6),
                "true_lon": round(s.true_lon, 6),
                "state": s.fence_state,
                "dist_border_m": round(s.dist_border_m, 1),
                "csq": s.csq,
                "bat": round(s.battery_pct, 1),
                "buzzer": s.buzzer_state,
            }
            for s in self.sheep
        ]

        return {
            "collar_id": f"REBAÑO({len(self.sheep)})",
            "channel": self.channel,
            "ts": datetime.datetime.now().strftime("%H:%M:%S"),
            "epoch_ms": now_ms,
            "fence_lat": self.fence_lat,
            "fence_lon": self.fence_lon,
            "fence_radius_m": self.fence_radius_m,
            "warning_margin_m": self.warning_margin_m,
            "enclosure": dict(self.active_enclosure),
            "flock": flock,
            "sheep": sheep_payload,
            "mesh": {
                "tx_count": self.mesh_tx_count,
                "rx_count": self.mesh_rx_count,
                "active_links": links,
                "recent_events": list(self.mesh_events[:12]),
            },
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
            # Compatibilidad con HUD clásico (usando centroide del conjunto y C1)
            "meas_lat": flock["center_lat"],
            "meas_lon": flock["center_lon"],
            "dist_center_m": round(haversine_m(self.fence_lat, self.fence_lon, flock["center_lat"], flock["center_lon"]), 2),
            "dist_border_m": flock["min_border_m"],
            "fence_state": flock["state"],
            "buzzer_state": c1.buzzer_state,
            "gps_env": self.gps_env,
            "sats": c1.sats,
            "hdop": c1.hdop,
            "last_error_m": round(c1.last_error_m, 2),
            "exp1": e1,
            "net_place": self.net_place,
            "csq": c1.csq,
            "network_type": c1.network_type,
            "exp2_sent": self.exp2_sent,
            "exp2_ok": self.exp2_ok,
            "exp2_pct": e2_pct,
            "exp2_med_delay_s": e2_med,
            "interval_s": self.interval_s,
            "battery_pct": round(sum(s.battery_pct for s in self.sheep) / max(1, len(self.sheep)), 2),
            "power": pm,
        }

    def publish_telemetry(self, snapshot=None):
        if not self.mqtt_connected or self.mqtt_client is None:
            return
        if snapshot is None:
            with self._lock:
                snapshot = self.get_snapshot()
        topic = f"{TOPIC_PREFIX}/{self.channel}/telemetry"
        try:
            self.mqtt_client.publish(topic, json.dumps(snapshot, ensure_ascii=False), qos=0, retain=True)
        except Exception:
            pass

    def send_sms_packet(self, reason="PERIODICO", respect_delay=True, fast_demo_scale=1.0):
        with self._lock:
            self.sms_seq += 1
            seq = self.sms_seq
            place = self.net_place
            prof = NET_PLACE_PROFILES[place]
            c1 = self.sheep[0]
            flock = self.compute_flock_bounds()
            csq = c1.csq
            net_type = c1.network_type
            lat = flock["center_lat"]
            lon = flock["center_lon"]
            fence_state = flock["state"]
            dist_border = flock["min_border_m"]
            sent_time_str = datetime.datetime.now().strftime("%H:%M:%S")
            sent_epoch_ms = int(time.time() * 1000)
            self.exp2_sent += 1

        # Formato exacto del dossier (Sección 3)
        sms_text = f"C1;{seq};{sent_time_str};{lat:.6f};{lon:.6f};CSQ={csq}"

        always_deliver = reason in ("SOLICITUD_PASTOR", "TRASLADO_COMPLETADO")
        lost = (not always_deliver) and ((csq == 99) or (random.random() < prof["loss_prob"]))
        sim_delay_s = round(random.uniform(*prof["delay_range"]), 1)

        if lost:
            self.emit_log("SMS_TX", f"FALLO envío ({place}/{net_type}) -> {sms_text} | Motivo={reason}")
            return False

        self.emit_log("SMS_TX", f"ENVIADO ({place}/{net_type}, retraso ~{sim_delay_s}s) -> {sms_text} | Motivo={reason}")

        if respect_delay:
            time.sleep(min(6.0, sim_delay_s * fast_demo_scale))

        with self._lock:
            self.exp2_ok += 1
            self.exp2_delays.append(sim_delay_s)

        packet = {
            "collar_id": f"REBAÑO({len(self.sheep)})",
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
    PURPLE = "#c084fc"

    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1360x840")
        self.root.minsize(1180, 730)
        self.root.configure(bg=self.BG)

        self.base_dir = get_base_dir()
        self.log_path = os.path.join(self.base_dir, "collar_gps_logs.txt")
        self.logger = TxtLogger(self.log_path)

        self._view_ref_lat = LOCATION_PRESETS["M"]["lat"]
        self._view_ref_lon = LOCATION_PRESETS["M"]["lon"]
        self._view_scale = 2.0
        self._drag_sheep_idx = 0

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

    def _build_ui(self):
        header = tk.Frame(self.root, bg="#0b1220", pady=8, padx=12)
        header.pack(fill="x")

        tk.Label(
            header,
            text="🐑 COLLAR GPS CON SIM · REBAÑO CONJUNTO Y MALLA INTERNET",
            bg="#0b1220",
            fg=self.TEXT,
            font=("Segoe UI", 12, "bold"),
        ).pack(side="left")

        conn_frame = tk.Frame(header, bg="#0b1220")
        conn_frame.pack(side="right")

        tk.Label(conn_frame, text="Canal:", bg="#0b1220", fg=self.MUTED, font=("Segoe UI", 9)).pack(side="left", padx=(0, 4))
        self.channel_var = tk.StringVar(value=DEFAULT_CHANNEL)
        tk.Entry(
            conn_frame,
            textvariable=self.channel_var,
            width=19,
            bg="#1e293b",
            fg=self.CYAN,
            insertbackground=self.TEXT,
            relief="flat",
            font=("Consolas", 10, "bold"),
        ).pack(side="left", padx=(0, 8), ipady=3)

        self.broker_var = tk.StringVar(value=list(BROKERS.keys())[0])
        ttk.Combobox(conn_frame, textvariable=self.broker_var, values=list(BROKERS.keys()), state="readonly", width=25).pack(
            side="left", padx=(0, 6)
        )

        tk.Button(
            conn_frame,
            text="Reconectar",
            bg="#0284c7",
            fg="white",
            relief="flat",
            padx=9,
            pady=3,
            font=("Segoe UI", 9, "bold"),
            command=self._reconnect_mqtt,
        ).pack(side="left", padx=(0, 8))

        self.mqtt_pill = tk.Label(
            conn_frame, text="● Conectando...", bg="#334155", fg=self.AMBER, font=("Segoe UI", 9, "bold"), padx=9, pady=3
        )
        self.mqtt_pill.pack(side="left")

        body = tk.Frame(self.root, bg=self.BG, padx=10, pady=8)
        body.pack(fill="both", expand=True)
        body.grid_columnconfigure(0, weight=5)
        body.grid_columnconfigure(1, weight=3)
        body.grid_columnconfigure(2, weight=4)
        body.grid_rowconfigure(0, weight=1)

        # ========= COLUMNA 0: RADAR RECINTOS + CONJUNTO 4 ESQUINAS + MESH =========
        left = tk.Frame(body, bg=self.PANEL, padx=10, pady=10)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))

        tk.Label(
            left,
            text="MAPA TÁCTICO · RECINTOS, CONJUNTO (4 ESQUINAS) Y MALLA ENTRE COLLARES",
            bg=self.PANEL,
            fg=self.CYAN,
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        self.canvas = tk.Canvas(
            left, width=480, height=430, bg="#0b1324", highlightthickness=1, highlightbackground="#334155"
        )
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", self._on_canvas_click)
        self.canvas.bind("<B1-Motion>", self._on_canvas_drag)

        self.status_banner = tk.Label(
            left, text="✔ CONJUNTO DENTRO DEL RECINTO", bg="#14532d", fg="#bbf7d0", font=("Segoe UI", 10, "bold"), pady=6
        )
        self.status_banner.pack(fill="x", pady=(8, 5))

        # Controles de conjunto de ovejas
        flock_row = tk.Frame(left, bg=self.PANEL)
        flock_row.pack(fill="x", pady=2)
        tk.Button(flock_row, text="➕ Oveja", bg="#15803d", fg="white", relief="flat", padx=7, command=lambda: self.engine.set_flock_size(len(self.engine.sheep) + 1)).pack(side="left", padx=2)
        tk.Button(flock_row, text="➖ Oveja", bg="#334155", fg="white", relief="flat", padx=7, command=lambda: self.engine.set_flock_size(len(self.engine.sheep) - 1)).pack(side="left", padx=2)
        tk.Button(flock_row, text="🐑 Agrupar", bg="#0284c7", fg="white", relief="flat", padx=7, command=self._regroup_flock).pack(side="left", padx=2)
        tk.Button(flock_row, text="📡 Test Mesh", bg="#7e22ce", fg="white", relief="flat", padx=7, command=self._test_mesh).pack(side="left", padx=2)
        tk.Button(flock_row, text="Centrar", bg="#334155", fg="white", relief="flat", padx=7, command=self._center_sheep).pack(side="left", padx=2)
        tk.Button(flock_row, text="⚠ Fuga", bg="#b91c1c", fg="white", relief="flat", padx=7, font=("Segoe UI", 8, "bold"), command=self._force_escape).pack(side="right")

        # Formas rápidas de recinto en el PC
        shape_row = tk.Frame(left, bg=self.PANEL)
        shape_row.pack(fill="x", pady=(5, 2))
        tk.Label(shape_row, text="Forma recinto:", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 8)).pack(side="left")
        for lbl, sh in [("▭ Rect", "rectangle"), ("△ Triáng", "triangle"), ("⬡ Hexág", "hexagon"), ("┗ En L", "l_shape"), ("⭕ Círc", "circle")]:
            tk.Button(
                shape_row,
                text=lbl,
                bg=self.CARD,
                fg=self.CYAN,
                relief="flat",
                font=("Segoe UI", 8),
                padx=6,
                command=lambda s=sh: self._apply_shape_quick(s),
            ).pack(side="left", padx=2)

        opts_row = tk.Frame(left, bg=self.PANEL)
        opts_row.pack(fill="x", pady=(4, 0))
        self.auto_graze_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            opts_row, text="Pastoreo automático", variable=self.auto_graze_var, bg=self.PANEL, fg=self.TEXT, selectcolor=self.BG, activebackground=self.PANEL, command=self._toggle_auto_graze
        ).pack(side="left")
        self.sound_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            opts_row, text="Sonido zumbador (PC)", variable=self.sound_var, bg=self.PANEL, fg=self.TEXT, selectcolor=self.BG, activebackground=self.PANEL, command=self._toggle_sound
        ).pack(side="left", padx=10)

        # ========= COLUMNA 1: CONJUNTO, MALLA Y EXPERIMENTOS =========
        mid = tk.Frame(body, bg=self.PANEL, padx=10, pady=10)
        mid.grid(row=0, column=1, sticky="nsew", padx=(0, 8))

        self._section_title(mid, "1. CONJUNTO (4 ESQUINAS) Y RECINTO")
        self.lbl_enclosure = tk.Label(mid, text="Recinto: --", bg=self.PANEL, fg=self.CYAN, font=("Segoe UI", 9, "bold"))
        self.lbl_enclosure.pack(anchor="w")
        self.lbl_flock = tk.Label(mid, text="Rebaño: 6 ovejas | Dim: --", bg=self.PANEL, fg=self.TEXT, font=("Segoe UI", 9))
        self.lbl_flock.pack(anchor="w")
        self.lbl_corners = tk.Label(
            mid,
            text="SO: -- | NO: --\nNE: -- | SE: --",
            bg=self.CARD,
            fg="#fde68a",
            font=("Consolas", 8),
            justify="left",
            anchor="w",
            padx=6,
            pady=4,
        )
        self.lbl_corners.pack(fill="x", pady=4)

        self._section_title(mid, "2. INTERCOMUNICACIÓN COLLARES (INTERNET)")
        self.lbl_mesh = tk.Label(
            mid,
            text="Paquetes Mesh Internet: TX=0 | RX=0",
            bg=self.CARD,
            fg=self.PURPLE,
            font=("Consolas", 9),
            anchor="w",
            padx=6,
            pady=4,
        )
        self.lbl_mesh.pack(fill="x", pady=3)

        self._section_title(mid, "3. EXPERIMENTO 1 · PRECISIÓN GPS (H1)")
        self.gps_env_var = tk.StringVar(value="A")
        env_row = tk.Frame(mid, bg=self.PANEL)
        env_row.pack(fill="x")
        for k in ("A", "B", "C"):
            tk.Radiobutton(
                env_row, text=f"{k}: {GPS_ENV_PROFILES[k]['label'].split('· ')[1]}", value=k, variable=self.gps_env_var,
                bg=self.PANEL, fg=self.TEXT, selectcolor=self.BG, activebackground=self.PANEL, font=("Segoe UI", 8), command=self._on_gps_env_change
            ).pack(side="left", padx=2)
        self.lbl_exp1 = tk.Label(mid, text="Sats:-- | HDOP:-- | P50:--m | P95:--m", bg=self.CARD, fg=self.CYAN, font=("Consolas", 8.5), pady=4, padx=6, anchor="w")
        self.lbl_exp1.pack(fill="x", pady=3)
        e1_btns = tk.Frame(mid, bg=self.PANEL)
        e1_btns.pack(fill="x")
        tk.Button(e1_btns, text="Reiniciar Exp.1", bg=self.CARD, fg=self.TEXT, relief="flat", font=("Segoe UI", 8), command=self._reset_exp1).pack(side="left", padx=(0, 4))
        tk.Button(e1_btns, text="CSV Exp.1", bg="#0369a1", fg="white", relief="flat", font=("Segoe UI", 8), command=self._export_exp1_csv).pack(side="left")

        self._section_title(mid, "4. EXPERIMENTO 2 · COBERTURA SIM (H2)")
        self.net_place_var = tk.StringVar(value="U")
        net_row = tk.Frame(mid, bg=self.PANEL)
        net_row.pack(fill="x")
        for k in ("U", "V", "M"):
            tk.Radiobutton(
                net_row, text=k, value=k, variable=self.net_place_var, bg=self.PANEL, fg=self.TEXT, selectcolor=self.BG,
                activebackground=self.PANEL, font=("Segoe UI", 8), command=self._on_net_place_change
            ).pack(side="left", padx=4)
        self.lbl_exp2 = tk.Label(mid, text="LTE-M | CSQ:--/31 | OK:100%", bg=self.CARD, fg=self.AMBER, font=("Consolas", 8.5), pady=4, padx=6, anchor="w")
        self.lbl_exp2.pack(fill="x", pady=3)
        e2_btns = tk.Frame(mid, bg=self.PANEL)
        e2_btns.pack(fill="x")
        tk.Button(
            e2_btns, text="Enviar SMS", bg="#15803d", fg="white", relief="flat", font=("Segoe UI", 8, "bold"), padx=7,
            command=lambda: threading.Thread(target=self.engine.send_sms_packet, kwargs={"reason": "MANUAL", "respect_delay": False}, daemon=True).start(),
        ).pack(side="left", padx=(0, 4))
        tk.Button(e2_btns, text="Lote 20 SMS", bg="#d97706", fg="white", relief="flat", font=("Segoe UI", 8, "bold"), padx=7, command=lambda: self.engine.run_exp2_batch(20)).pack(side="left")

        self._section_title(mid, "5. EXPERIMENTO 3 · BATERÍA 18650 (H3)")
        iv_row = tk.Frame(mid, bg=self.PANEL)
        iv_row.pack(fill="x")
        self.interval_var = tk.IntVar(value=5)
        for lbl, sec in [("5s", 5), ("1m", 60), ("5m", 300), ("15m", 900)]:
            tk.Radiobutton(
                iv_row, text=lbl, value=sec, variable=self.interval_var, bg=self.PANEL, fg=self.TEXT, selectcolor=self.BG,
                activebackground=self.PANEL, font=("Segoe UI", 8), command=self._on_interval_change
            ).pack(side="left", padx=2)
        self.lbl_exp3 = tk.Label(mid, text="Bat:100% | P:--W | Aut:--h", bg=self.CARD, fg=self.GREEN, font=("Consolas", 8.5), pady=4, padx=6, anchor="w")
        self.lbl_exp3.pack(fill="x", pady=3)
        tk.Button(mid, text="🔋 Recargar collares al 100%", bg=self.CARD, fg=self.TEXT, relief="flat", font=("Segoe UI", 8), command=self._recharge_battery).pack(anchor="w")

        # ========= COLUMNA 2: MONITOR SERIE, MESH Y LOGS .TXT =========
        right = tk.Frame(body, bg=self.PANEL, padx=10, pady=10)
        right.grid(row=0, column=2, sticky="nsew")

        tk.Label(right, text="MONITOR SERIE, MALLA INTERNET Y LOGS (.txt)", bg=self.PANEL, fg=self.CYAN, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        tk.Label(right, text=f"Archivo: {self.log_path}", bg=self.PANEL, fg=self.MUTED, font=("Segoe UI", 8), wraplength=400, justify="left").pack(anchor="w", pady=(0, 6))

        log_box_frame = tk.Frame(right, bg=self.BG)
        log_box_frame.pack(fill="both", expand=True)

        self.log_text = tk.Text(log_box_frame, bg="#090f1d", fg="#e2e8f0", font=("Consolas", 8), wrap="word", relief="flat", state="disabled")
        scroll = ttk.Scrollbar(log_box_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

        for tag, col in [
            ("BOOT", "#38bdf8"),
            ("NET", "#a78bfa"),
            ("MESH_NET", "#e879f9"),
            ("REBANO", "#fde047"),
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
        tk.Button(log_btns, text="📄 Abrir logs .txt", bg="#0284c7", fg="white", relief="flat", font=("Segoe UI", 8, "bold"), padx=8, command=self._open_log_file).pack(side="left", padx=(0, 4))
        tk.Button(log_btns, text="Limpiar vista", bg=self.CARD, fg=self.MUTED, relief="flat", font=("Segoe UI", 8), command=self._clear_console).pack(side="right")

    def _section_title(self, parent, text):
        tk.Label(parent, text=text, bg=self.PANEL, fg=self.CYAN, font=("Segoe UI", 8.5, "bold")).pack(anchor="w", pady=(8, 2))

    # ---------------- Callbacks UI ----------------
    def _reconnect_mqtt(self):
        ch = sanitize_channel(self.channel_var.get())
        self.channel_var.set(ch)
        self.engine.connect_mqtt(channel=ch, broker_name=self.broker_var.get())

    def _canvas_to_latlon(self, x_px, y_px):
        w = max(1, self.canvas.winfo_width())
        h = max(1, self.canvas.winfo_height())
        x_m = (x_px - w / 2.0) / max(0.05, self._view_scale)
        y_m = -(y_px - h / 2.0) / max(0.05, self._view_scale)
        return xy_to_latlon(self._view_ref_lat, self._view_ref_lon, x_m, y_m)

    def _on_canvas_click(self, event):
        lat, lon = self._canvas_to_latlon(event.x, event.y)
        with self.engine._lock:
            # Elegir la oveja más cercana al clic
            best_i = 0
            best_d = float("inf")
            for i, s in enumerate(self.engine.sheep):
                d = haversine_m(lat, lon, s.true_lat, s.true_lon)
                if d < best_d:
                    best_d = d
                    best_i = i
            self._drag_sheep_idx = best_i
            self.engine.sheep[best_i].true_lat = lat
            self.engine.sheep[best_i].true_lon = lon

    def _on_canvas_drag(self, event):
        lat, lon = self._canvas_to_latlon(event.x, event.y)
        with self.engine._lock:
            if 0 <= self._drag_sheep_idx < len(self.engine.sheep):
                self.engine.sheep[self._drag_sheep_idx].true_lat = lat
                self.engine.sheep[self._drag_sheep_idx].true_lon = lon

    def _apply_shape_quick(self, shape):
        names = {
            "rectangle": "Recinto Rectangular",
            "triangle": "Recinto Triangular",
            "hexagon": "Recinto Hexagonal",
            "l_shape": "Recinto en L",
            "circle": "Recinto Circular",
        }
        with self.engine._lock:
            c_lat, c_lon = self.engine.fence_lat, self.engine.fence_lon
            enc = normalize_enclosure(
                {
                    "name": names.get(shape, "Recinto"),
                    "type": "circle" if shape == "circle" else "polygon",
                    "shape": shape,
                    "center_lat": c_lat,
                    "center_lon": c_lon,
                    "radius_m": 55.0,
                    "width_m": 100.0,
                    "height_m": 74.0,
                }
            )
            self.engine.active_enclosure = enc
            self.engine.transfer_active = False
            self.engine.target_enclosure = None
            self.engine._reposition_flock_inside(enc)
        self.engine.emit_log("VALLA", f"Forma de recinto cambiada a {enc['name']} ({shape})")

    def _regroup_flock(self):
        with self.engine._lock:
            self.engine.regroup_until = time.time() + 10.0
            fc_lat, fc_lon = self.engine._get_flock_centroid_true()
        self.engine.publish_mesh_message(
            "C1", "TODOS", "COHESION", "Reagrupando el conjunto de ovejas por malla Internet",
            extra={"target_lat": round(fc_lat, 6), "target_lon": round(fc_lon, 6)}
        )

    def _test_mesh(self):
        self.engine.publish_mesh_message("C1", "TODOS", "MESH_TEST", "Pulso manual entre collares a través de Internet")

    def _center_sheep(self):
        with self.engine._lock:
            self.engine.transfer_active = False
            self.engine.target_enclosure = None
            self.engine._reposition_flock_inside(self.engine.active_enclosure)
        self.engine.emit_log("VALLA", "Conjunto devuelto al centro del recinto")

    def _force_escape(self):
        with self.engine._lock:
            self.engine.transfer_active = False
            self.engine.target_enclosure = None
            s = self.engine.sheep[-1]
            s.true_lat, s.true_lon = xy_to_latlon(self.engine.fence_lat, self.engine.fence_lon, self.engine.fence_radius_m + 15.0, 8.0)
        self.engine.emit_log("VALLA", f"Simulación de fuga de {s.collar_id}")

    def _toggle_auto_graze(self):
        self.engine.auto_graze = self.auto_graze_var.get()

    def _toggle_sound(self):
        self.engine.sound_enabled = self.sound_var.get()

    def _on_gps_env_change(self):
        env = self.gps_env_var.get()
        with self.engine._lock:
            self.engine.gps_env = env
            self.engine.exp1_samples.clear()
        self.engine.emit_log("EXP1", f"Entorno GPS -> {GPS_ENV_PROFILES[env]['label']}")

    def _reset_exp1(self):
        with self.engine._lock:
            self.engine.exp1_samples.clear()
        self.engine.emit_log("EXP1", "Muestras Experimento 1 reiniciadas")

    def _export_exp1_csv(self):
        with self.engine._lock:
            rows = list(self.engine.exp1_samples)
        if not rows:
            messagebox.showinfo("Experimento 1", "Aún no hay muestras GPS registradas.")
            return
        path = filedialog.asksaveasfilename(
            initialdir=self.base_dir,
            initialfile=f"E1_{self.engine.gps_env}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
        )
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Hora", "Entorno", "Latitud", "Longitud", "X_m", "Y_m", "Error_m", "Satelites", "HDOP"])
            for r in rows:
                writer.writerow([r["time"], r["env"], f"{r['lat']:.6f}", f"{r['lon']:.6f}", f"{r['x']:.2f}", f"{r['y']:.2f}", f"{r['error_m']:.2f}", r["sats"], r["hdop"]])
        self.engine.emit_log("EXP1", f"Exportado CSV Exp.1 ({len(rows)} filas)")

    def _on_net_place_change(self):
        pl = self.net_place_var.get()
        with self.engine._lock:
            self.engine.net_place = pl
        self.engine.emit_log("EXP2", f"Lugar cobertura -> {NET_PLACE_PROFILES[pl]['label']}")

    def _on_interval_change(self):
        iv = int(self.interval_var.get())
        with self.engine._lock:
            self.engine.interval_s = iv
            self.engine.last_periodic_tx = time.time()
        pm = self.engine.get_power_metrics()
        self.engine.emit_log("EXP3", f"Intervalo -> {iv}s | P={pm['p_media_w']}W | Autonomía={pm['autonomy_h']}h")

    def _recharge_battery(self):
        with self.engine._lock:
            for s in self.engine.sheep:
                s.battery_pct = 100.0
            self.engine.energy_mwh_usb = 0.0
            self.engine.elapsed_s = 0.0
        self.engine.emit_log("EXP3", "Todos los collares recargados al 100%")

    def _open_log_file(self):
        try:
            os.startfile(self.log_path)
        except Exception as exc:
            messagebox.showerror("Error", str(exc))

    def _clear_console(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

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
        fl = s["flock"]
        tr = s["transfer"]
        cn = fl["corners"]
        ms = s["mesh"]

        if self.interval_var.get() != s["interval_s"]:
            self.interval_var.set(s["interval_s"])
        if self.gps_env_var.get() != s["gps_env"]:
            self.gps_env_var.set(s["gps_env"])
        if self.net_place_var.get() != s["net_place"]:
            self.net_place_var.set(s["net_place"])

        self.lbl_enclosure.configure(text=f"Recinto: {enc['name']} [{enc.get('shape', enc['type'])}]")
        self.lbl_flock.configure(
            text=f"Conjunto: {fl['count']} ovejas ({fl['inside_count']} dentro) | {fl['width_m']}×{fl['height_m']} m"
        )
        self.lbl_corners.configure(
            text=(
                f"↙ Izq-Abajo ({cn['izq_abajo']['id']}): {cn['izq_abajo']['lat']:.5f}, {cn['izq_abajo']['lon']:.5f}\n"
                f"↖ Izq-Arrib ({cn['izq_arriba']['id']}): {cn['izq_arriba']['lat']:.5f}, {cn['izq_arriba']['lon']:.5f}\n"
                f"↗ Der-Arrib ({cn['der_arriba']['id']}): {cn['der_arriba']['lat']:.5f}, {cn['der_arriba']['lon']:.5f}\n"
                f"↘ Der-Abajo ({cn['der_abajo']['id']}): {cn['der_abajo']['lat']:.5f}, {cn['der_abajo']['lon']:.5f}"
            )
        )
        last_ev = ms["recent_events"][0] if ms["recent_events"] else None
        last_txt = f"Últ: {last_ev['from_id']}→{last_ev['to_id']} [{last_ev['type']}] {last_ev['latency_ms']}ms" if last_ev else "Esperando malla..."
        self.lbl_mesh.configure(text=f"Mesh Internet TX:{ms['tx_count']} RX:{ms['rx_count']} | {last_txt}")

        st = fl["state"]
        if st == "TRASLADO_GUIADO" and tr["target_enclosure"]:
            self.status_banner.configure(
                text=f"🧭 TRASLADO CONJUNTO → '{tr['target_enclosure']['name']}' ({tr['progress_pct']:.0f}% · {tr['dist_rem_m']:.0f} m)",
                bg="#164e63",
                fg="#a5f3fc",
            )
        elif st == "DENTRO":
            self.status_banner.configure(text=f"✔ CONJUNTO DENTRO DE '{enc['name']}' ({fl['count']} ovejas)", bg="#14532d", fg="#bbf7d0")
        elif st == "AVISO_BORDE":
            self.status_banner.configure(text=f"⚠ AVISO BORDE EN EL CONJUNTO ({fl['warn_count']} cerca del límite)", bg="#78350f", fg="#fde68a")
        else:
            self.status_banner.configure(text=f"🚨 ¡ALARMA CONJUNTO: {fl['outside_count']} OVEJA(S) FUERA!", bg="#7f1d1d", fg="#fecaca")

        e1 = s["exp1"]
        self.lbl_exp1.configure(text=f"Sats:{s['sats']} HDOP:{s['hdop']:.2f} P50:{e1['p50']:.1f}m P95:{e1['p95']:.1f}m")
        self.lbl_exp2.configure(text=f"{s['network_type']} CSQ:{s['csq']}/31 OK:{s['exp2_ok']}/{s['exp2_sent']} ({s['exp2_pct']}%)")
        pm = s["power"]
        self.lbl_exp3.configure(text=f"Bat:{s['battery_pct']:.1f}% ({pm['voltage_v']}V) P:{pm['p_media_w']}W Aut:{pm['autonomy_h']}h")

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
        fl = s["flock"]
        tr = s["transfer"]
        tgt = tr["target_enclosure"] if tr["active"] else None

        lats = [enc["center_lat"]] + [sh["lat"] for sh in s["sheep"]]
        lons = [enc["center_lon"]] + [sh["lon"] for sh in s["sheep"]]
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

        max_extent = max(65.0, enc["radius_m"] * 1.35)
        for la, lo in zip(lats, lons):
            dx, dy = latlon_to_xy(ref_lat, ref_lon, la, lo)
            max_extent = max(max_extent, abs(dx) + 32.0, abs(dy) + 32.0)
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

        # Recinto activo y destino
        if tr["active"]:
            self._draw_enclosure_shape(c, enc, ref_lat, ref_lon, cx, cy, scale, outline="#64748b", width=2, dash=(5, 4))
            self._draw_enclosure_shape(c, tgt, ref_lat, ref_lon, cx, cy, scale, outline="#22d3ee", width=3)
            sx, sy = latlon_to_xy(ref_lat, ref_lon, tr["start_lat"], tr["start_lon"])
            tx, ty = latlon_to_xy(ref_lat, ref_lon, tgt["center_lat"], tgt["center_lon"])
            c.create_line(cx + sx * scale, cy - sy * scale, cx + tx * scale, cy - ty * scale, fill="#38bdf8", width=2, dash=(6, 4), arrow=tk.LAST)
        else:
            fc = self.GREEN if fl["state"] == "DENTRO" else (self.AMBER if fl["state"] == "AVISO_BORDE" else self.RED)
            self._draw_enclosure_shape(c, enc, ref_lat, ref_lon, cx, cy, scale, outline=fc, width=3)

        # Polígono del CONJUNTO (4 esquinas: izq_abajo -> izq_arriba -> der_arriba -> der_abajo)
        quad_px = []
        for qla, qlo in fl["quad"]:
            qx, qy = latlon_to_xy(ref_lat, ref_lon, qla, qlo)
            quad_px.extend([cx + qx * scale, cy - qy * scale])
        if len(quad_px) >= 6:
            c.create_polygon(*quad_px, outline="#facc15", fill="", width=2, dash=(4, 3))

        # Enlaces activos de intercomunicación Mesh por Internet (morado)
        for lk in s["mesh"]["active_links"]:
            fx, fy = latlon_to_xy(ref_lat, ref_lon, lk["from_lat"], lk["from_lon"])
            tx, ty = latlon_to_xy(ref_lat, ref_lon, lk["to_lat"], lk["to_lon"])
            c.create_line(cx + fx * scale, cy - fy * scale, cx + tx * scale, cy - ty * scale, fill="#e879f9", width=1.6, dash=(3, 3))

        # Ovejas individuales
        corner_ids = {
            fl["corners"]["izq_abajo"]["id"]: "SO",
            fl["corners"]["izq_arriba"]["id"]: "NO",
            fl["corners"]["der_arriba"]["id"]: "NE",
            fl["corners"]["der_abajo"]["id"]: "SE",
        }
        for sh in s["sheep"]:
            mx, my = latlon_to_xy(ref_lat, ref_lon, sh["lat"], sh["lon"])
            px, py = cx + mx * scale, cy - my * scale
            col = self.CYAN if tr["active"] else (self.GREEN if sh["state"] == "DENTRO" else (self.AMBER if sh["state"] == "AVISO_BORDE" else self.RED))
            r_dot = 6 if sh["id"] in corner_ids else 4.5
            c.create_oval(px - r_dot, py - r_dot, px + r_dot, py + r_dot, fill=col, outline="#facc15" if sh["id"] in corner_ids else "white", width=1.5)
            tag = f"{sh['id']}({corner_ids[sh['id']]})" if sh["id"] in corner_ids else sh["id"]
            c.create_text(px, py - 12, text=tag, fill="#fef08a" if sh["id"] in corner_ids else "#e2e8f0", font=("Segoe UI", 7.5, "bold"))

        c.create_text(
            8, h - 10, anchor="w",
            text=f"Amarillo=Conjunto 4 esquinas | Morado=Mesh Internet | Cuadrícula={step_m}m",
            fill=self.MUTED, font=("Segoe UI", 8)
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
    time.sleep(15.0)
    snap = engine.get_snapshot()
    was_connected = engine.mqtt_connected
    print(
        f"HEADLESS_RESULT connected={was_connected} flock_count={snap['flock']['count']} "
        f"shape={snap['enclosure'].get('shape')} enclosure={snap['enclosure']['name']} "
        f"mesh_rx={snap['mesh']['rx_count']} state={snap['fence_state']}"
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
