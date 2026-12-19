"""Backend de sensores térmicos, carga, clock e consumo via LibreHardwareMonitorLib."""

from __future__ import annotations

import atexit
import logging
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

from core.interfaces import SensorBackend
from core.models import (
    BackendHealth,
    BackendStatus,
    HardwareNode,
    OverviewExtras,
    SensorItem,
    Snapshot,
)
from core.paths import get_libs_dir
from core.state import StateStore

logger = logging.getLogger(__name__)

DEFAULT_LIBS_DIR = get_libs_dir()
DEFAULT_GPU_NAME_FILTER = "RX 7600"
DOTNET_RUNTIME_ENV_VAR = "HWPANEL_DOTNET_RUNTIME"
BACKOFF_SCHEDULE_S: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0)

# TODO: Confirmar nomes exatos com saída real de tools/dump_sensors.py no Ryzen 7 5700G + RX 7600.
# Candidatos ordenados por prioridade (o primeiro presente com valor numérico válido vence).
CPU_TEMP_CANDIDATES: tuple[str, ...] = (
    "Core (Tctl/Tdie)",
    "CPU Package",  # TODO: fallback caso LHM exponha Package em vez de Tctl/Tdie
    "Core (Tdie)",  # TODO: fallback caso LHM exponha apenas Tdie
)
CPU_LOAD_CANDIDATES: tuple[str, ...] = ("CPU Total",)
CPU_POWER_CANDIDATES: tuple[str, ...] = (
    "Package",
    "CPU Package",  # TODO: fallback para variações de versão do LHM
)

# TODO: Confirmar nomes exatos dos sensores GpuAmd da Gigabyte Radeon RX 7600 via dump_sensors.py.
GPU_TEMP_CANDIDATES: tuple[str, ...] = ("GPU Core", "Core")
GPU_HOTSPOT_CANDIDATES: tuple[str, ...] = ("GPU Hot Spot", "Hot Spot", "GPU Hotspot")
GPU_LOAD_CANDIDATES: tuple[str, ...] = ("GPU Core", "Core")
GPU_CLOCK_CANDIDATES: tuple[str, ...] = ("GPU Core", "Core")
GPU_POWER_CANDIDATES: tuple[str, ...] = ("GPU Package", "GPU Total", "Package")

# TODO: Confirmar nome do hardware e sensor de RAM física (XPG D35) via dump_sensors.py.
RAM_USED_CANDIDATES: tuple[str, ...] = ("Memory Used",)

_GPU_HARDWARE_TYPES: frozenset[str] = frozenset({"gpuamd", "gpunvidia", "gpuintel"})
STORAGE_MIN_UPDATE_INTERVAL_S = 5.0


def sensor_type_to_kind_and_unit(sensor_type: str) -> tuple[str, str]:
    """Mapeia SensorType do LHM para ``(kind_canonico, unidade)``."""
    norm = sensor_type.strip().lower()
    mapping: dict[str, tuple[str, str]] = {
        "temperature": ("temperature", "°C"),
        "load": ("load", "%"),
        "power": ("power", "W"),
        "voltage": ("voltage", "V"),
        "clock": ("clock", "MHz"),
        "fan": ("fan", "RPM"),
        "data": ("data", "GB"),
        "smalldata": ("data", "MB"),
        "throughput": ("throughput", "KB/s"),
    }
    return mapping.get(norm, ("other", ""))


