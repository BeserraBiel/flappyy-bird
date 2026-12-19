"""Motor puro de avaliação de alertas com limiares aviso/crítico, histerese e tempo mínimo."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .models import OverviewExtras, Snapshot

ALERT_LEVEL_NORMAL = "normal"
ALERT_LEVEL_WARN = "warn"
ALERT_LEVEL_CRITICAL = "critical"

MAX_ALERT_HISTORY = 100


def default_alert_rules() -> dict[str, dict[str, Any]]:
    """Regras padrão sensatas (temperaturas sempre em °C internamente)."""
    return {
        "cpu_temp": {
            "label": "CPU Temperatura",
            "unit": "°C",
            "card": "cpu",
            "warn": 80.0,
            "critical": 90.0,
            "hysteresis": 3.0,
            "min_duration_s": 5.0,
            "enabled": True,
        },
        "gpu_temp": {
            "label": "GPU RX 7600 Temperatura",
            "unit": "°C",
            "card": "gpu",
            "warn": 80.0,
            "critical": 95.0,
            "hysteresis": 3.0,
            "min_duration_s": 5.0,
            "enabled": True,
        },
        "gpu_hotspot": {
            "label": "GPU RX 7600 Hotspot",
            "unit": "°C",
            "card": "gpu",
            "warn": 90.0,
            "critical": 105.0,
            "hysteresis": 3.0,
            "min_duration_s": 5.0,
            "enabled": True,
        },
        "storage_temp": {
            "label": "Armazenamento Temperatura",
            "unit": "°C",
            "card": "storage",
            "warn": 60.0,
            "critical": 70.0,
            "hysteresis": 2.0,
            "min_duration_s": 5.0,
            "enabled": True,
        },
        "storage_used": {
            "label": "Armazenamento Uso",
            "unit": "%",
            "card": "storage",
            "warn": 85.0,
            "critical": 95.0,
            "hysteresis": 1.0,
            "min_duration_s": 5.0,
            "enabled": True,
        },
        "cpu_load": {
            "label": "CPU Carga",
            "unit": "%",
            "card": "cpu",
            "warn": 90.0,
            "critical": 98.0,
            "hysteresis": 3.0,
            "min_duration_s": 5.0,
            "enabled": True,
        },
        "gpu_load": {
            "label": "GPU Carga",
            "unit": "%",
            "card": "gpu",
            "warn": 90.0,
            "critical": 98.0,
            "hysteresis": 3.0,
            "min_duration_s": 5.0,
            "enabled": True,
        },
        "ram_load": {
            "label": "Memória RAM Uso",
            "unit": "%",
            "card": "ram",
            "warn": 90.0,
            "critical": 98.0,
            "hysteresis": 2.0,
            "min_duration_s": 5.0,
            "enabled": True,
        },
    }


def validate_alert_thresholds(warn_val: float, crit_val: float) -> tuple[bool, str]:
    """Valida que os limites são finitos, não-negativos e ``aviso < crítico``."""
    if (
        isinstance(warn_val, bool)
        or isinstance(crit_val, bool)
        or not isinstance(warn_val, int | float)
        or not isinstance(crit_val, int | float)
        or not (math.isfinite(warn_val) and math.isfinite(crit_val))
    ):
        return False, "Os limites de aviso e crítico devem ser números válidos."
    if float(warn_val) < 0.0 or float(crit_val) <= 0.0:
        return False, "Os limites devem ser positivos."
    if float(warn_val) >= float(crit_val):
        return False, f"O limite de aviso ({warn_val:g}) deve ser menor que o crítico ({crit_val:g})."
    return True, ""


def sanitize_alert_rules(raw: Any) -> dict[str, dict[str, Any]]:
    """Normaliza mapa de regras de alerta, restaurando padrões em entradas inválidas."""
    defaults = default_alert_rules()
    if not isinstance(raw, Mapping):
        return defaults
    out: dict[str, dict[str, Any]] = {}
    for key, def_rule in defaults.items():
        cand = raw.get(key)
        rule = dict(def_rule)
        if isinstance(cand, Mapping):
            w = cand.get("warn", def_rule["warn"])
            c = cand.get("critical", def_rule["critical"])
            ok, _ = validate_alert_thresholds(w, c)
            if ok:
                rule["warn"] = float(w)
                rule["critical"] = float(c)
            hyst = cand.get("hysteresis", def_rule["hysteresis"])
            if not isinstance(hyst, bool) and isinstance(hyst, int | float) and 0.0 <= hyst <= 30.0:
                rule["hysteresis"] = float(hyst)
            dur = cand.get("min_duration_s", def_rule["min_duration_s"])
            if not isinstance(dur, bool) and isinstance(dur, int | float) and 0.0 <= dur <= 120.0:
                rule["min_duration_s"] = float(dur)
            en = cand.get("enabled", def_rule["enabled"])
            if isinstance(en, bool):
                rule["enabled"] = en
        out[key] = rule
    return out


@dataclass(frozen=True)
class ActiveAlert:
    """Alerta ativo no momento."""

    key: str
    label: str
    card: str
    level: str  # "warn" | "critical"
    value: float
    threshold: float
    unit: str
    since_ts: float


@dataclass(frozen=True)
class AlertHistoryEntry:
    """Evento registrado no histórico da sessão."""

    ts: float
    key: str
    label: str
    level: str  # "warn" | "critical"
    value: float
    unit: str


@dataclass(frozen=True)
class _SensorAlertTrack:
    level: str = ALERT_LEVEL_NORMAL
    warn_candidate_since: float | None = None
    crit_candidate_since: float | None = None
    active_since: float | None = None


@dataclass(frozen=True)
class AlertEngineState:
    """Estado imutável entre ciclos consecutivos de ``evaluate_alerts``."""

    tracks: dict[str, _SensorAlertTrack] = field(default_factory=dict)
    history: tuple[AlertHistoryEntry, ...] = ()


def extract_alert_metrics(
    snapshot: Snapshot | None,
    extras: OverviewExtras | None = None,
) -> dict[str, float | None]:
    """Extrai valores numéricos (sempre em °C ou %) para avaliação das regras de alerta."""
    ram_pct: float | None = extras.ram_load_pct if extras is not None else None
    if ram_pct is None and snapshot is not None and snapshot.ram_used_gb is not None:
        total = extras.ram_total_gb if (extras and extras.ram_total_gb) else 32.0
        if total > 0:
            ram_pct = (snapshot.ram_used_gb / total) * 100.0

    return {
        "cpu_temp": snapshot.cpu_temp if snapshot else None,
        "gpu_temp": snapshot.gpu_temp if snapshot else None,
        "gpu_hotspot": snapshot.gpu_hotspot if snapshot else None,
        "cpu_load": snapshot.cpu_load if snapshot else None,
        "gpu_load": snapshot.gpu_load if snapshot else None,
        "ram_load": ram_pct,
        "storage_temp": extras.storage_temp_c if extras else None,
        "storage_used": extras.storage_used_pct if extras else None,
    }


def evaluate_alerts(
    metrics_or_snapshot: Mapping[str, float | None] | Snapshot | None,
    rules: Mapping[str, Mapping[str, Any]],
    previous_state: AlertEngineState | None = None,
    *,
    now_ts: float | None = None,
    extras: OverviewExtras | None = None,
) -> tuple[list[ActiveAlert], AlertEngineState]:
    """Avalia alertas de forma 100% pura com tempo mínimo sustentado e histerese."""
    import time

    ts = float(time.time() if now_ts is None else now_ts)
    prev = previous_state or AlertEngineState()

    if isinstance(metrics_or_snapshot, Snapshot) or metrics_or_snapshot is None:
        metrics = extract_alert_metrics(metrics_or_snapshot, extras)
    else:
        metrics = dict(metrics_or_snapshot)

    new_tracks: dict[str, _SensorAlertTrack] = {}
    history_list = list(prev.history)
    active_alerts: list[ActiveAlert] = []

    for key, rule in rules.items():
        if not bool(rule.get("enabled", True)):
            continue
        raw_val = metrics.get(key)
        prev_track = prev.tracks.get(key, _SensorAlertTrack())

        if raw_val is None or isinstance(raw_val, bool) or not math.isfinite(raw_val):
            new_tracks[key] = prev_track
            continue

        val = float(raw_val)
        warn_th = float(rule["warn"])
        crit_th = float(rule["critical"])
        hyst = max(0.0, float(rule.get("hysteresis", 3.0)))
        min_dur = max(0.0, float(rule.get("min_duration_s", 5.0)))
        label = str(rule.get("label", key))
        unit = str(rule.get("unit", ""))
        card = str(rule.get("card", "other"))

        cur_level = prev_track.level
        warn_since = prev_track.warn_candidate_since
        crit_since = prev_track.crit_candidate_since
        active_since = prev_track.active_since

        # 1. Queda com histerese
        if cur_level == ALERT_LEVEL_CRITICAL and val < (crit_th - hyst):
            cur_level = ALERT_LEVEL_WARN if val >= (warn_th - hyst) else ALERT_LEVEL_NORMAL
            crit_since = None
            if cur_level == ALERT_LEVEL_NORMAL:
                warn_since = None
                active_since = None
        elif cur_level == ALERT_LEVEL_WARN and val < (warn_th - hyst):
            cur_level = ALERT_LEVEL_NORMAL
            warn_since = None
            crit_since = None
            active_since = None

        # 2. Subida sustentada por min_duration_s
        if val >= crit_th:
            if crit_since is None:
                crit_since = ts
            if (ts - crit_since) >= min_dur and cur_level != ALERT_LEVEL_CRITICAL:
                cur_level = ALERT_LEVEL_CRITICAL
                active_since = ts
                history_list.append(
                    AlertHistoryEntry(
                        ts=ts,
                        key=key,
                        label=label,
                        level=ALERT_LEVEL_CRITICAL,
                        value=val,
                        unit=unit,
                    )
                )
        else:
            crit_since = None

        if cur_level != ALERT_LEVEL_CRITICAL:
            if val >= warn_th:
                if warn_since is None:
                    warn_since = ts
                if (ts - warn_since) >= min_dur and cur_level == ALERT_LEVEL_NORMAL:
                    cur_level = ALERT_LEVEL_WARN
                    active_since = ts
                    history_list.append(
                        AlertHistoryEntry(
                            ts=ts,
                            key=key,
                            label=label,
                            level=ALERT_LEVEL_WARN,
                            value=val,
                            unit=unit,
                        )
                    )
            elif cur_level == ALERT_LEVEL_NORMAL:
                warn_since = None

        track = _SensorAlertTrack(
            level=cur_level,
            warn_candidate_since=warn_since,
            crit_candidate_since=crit_since,
            active_since=active_since,
        )
        new_tracks[key] = track

        if cur_level in (ALERT_LEVEL_WARN, ALERT_LEVEL_CRITICAL):
            active_alerts.append(
                ActiveAlert(
                    key=key,
                    label=label,
                    card=card,
                    level=cur_level,
                    value=val,
                    threshold=crit_th if cur_level == ALERT_LEVEL_CRITICAL else warn_th,
                    unit=unit,
                    since_ts=active_since if active_since is not None else ts,
                )
            )

    if len(history_list) > MAX_ALERT_HISTORY:
        history_list = history_list[-MAX_ALERT_HISTORY:]

    # Ordena críticos antes de avisos
    active_alerts.sort(key=lambda a: (0 if a.level == ALERT_LEVEL_CRITICAL else 1, a.label))
    return active_alerts, AlertEngineState(tracks=new_tracks, history=tuple(history_list))
