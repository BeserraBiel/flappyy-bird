"""Modelos imutáveis do contrato comum do HwPanel."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

VALID_SENSOR_KINDS: tuple[str, ...] = (
    "temperature",
    "load",
    "power",
    "voltage",
    "clock",
    "fan",
    "data",
    "throughput",
    "other",
)


class BackendStatus(Enum):
    """Estados operacionais padronizados de um backend."""

    STARTING = "starting"
    OK = "ok"
    DISCONNECTED = "disconnected"
    ERROR = "error"


@dataclass(frozen=True)
class BackendHealth:
    """Estado de saúde reportado por qualquer backend."""

    status: BackendStatus
    message: str = ""
    last_ok_ts: float | None = None


@dataclass(frozen=True)
class Snapshot:
    """Leitura pontual consolidada de telemetria leve (ciclo de 1 s)."""

    ts: float
    cpu_temp: float | None
    cpu_load: float | None
    cpu_power: float | None
    gpu_temp: float | None
    gpu_hotspot: float | None
    gpu_load: float | None
    gpu_clock: float | None
    gpu_power: float | None
    ram_used_gb: float | None


@dataclass(frozen=True)
class SensorItem:
    """Sensor individual na árvore completa de hardware (aba Hardware)."""

    id: str
    name: str
    kind: str  # temperature, load, power, voltage, clock, fan, data, throughput, other
    value: float | None
    min: float | None
    max: float | None
    unit: str


@dataclass(frozen=True)
class HardwareNode:
    """Nó recursivo de dispositivo/sub-dispositivo na árvore completa do LHM."""

    id: str
    name: str
    hw_type: str
    sensors: tuple[SensorItem, ...]
    children: tuple[HardwareNode, ...] = ()


@dataclass(frozen=True)
class OverviewExtras:
    """Métricas complementares leves para os cartões do Overview (ciclo de 1 s)."""

    cpu_clock_mhz: float | None = None
    gpu_vram_used_gb: float | None = None
    gpu_vram_total_gb: float | None = None
    igpu_name: str | None = None
    igpu_load: float | None = None
    igpu_temp: float | None = None
    igpu_vram_used_gb: float | None = None
    ram_total_gb: float | None = None
    ram_load_pct: float | None = None
    storage_used_pct: float | None = None
    storage_temp_c: float | None = None
    storage_name: str | None = None
    net_down_mbps: float | None = None
    net_up_mbps: float | None = None
    net_name: str | None = None
    battery_pct: float | None = None