def map_records_to_overview_extras(
    records: Iterable[RecordInput],
    gpu_name_filter: str = DEFAULT_GPU_NAME_FILTER,
) -> OverviewExtras:
    """Extrai métricas secundárias leves para os cartões do Overview."""
    gpu_filter_norm = gpu_name_filter.strip().lower()

    cpu_clocks: list[float] = []
    gpu_vram_used_mb: float | None = None
    gpu_vram_total_mb: float | None = None
    igpu_name: str | None = None
    igpu_load: float | None = None
    igpu_temp: float | None = None
    igpu_vram_mb: float | None = None

    ram_used_gb: float | None = None
    ram_avail_gb: float | None = None
    ram_load_pct: float | None = None

    storage_best_pct: float | None = None
    storage_best_name: str | None = None
    storage_temp: float | None = None

    net_down_bps: float | None = None
    net_up_bps: float | None = None
    net_name: str | None = None
    battery_pct: float | None = None

    for rec in records:
        hw_type, hw_name, s_type, s_name, val = _unpack_record(rec)
        if val is None:
            continue
        ht = hw_type.lower()
        hn = hw_name.lower()
        st = s_type.lower()
        sn = s_name.lower()

        if ht == "cpu" and st == "clock" and ("core" in sn or "cpu" in sn) and "bus" not in sn:
            cpu_clocks.append(val)
        elif ht in _GPU_HARDWARE_TYPES:
            if gpu_filter_norm and gpu_filter_norm in hn:
                if st in ("smalldata", "data") and "memory used" in sn and "d3d" not in sn:
                    gpu_vram_used_mb = val * 1024.0 if st == "data" else val
                elif st in ("smalldata", "data") and "memory total" in sn:
                    gpu_vram_total_mb = val * 1024.0 if st == "data" else val
            else:
                igpu_name = hw_name
                if st == "load" and "core" in sn:
                    igpu_load = val
                elif st == "temperature" and "core" in sn:
                    igpu_temp = val
                elif st in ("smalldata", "data") and ("memory used" in sn or "dedicated" in sn):
                    igpu_vram_mb = val * 1024.0 if st == "data" else val
        elif ht == "memory" and "virtual" not in hn:
            if st == "data" and sn == "memory used":
                ram_used_gb = val
            elif st == "data" and sn == "memory available":
                ram_avail_gb = val
            elif st == "load" and sn == "memory":
                ram_load_pct = val
        elif ht == "storage":
            if st == "load" and "used space" in sn:
                if storage_best_pct is None or val > storage_best_pct:
                    storage_best_pct = val
                    storage_best_name = hw_name
            elif st == "temperature" and (storage_temp is None or val > storage_temp):
                storage_temp = val
        elif ht == "network":
            if st == "throughput":
                if "download" in sn and (net_down_bps is None or val > net_down_bps):
                    net_down_bps = val
                    net_name = hw_name
                elif "upload" in sn and (net_up_bps is None or val > net_up_bps):
                    net_up_bps = val
                    if net_name is None:
                        net_name = hw_name
        elif ht == "battery" and st == "level":
            battery_pct = val

    ram_total = (
        (ram_used_gb + ram_avail_gb)
        if (ram_used_gb is not None and ram_avail_gb is not None)
        else None
    )
    if ram_load_pct is None and ram_used_gb is not None and ram_total and ram_total > 0:
        ram_load_pct = (ram_used_gb / ram_total) * 100.0

    return OverviewExtras(
        cpu_clock_mhz=(sum(cpu_clocks) / len(cpu_clocks)) if cpu_clocks else None,
        gpu_vram_used_gb=(gpu_vram_used_mb / 1024.0) if gpu_vram_used_mb is not None else None,
        gpu_vram_total_gb=(gpu_vram_total_mb / 1024.0) if gpu_vram_total_mb is not None else None,
        igpu_name=igpu_name,
        igpu_load=igpu_load,
        igpu_temp=igpu_temp,
        igpu_vram_used_gb=(igpu_vram_mb / 1024.0) if igpu_vram_mb is not None else None,
        ram_total_gb=ram_total,
        ram_load_pct=ram_load_pct,
        storage_used_pct=storage_best_pct,
        storage_temp_c=storage_temp,
        storage_name=storage_best_name,
        # LHM reporta Throughput em Bytes/s
        net_down_mbps=((net_down_bps * 8.0) / 1_000_000.0) if net_down_bps is not None else None,
        net_up_mbps=((net_up_bps * 8.0) / 1_000_000.0) if net_up_bps is not None else None,
        net_name=net_name,
        battery_pct=battery_pct,
    )


class SensorRecordLike(Protocol):
    """Protocolo duck-typed para registros aceitos pelo mapeador puro."""

    @property
    def hardware_type(self) -> Any: ...

    @property
    def hardware_name(self) -> str: ...

    @property
    def sensor_type(self) -> Any: ...

    @property
    def sensor_name(self) -> str: ...

    @property
    def value(self) -> float | int | None: ...


@dataclass(frozen=True)
class SensorRecord:
    """Registro plano de leitura de um sensor individual do LibreHardwareMonitor."""

    hardware_type: str
    hardware_name: str
    sensor_type: str
    sensor_name: str
    value: float | None
    min_value: float | None = None
    max_value: float | None = None
    parent_hardware_name: str | None = None


