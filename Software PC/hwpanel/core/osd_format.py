"""Formatação pura compartilhada do texto de OSD (usada pelo OsdWorker e pela GUI)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from .models import Snapshot
from .units import format_temp as format_temp_unit

OSD_METRIC_KEYS: tuple[str, ...] = (
    "cpu_temp",
    "cpu_load",
    "cpu_power",
    "gpu_temp",
    "gpu_hotspot",
    "gpu_load",
    "gpu_clock",
    "gpu_power",
    "ram_used_gb",
)

OSD_METRIC_TO_CONFIG_ATTR: dict[str, str] = {
    "cpu_temp": "osd_show_cpu_temp",
    "cpu_load": "osd_show_cpu_load",
    "cpu_power": "osd_show_cpu_power",
    "gpu_temp": "osd_show_gpu_temp",
    "gpu_hotspot": "osd_show_gpu_hotspot",
    "gpu_load": "osd_show_gpu_load",
    "gpu_clock": "osd_show_gpu_clock",
    "gpu_power": "osd_show_gpu_power",
    "ram_used_gb": "osd_show_ram",
}


def _fmt_metric(value: float | None, pattern: str) -> str:
    """Formata valor numérico ou retorna ``'N/A'`` quando ausente/inválido."""
    if value is None or math.isnan(value) or math.isinf(value):
        return "N/A"
    return pattern.format(value)


def _fmt_temp_osd(value_c: float | None, temp_unit: str = "C") -> str:
    """Formata temperatura ASCII para RTSS (ex.: ``55C`` ou ``131F``), ``N/A`` se ausente."""
    if value_c is None or math.isnan(value_c) or math.isinf(value_c):
        return "N/A"
    return format_temp_unit(value_c, unit=temp_unit, decimals=0, ascii_only=True).replace(" ", "")


def get_enabled_osd_metrics(config: Any) -> tuple[str, ...]:
    """Extrai a tupla ordenada de chaves de métricas habilitadas em ``HwPanelConfig``."""
    return tuple(
        key for key, attr in OSD_METRIC_TO_CONFIG_ATTR.items() if bool(getattr(config, attr, False))
    )


def format_osd_text_from_metrics(
    snapshot: Snapshot | None,
    metrics: Sequence[str],
    separator: str = " | ",
    *,
    temp_unit: str = "C",
) -> str:
    """Formata texto puro resiliente para o RTSS a partir de uma lista explícita de métricas."""
    enabled = set(metrics)
    sections: list[str] = []

    if enabled & {"cpu_temp", "cpu_load", "cpu_power"}:
        cpu_parts = ["CPU"]
        if "cpu_temp" in enabled:
            cpu_parts.append(_fmt_temp_osd(snapshot.cpu_temp if snapshot else None, temp_unit))
        if "cpu_load" in enabled:
            cpu_parts.append(_fmt_metric(snapshot.cpu_load if snapshot else None, "{:.0f}%"))
        if "cpu_power" in enabled:
            cpu_parts.append(_fmt_metric(snapshot.cpu_power if snapshot else None, "{:.0f}W"))
        sections.append(" ".join(cpu_parts))

    if enabled & {"gpu_temp", "gpu_hotspot", "gpu_load", "gpu_clock", "gpu_power"}:
        gpu_parts = ["GPU"]
        if "gpu_temp" in enabled:
            gpu_parts.append(_fmt_temp_osd(snapshot.gpu_temp if snapshot else None, temp_unit))
        if "gpu_hotspot" in enabled:
            hs_val = _fmt_temp_osd(snapshot.gpu_hotspot if snapshot else None, temp_unit)
            gpu_parts.append(f"(HS {hs_val})")
        if "gpu_load" in enabled:
            gpu_parts.append(_fmt_metric(snapshot.gpu_load if snapshot else None, "{:.0f}%"))
        if "gpu_clock" in enabled:
            gpu_parts.append(_fmt_metric(snapshot.gpu_clock if snapshot else None, "{:.0f}MHz"))
        if "gpu_power" in enabled:
            gpu_parts.append(_fmt_metric(snapshot.gpu_power if snapshot else None, "{:.0f}W"))
        sections.append(" ".join(gpu_parts))

    if "ram_used_gb" in enabled or "ram" in enabled:
        ram_val = _fmt_metric(snapshot.ram_used_gb if snapshot else None, "{:.1f}GB")
        sections.append(f"RAM {ram_val}")

    return separator.join(sections)


def format_osd_text(snapshot: Snapshot | None, config: Any) -> str:
    """Formata texto puro resiliente para o RTSS respeitando flags e ``temp_unit`` da config."""
    metrics = get_enabled_osd_metrics(config)
    separator = str(getattr(config, "osd_separator", " | "))
    temp_unit = str(getattr(config, "temp_unit", "C"))
    return format_osd_text_from_metrics(
        snapshot,
        metrics,
        separator=separator,
        temp_unit=temp_unit,
    )


__all__ = [
    "OSD_METRIC_KEYS",
    "OSD_METRIC_TO_CONFIG_ATTR",
    "format_osd_text",
    "format_osd_text_from_metrics",
    "get_enabled_osd_metrics",
]