@dataclass(frozen=True)
class HardwareNodeDump:
    """Nó da árvore de hardware/sub-hardware para inspeção diagnóstica."""

    hardware_type: str
    hardware_name: str
    parent_hardware_name: str | None
    depth: int
    sensors: tuple[SensorRecord, ...]


RecordInput = SensorRecord | SensorRecordLike | tuple[Any, str, Any, str, float | int | None]


def empty_snapshot(ts: float | None = None) -> Snapshot:
    """Cria um Snapshot com todos os campos de telemetria preenchidos como None."""
    return Snapshot(
        ts=time.time() if ts is None else float(ts),
        cpu_temp=None,
        cpu_load=None,
        cpu_power=None,
        gpu_temp=None,
        gpu_hotspot=None,
        gpu_load=None,
        gpu_clock=None,
        gpu_power=None,
        ram_used_gb=None,
    )


def _enum_to_str(value: Any) -> str:
    """Normaliza enums .NET, enums Python ou strings para o nome curto do tipo."""
    if hasattr(value, "ToString"):
        raw = str(value.ToString())
    elif isinstance(value, Enum):
        raw = str(value.name)
    else:
        raw = str(value)

    if "." in raw and raw.startswith(("HardwareType.", "SensorType.")):
        return raw.rsplit(".", 1)[-1]
    return raw.strip()


def _coerce_float(raw: Any) -> float | None:
    """Converte valor numérico (ou System.Nullable<Single>) para float finito ou None."""
    if raw is None:
        return None
    if hasattr(raw, "HasValue"):
        if not raw.HasValue:
            return None
        raw = raw.Value
    try:
        numeric = float(raw)
    except (TypeError, ValueError):
        return None
    if math.isnan(numeric) or math.isinf(numeric):
        return None
    return numeric


def _unpack_record(record: RecordInput) -> tuple[str, str, str, str, float | None]:
    """Extrai (hw_type, hw_name, sensor_type, sensor_name, value) de objeto ou tupla."""
    if isinstance(record, tuple):
        hw_type, hw_name, s_type, s_name, val = record
    else:
        hw_type = record.hardware_type
        hw_name = record.hardware_name
        s_type = record.sensor_type
        s_name = record.sensor_name
        val = record.value

    return (
        _enum_to_str(hw_type),
        str(hw_name).strip(),
        _enum_to_str(s_type),
        str(s_name).strip(),
        _coerce_float(val),
    )


def _pick_sensor_value(
    entries: Sequence[tuple[str, str, float | None]],
    expected_sensor_type: str,
    candidates: Sequence[str],
) -> float | None:
    """Seleciona o primeiro candidato (por ordem de prioridade) com valor numérico válido."""
    expected_type_norm = expected_sensor_type.lower()
    for candidate in candidates:
        cand_norm = candidate.lower()
        for sensor_type, sensor_name, value in entries:
            if (
                sensor_type.lower() == expected_type_norm
                and sensor_name.lower() == cand_norm
                and value is not None
            ):
                return value
    return None


def map_sensor_records_to_snapshot(
    records: Iterable[RecordInput],
    ts: float,
    gpu_name_filter: str = DEFAULT_GPU_NAME_FILTER,
) -> Snapshot:
    """Mapeia registros planos de sensores do LHM em um Snapshot imutável.

    Filtra estritamente a GPU dedicada cujo nome contenha ``gpu_name_filter``
    (case-insensitive), ignorando iGPUs integradas (ex.: Radeon Vega do Ryzen 7 5700G).
    """
    gpu_filter_norm = gpu_name_filter.strip().lower()

    cpu_entries: list[tuple[str, str, float | None]] = []
    gpu_entries: list[tuple[str, str, float | None]] = []
    ram_entries: list[tuple[str, str, float | None]] = []

    for rec in records:
        hw_type, hw_name, sensor_type, sensor_name, value = _unpack_record(rec)
        hw_type_norm = hw_type.lower()
        hw_name_norm = hw_name.lower()

        if hw_type_norm == "cpu":
            cpu_entries.append((sensor_type, sensor_name, value))
        elif (
            gpu_filter_norm
            and hw_type_norm in _GPU_HARDWARE_TYPES
            and gpu_filter_norm in hw_name_norm
        ):
            gpu_entries.append((sensor_type, sensor_name, value))
        elif hw_type_norm == "memory" and "virtual" not in hw_name_norm:
            ram_entries.append((sensor_type, sensor_name, value))

    return Snapshot(
        ts=float(ts),
        cpu_temp=_pick_sensor_value(cpu_entries, "Temperature", CPU_TEMP_CANDIDATES),
        cpu_load=_pick_sensor_value(cpu_entries, "Load", CPU_LOAD_CANDIDATES),
        cpu_power=_pick_sensor_value(cpu_entries, "Power", CPU_POWER_CANDIDATES),
        gpu_temp=_pick_sensor_value(gpu_entries, "Temperature", GPU_TEMP_CANDIDATES),
        gpu_hotspot=_pick_sensor_value(gpu_entries, "Temperature", GPU_HOTSPOT_CANDIDATES),
        gpu_load=_pick_sensor_value(gpu_entries, "Load", GPU_LOAD_CANDIDATES),
        gpu_clock=_pick_sensor_value(gpu_entries, "Clock", GPU_CLOCK_CANDIDATES),
        gpu_power=_pick_sensor_value(gpu_entries, "Power", GPU_POWER_CANDIDATES),
        ram_used_gb=_pick_sensor_value(ram_entries, "Data", RAM_USED_CANDIDATES),
    )


def _walk_hardware_node(
    hw: Any,
    nodes: list[HardwareNodeDump],
    flat_records: list[SensorRecord],
    parent_name: str | None = None,
    depth: int = 0,
) -> None:
    """Executa Update() no nó IHardware e percorre recursivamente SubHardware."""
    hw.Update()
    hw_type = _enum_to_str(hw.HardwareType)
    hw_name = str(hw.Name)

    node_sensors: list[SensorRecord] = []
    for sensor in hw.Sensors or ():
        rec = SensorRecord(
            hardware_type=hw_type,
            hardware_name=hw_name,
            sensor_type=_enum_to_str(sensor.SensorType),
            sensor_name=str(sensor.Name),
            value=_coerce_float(sensor.Value),
            min_value=_coerce_float(getattr(sensor, "Min", None)),
            max_value=_coerce_float(getattr(sensor, "Max", None)),
            parent_hardware_name=parent_name,
        )
        node_sensors.append(rec)
        flat_records.append(rec)

    nodes.append(
        HardwareNodeDump(
            hardware_type=hw_type,
            hardware_name=hw_name,
            parent_hardware_name=parent_name,
            depth=depth,
            sensors=tuple(node_sensors),
        )
    )

    for sub_hw in hw.SubHardware or ():
        _walk_hardware_node(
            sub_hw,
            nodes=nodes,
            flat_records=flat_records,
            parent_name=hw_name,
            depth=depth + 1,
        )


def _load_lhm_computer_class(
    libs_dir: Path,
    dotnet_runtime: str | None = None,
) -> type[Any]:
    """Carrega LibreHardwareMonitorLib.dll (e HidSharp.dll se presente) via pythonnet."""
    resolved_dir = libs_dir.resolve()
    lhm_dll = resolved_dir / "LibreHardwareMonitorLib.dll"
    if not lhm_dll.is_file():
        raise FileNotFoundError(
            f"LibreHardwareMonitorLib.dll não encontrada em '{resolved_dir}'. "
            "Copie LibreHardwareMonitorLib.dll (e HidSharp.dll) da release oficial do "
            "LibreHardwareMonitor (.NET 4.7.2 recomendado) para 'hwpanel/libs/' e "
            "execute 'Unblock-File .\\libs\\*.dll' no PowerShell."
        )

    effective_runtime = (dotnet_runtime or os.environ.get(DOTNET_RUNTIME_ENV_VAR, "")).strip()
    import pythonnet

    if effective_runtime:
        current_info = pythonnet.get_runtime_info()
        if current_info is None:
            logger.info("Inicializando pythonnet com runtime '%s'.", effective_runtime)
            pythonnet.load(effective_runtime)
        else:
            logger.debug("Runtime pythonnet já carregado anteriormente: %s", current_info)

    import clr

    dir_str = str(resolved_dir)
    if dir_str not in sys.path:
        sys.path.insert(0, dir_str)

    hidsharp_dll = resolved_dir / "HidSharp.dll"
    if hidsharp_dll.is_file():
        clr.AddReference(str(hidsharp_dll))
    else:
        logger.debug("HidSharp.dll não encontrada em '%s'; seguindo apenas com LHM.", resolved_dir)

    clr.AddReference(str(lhm_dll))
    from LibreHardwareMonitor.Hardware import Computer  # type: ignore[import-not-found]

    return Computer


class LhmSensorBackend:
    """Implementação de SensorBackend usando LibreHardwareMonitorLib via pythonnet."""

    def __init__(
        self,
        libs_dir: Path | str | None = None,
        gpu_name_filter: str = DEFAULT_GPU_NAME_FILTER,
        dotnet_runtime: str | None = None,
        enable_all_hardware: bool = False,
        enable_storage: bool = False,
        enable_network: bool = False,
        computer_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._libs_dir = Path(libs_dir) if libs_dir is not None else get_libs_dir()
        self._gpu_name_filter = gpu_name_filter
        self._dotnet_runtime = dotnet_runtime
        self._enable_all_hardware = enable_all_hardware
        self._enable_storage = bool(enable_storage)
        self._enable_network = bool(enable_network)
        self._computer_factory = computer_factory

        self._computer: Any | None = None
        self._last_ok_ts: float | None = None
        self._last_storage_update_mono: float = 0.0
        self._last_extras: OverviewExtras = OverviewExtras()
        self._atexit_registered = False
        self._health = BackendHealth(
            status=BackendStatus.STARTING,
            message="Aguardando abertura do LibreHardwareMonitor.",
            last_ok_ts=None,
        )

    def open(self) -> None:
        """Carrega DLLs (se necessário) e abre instância Computer sem derrubar o processo."""
        if self._computer is not None:
            self.close()

        computer: Any | None = None
        try:
            if self._computer_factory is not None:
                computer = self._computer_factory()
            else:
                computer_cls = _load_lhm_computer_class(
                    self._libs_dir,
                    dotnet_runtime=self._dotnet_runtime,
                )
                computer = computer_cls()

            computer.IsCpuEnabled = True
            computer.IsGpuEnabled = True
            computer.IsMemoryEnabled = True
            if hasattr(computer, "IsStorageEnabled"):
                computer.IsStorageEnabled = bool(self._enable_storage)
            if hasattr(computer, "IsNetworkEnabled"):
                computer.IsNetworkEnabled = bool(self._enable_network)
            if hasattr(computer, "IsBatteryEnabled"):
                computer.IsBatteryEnabled = True

            if self._enable_all_hardware:
                for extra_attr in (
                    "IsMotherboardEnabled",
                    "IsControllerEnabled",
                    "IsStorageEnabled",
                    "IsNetworkEnabled",
                    "IsPsuEnabled",
                    "IsBatteryEnabled",
                ):
                    if hasattr(computer, extra_attr):
                        setattr(computer, extra_attr, True)

            computer.Open()
            self._computer = computer

            if not self._atexit_registered:
                atexit.register(self.close)
                self._atexit_registered = True

            now = time.time()
            self._last_ok_ts = now
            self._health = BackendHealth(
                status=BackendStatus.OK,
                message="LibreHardwareMonitor aberto com sucesso.",
                last_ok_ts=now,
            )
            logger.info("LibreHardwareMonitor inicializado (libs_dir=%s).", self._libs_dir)
        except Exception as exc:
            if computer is not None:
                try:
                    computer.Close()
                except Exception:
                    pass
            self._computer = None
            msg = (
                f"Falha ao abrir LibreHardwareMonitor: {exc}. "
                "Verifique se as DLLs estão desbloqueadas (Unblock-File .\\libs\\*.dll) "
                "e se a build (.NET 4.7.2 vs .NET 8+) corresponde ao runtime configurado."
            )
            if isinstance(exc, FileNotFoundError):
                msg = str(exc)
            logger.error("%s", msg)
            self._health = BackendHealth(
                status=BackendStatus.ERROR,
                message=msg,
                last_ok_ts=self._last_ok_ts,
            )

    def dump_hardware_tree(self) -> list[HardwareNodeDump]:
        """Atualiza recursivamente todos os nós abertos e retorna a árvore completa."""
        if self._computer is None:
            raise RuntimeError("LibreHardwareMonitor Computer não está aberto.")

        nodes: list[HardwareNodeDump] = []
        flat_records: list[SensorRecord] = []
        for hw in self._computer.Hardware or ():
            _walk_hardware_node(hw, nodes=nodes, flat_records=flat_records)
        return nodes

    def configure_extra_hardware(self, *, enable_storage: bool, enable_network: bool) -> None:
        """Atualiza flags opcionais de Storage e Network (chamar apenas na thread do worker)."""
        changed = (
            bool(enable_storage) != self._enable_storage
            or bool(enable_network) != self._enable_network
        )
        self._enable_storage = bool(enable_storage)
        self._enable_network = bool(enable_network)
        if changed and self._computer is not None:
            if hasattr(self._computer, "IsStorageEnabled"):
                self._computer.IsStorageEnabled = self._enable_storage
            if hasattr(self._computer, "IsNetworkEnabled"):
                self._computer.IsNetworkEnabled = self._enable_network

    def last_overview_extras(self) -> OverviewExtras:
        """Retorna as métricas extras coletadas na última chamada de ``read()``."""
        return self._last_extras

    def _should_update_hw(self, hw: Any, now_mono: float) -> bool:
        """Evita bloquear o loop de 1 s limitando Update() de Storage a cada 5 s."""
        hw_type = _enum_to_str(getattr(hw, "HardwareType", "")).lower()
        if hw_type == "storage":
            if (now_mono - self._last_storage_update_mono) < STORAGE_MIN_UPDATE_INTERVAL_S:
                return False
        return True

    def collect_records(self) -> list[SensorRecord]:
        """Atualiza nós abertos (com throttle seguro de disco) e retorna registros brutos."""
        if self._computer is None:
            raise RuntimeError("LibreHardwareMonitor Computer não está aberto.")

        now_mono = time.monotonic()
        touched_storage = False
        records: list[SensorRecord] = []

        def _walk(hw: Any, parent_name: str | None = None) -> None:
            nonlocal touched_storage
            hw_type = _enum_to_str(hw.HardwareType)
            if hw_type.lower() == "storage":
                if (now_mono - self._last_storage_update_mono) >= STORAGE_MIN_UPDATE_INTERVAL_S:
                    hw.Update()
                    touched_storage = True
            else:
                hw.Update()
            hw_name = str(hw.Name)
            for sensor in hw.Sensors or ():
                records.append(
                    SensorRecord(
                        hardware_type=hw_type,
                        hardware_name=hw_name,
                        sensor_type=_enum_to_str(sensor.SensorType),
                        sensor_name=str(sensor.Name),
                        value=_coerce_float(sensor.Value),
                        min_value=_coerce_float(getattr(sensor, "Min", None)),
                        max_value=_coerce_float(getattr(sensor, "Max", None)),
                        parent_hardware_name=parent_name,
                    )
                )
            for sub in hw.SubHardware or ():
                _walk(sub, parent_name=hw_name)

        for hw in self._computer.Hardware or ():
            try:
                _walk(hw)
            except Exception as hw_exc:
                logger.warning("Falha isolada ao ler hardware %r: %s", getattr(hw, "Name", "?"), hw_exc)

        if touched_storage:
            self._last_storage_update_mono = now_mono
        return records

    def read_all(self) -> list[HardwareNode]:
        """Retorna a árvore completa de HardwareNode com IDs estáveis; nunca levanta."""
        if self._computer is None:
            return []
        now_mono = time.monotonic()
        touched_storage = False

        def _build_node(hw: Any, prefix: str) -> HardwareNode:
            nonlocal touched_storage
            hw_type = _enum_to_str(hw.HardwareType)
            hw_name = str(hw.Name)
            raw_id = getattr(hw, "Identifier", None)
            node_id = str(raw_id) if raw_id is not None else f"{prefix}/{hw_type}/{hw_name}"

            if hw_type.lower() == "storage":
                if (now_mono - self._last_storage_update_mono) >= STORAGE_MIN_UPDATE_INTERVAL_S:
                    hw.Update()
                    touched_storage = True
            else:
                hw.Update()

            items: list[SensorItem] = []
            for idx, sensor in enumerate(hw.Sensors or ()):
                s_type = _enum_to_str(sensor.SensorType)
                s_name = str(sensor.Name)
                kind, unit = sensor_type_to_kind_and_unit(s_type)
                if s_type.lower() == "throughput":
                    raw_v = _coerce_float(sensor.Value)
                    val = (raw_v / 1024.0) if raw_v is not None else None
                    raw_min = _coerce_float(getattr(sensor, "Min", None))
                    s_min = (raw_min / 1024.0) if raw_min is not None else None
                    raw_max = _coerce_float(getattr(sensor, "Max", None))
                    s_max = (raw_max / 1024.0) if raw_max is not None else None
                else:
                    val = _coerce_float(sensor.Value)
                    s_min = _coerce_float(getattr(sensor, "Min", None))
                    s_max = _coerce_float(getattr(sensor, "Max", None))
                s_raw_id = getattr(sensor, "Identifier", None)
                s_id = (
                    str(s_raw_id)
                    if s_raw_id is not None
                    else f"{node_id}/{s_type}/{idx}/{s_name}"
                )
                items.append(
                    SensorItem(
                        id=s_id,
                        name=s_name,
                        kind=kind,
                        value=val,
                        min=s_min,
                        max=s_max,
                        unit=unit,
                    )
                )

            children: list[HardwareNode] = []
            for sub in hw.SubHardware or ():
                try:
                    children.append(_build_node(sub, node_id))
                except Exception as sub_exc:
                    logger.warning("Falha isolada em sub-hardware: %s", sub_exc)

            return HardwareNode(
                id=node_id,
                name=hw_name,
                hw_type=hw_type,
                sensors=tuple(items),
                children=tuple(children),
            )

        nodes: list[HardwareNode] = []
        for hw in self._computer.Hardware or ():
            try:
                nodes.append(_build_node(hw, ""))
            except Exception as exc:
                logger.warning("Falha isolada em read_all para %r: %s", getattr(hw, "Name", "?"), exc)

        if touched_storage:
            self._last_storage_update_mono = now_mono
        return nodes

    def read(self) -> Snapshot:
        """Realiza leitura completa e retorna Snapshot; nunca levanta exceção."""
        now = time.time()
        if self._computer is None:
            if self._health.status not in (BackendStatus.ERROR, BackendStatus.DISCONNECTED):
                self._health = BackendHealth(
                    status=BackendStatus.DISCONNECTED,
                    message="Backend LHM não está aberto.",
                    last_ok_ts=self._last_ok_ts,
                )
            return empty_snapshot(now)

        try:
            records = self.collect_records()
            snapshot = map_sensor_records_to_snapshot(
                records,
                ts=now,
                gpu_name_filter=self._gpu_name_filter,
            )
            self._last_extras = map_records_to_overview_extras(
                records,
                gpu_name_filter=self._gpu_name_filter,
            )
            self._last_ok_ts = now
            self._health = BackendHealth(
                status=BackendStatus.OK,
                message="Leitura LHM concluída.",
                last_ok_ts=now,
            )
            return snapshot
        except Exception as exc:
            msg = f"Erro ao ler sensores no LibreHardwareMonitor: {exc}"
            logger.error("%s", msg)
            self._health = BackendHealth(
                status=BackendStatus.ERROR,
                message=msg,
                last_ok_ts=self._last_ok_ts,
            )
            return empty_snapshot(now)

    def close(self) -> None:
        """Fecha instância Computer de forma limpa e idempotente."""
        computer = self._computer
        self._computer = None
        try:
            if computer is not None:
                computer.Close()
                logger.info("LibreHardwareMonitor encerrado com sucesso.")
        except Exception as exc:
            logger.warning("Erro ignorado ao fechar LibreHardwareMonitor: %s", exc)
        finally:
            if self._atexit_registered:
                atexit.unregister(self.close)
                self._atexit_registered = False
            if self._health.status in (BackendStatus.OK, BackendStatus.STARTING):
                self._health = BackendHealth(
                    status=BackendStatus.DISCONNECTED,
                    message="Backend LHM encerrado.",
                    last_ok_ts=self._last_ok_ts,
                )

    def health(self) -> BackendHealth:
        """Retorna o estado atual de saúde do backend."""
        return self._health


class SensorWorker:
    """Thread dedicada para polling do SensorBackend com reconexão e backoff escalonado.

    Garante que todas as operações sobre o backend (open, read, close) ocorram
    exclusivamente dentro de uma única thread.
    """

    def __init__(
        self,
        state_store: StateStore,
        backend: SensorBackend | None = None,
        interval_s: float = 1.0,
        *,
        health_key: str = "sensors",
        backoff_schedule_s: Sequence[float] = BACKOFF_SCHEDULE_S,
    ) -> None:
        if interval_s <= 0:
            raise ValueError("interval_s deve ser maior que zero.")
        if not backoff_schedule_s:
            raise ValueError("backoff_schedule_s não pode ser vazio.")

        self._state_store = state_store
        self._backend: SensorBackend = backend if backend is not None else LhmSensorBackend()
        self._interval_s = float(interval_s)
        self._health_key = health_key
        self._backoff_schedule_s = tuple(float(step) for step in backoff_schedule_s)

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def stop_event(self) -> threading.Event:
        """Evento de parada usado pelo loop da thread dedicada."""
        return self._stop_event

    @property
    def is_running(self) -> bool:
        """Indica se a thread dedicada está em execução."""
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Inicia a thread dedicada de leitura de sensores."""
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="HwPanel-SensorWorker",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Sinaliza parada imediata e aguarda o encerramento limpo da thread."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=timeout)

    def _next_backoff(self, attempt_idx: int) -> float:
        bounded_idx = min(attempt_idx, len(self._backoff_schedule_s) - 1)
        return self._backoff_schedule_s[bounded_idx]

    def _try_open(self) -> tuple[bool, BackendHealth]:
        try:
            self._backend.open()
        except Exception as exc:
            msg = f"Exceção inesperada em open() do backend de sensores: {exc}"
            logger.error("%s", msg)
            current = self._backend.health()
            if current.status in (BackendStatus.ERROR, BackendStatus.DISCONNECTED):
                return False, current
            return (
                False,
                BackendHealth(
                    status=BackendStatus.ERROR,
                    message=msg,
                    last_ok_ts=current.last_ok_ts,
                ),
            )

        health = self._backend.health()
        return health.status == BackendStatus.OK, health

    def _try_read(self) -> tuple[Snapshot, BackendHealth, bool]:
        try:
            snapshot = self._backend.read()
        except Exception as exc:
            msg = f"Exceção inesperada em read() do backend de sensores: {exc}"
            logger.error("%s", msg)
            current = self._backend.health()
            err_health = BackendHealth(
                status=BackendStatus.ERROR,
                message=msg,
                last_ok_ts=current.last_ok_ts,
            )
            return empty_snapshot(), err_health, False

        health = self._backend.health()
        return snapshot, health, health.status == BackendStatus.OK

    def _safe_close(self) -> None:
        try:
            self._backend.close()
        except Exception as exc:
            logger.warning("Erro ignorado ao fechar backend no SensorWorker: %s", exc)

    def _run_loop(self) -> None:
        self._state_store.set_health(self._health_key, self._backend.health())
        is_open = False
        backoff_idx = 0

        try:
            while not self._stop_event.is_set():
                if not is_open:
                    opened, open_health = self._try_open()
                    if not opened:
                        self._state_store.set_health(self._health_key, open_health)
                        self._state_store.set_snapshot(empty_snapshot())
                        self._safe_close()
                        delay = self._next_backoff(backoff_idx)
                        backoff_idx += 1
                        logger.warning(
                            "Reconexão do backend de sensores agendada em %.1fs.",
                            delay,
                        )
                        if self._stop_event.wait(delay):
                            break
                        continue
                    is_open = True

                snapshot, read_health, read_ok = self._try_read()
                self._state_store.set_snapshot(snapshot)
                self._state_store.set_health(self._health_key, read_health)

                if not read_ok:
                    self._safe_close()
                    is_open = False
                    delay = self._next_backoff(backoff_idx)
                    backoff_idx += 1
                    logger.warning(
                        "Falha na leitura de sensores; tentando reabrir em %.1fs.",
                        delay,
                    )
                    if self._stop_event.wait(delay):
                        break
                    continue

                backoff_idx = 0
                if self._stop_event.wait(self._interval_s):
                    break
        finally:
            self._safe_close()


__all__ = [
    "BACKOFF_SCHEDULE_S",
    "CPU_LOAD_CANDIDATES",
    "CPU_POWER_CANDIDATES",
    "CPU_TEMP_CANDIDATES",
    "DEFAULT_GPU_NAME_FILTER",
    "DEFAULT_LIBS_DIR",
    "DOTNET_RUNTIME_ENV_VAR",
    "GPU_CLOCK_CANDIDATES",
    "GPU_HOTSPOT_CANDIDATES",
    "GPU_LOAD_CANDIDATES",
    "GPU_POWER_CANDIDATES",
    "GPU_TEMP_CANDIDATES",
    "HardwareNodeDump",
    "LhmSensorBackend",
    "RAM_USED_CANDIDATES",
    "SensorRecord",
    "SensorWorker",
    "empty_snapshot",
    "map_sensor_records_to_snapshot",
]
