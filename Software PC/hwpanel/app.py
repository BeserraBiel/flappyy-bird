"""Orquestrador headless do HwPanel com workers isolados e reconexão automática."""

from __future__ import annotations

import argparse
import ctypes
import dataclasses
import importlib
import inspect
import logging
import math
import queue
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from core.alerts import AlertEngineState, evaluate_alerts, sanitize_alert_rules
from core.commands import (
    VALID_BACKEND_NAMES,
    VALID_RGB_MODES,
    VALID_RGB_TARGET_MODES,
    VALID_RGB_TARGETS,
    VALID_TEMP_UNITS,
    RefreshRgbDevices,
    ResetConfig,
    ResetMinMax,
    RgbOff,
    SaveConfig,
    SaveProfile,
    SetAlertRules,
    SetBackendEnabled,
    SetFullTreeEnabled,
    SetGradientRange,
    SetHiddenHardwareIds,
    SetLhmExtraHardware,
    SetOpenRgbSettings,
    SetOsdEnabled,
    SetOsdMetrics,
    SetPollInterval,
    SetProfile,
    SetRgbColor,
    SetRgbLink,
    SetRgbMode,
    SetRgbTargetColor,
    SetRgbTargetEffect,
    SetRgbTargetGradient,
    SetRgbTargetMode,
    SetTempUnit,
    SetTheme,
    SetUiSettings,
    ToggleOsd,
)
from core.config import VALID_THEMES, HwPanelConfig, load_config, load_user_config, save_config
from core.hardware_tree import SessionMinMaxTracker
from core.interfaces import OsdBackend, RgbBackend, SensorBackend
from core.models import BackendHealth, BackendStatus, Snapshot
from core.osd_format import OSD_METRIC_TO_CONFIG_ATTR, format_osd_text
from core.paths import get_logs_dir, is_frozen, load_packaging_module
from core.profiles import handle_experience_command
from core.state import StateStore

logger = logging.getLogger("hwpanel.app")

ColorFn = Callable[[float, float, float], tuple[int, int, int]]


class _ProcessMemoryCounters(ctypes.Structure):
    """Estrutura Win32 ``PROCESS_MEMORY_COUNTERS`` (psapi.h)."""

    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def get_process_rss_bytes() -> int:
    """Obtém o Working Set (RSS) atual do processo em bytes via Win32 ``ctypes``."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return 0

    try:
        get_current_process = windll.kernel32.GetCurrentProcess
        get_current_process.argtypes = []
        get_current_process.restype = ctypes.c_void_p

        get_mem_info = getattr(windll.kernel32, "K32GetProcessMemoryInfo", None)
        if get_mem_info is None:
            get_mem_info = windll.psapi.GetProcessMemoryInfo

        get_mem_info.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_ProcessMemoryCounters),
            ctypes.c_ulong,
        ]
        get_mem_info.restype = ctypes.c_int

        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
        handle = get_current_process()
        ok = get_mem_info(handle, ctypes.byref(counters), counters.cb)
        if not ok:
            return 0
        return int(counters.WorkingSetSize)
    except Exception as exc:
        logger.debug("Falha ao consultar RSS via Win32: %s", exc)
        return 0


def is_admin() -> bool:
    """Verifica se o processo atual possui privilégios de Administrador no Windows."""
    try:
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return False
        fn = windll.shell32.IsUserAnAdmin
        fn.argtypes = []
        fn.restype = ctypes.c_int
        return bool(fn())
    except Exception:
        return False


def enforce_admin_policy(
    config: HwPanelConfig,
    *,
    allow_non_admin: bool = False,
    use_fakes: bool = False,
    admin_checker: Callable[[], bool] = is_admin,
) -> bool:
    """Valida privilégio Admin conforme política; levanta ``PermissionError`` se exigido."""
    elevated = admin_checker()
    if elevated:
        return True

    must_require = config.require_admin and not allow_non_admin and not use_fakes
    if must_require:
        msg = (
            "Privilégio de Administrador exigido (necessário para sensores Ring0 do "
            "LibreHardwareMonitor). Execute o terminal como Administrador, ou ajuste "
            "'require_admin = false' / passe '--allow-non-admin' para modo degradado."
        )
        logger.error(msg)
        raise PermissionError(msg)

    mode = "fakes" if use_fakes else "degradado"
    logger.warning(
        "Processo sem privilégio de Administrador; executando em modo %s.",
        mode,
    )
    return False


def _clamp_u8(value: int | float) -> int:
    """Limita canal RGB ao intervalo inteiro ``0..255``."""
    return max(0, min(255, int(round(value))))


def default_temp_to_color(
    temp: float,
    t_min: float = 40.0,
    t_max: float = 85.0,
) -> tuple[int, int, int]:
    """Mapeia temperatura em gradiente linear azul (frio) -> vermelho (quente)."""
    if math.isnan(temp) or math.isinf(temp):
        return (0, 0, 255)
    if t_max <= t_min:
        ratio = 1.0 if temp >= t_max else 0.0
    else:
        ratio = max(0.0, min(1.0, (temp - t_min) / (t_max - t_min)))
    r = _clamp_u8(255.0 * ratio)
    g = 0
    b = _clamp_u8(255.0 * (1.0 - ratio))
    return (r, g, b)


def select_rgb_temperature(snapshot: Snapshot | None, source: str = "max") -> float | None:
    """Seleciona a temperatura de referência para o gradiente RGB a partir do ``Snapshot``."""
    if snapshot is None:
        return None

    def _valid(val: float | None) -> float | None:
        if val is None or math.isnan(val) or math.isinf(val):
            return None
        return val

    cpu = _valid(snapshot.cpu_temp)
    gpu = _valid(snapshot.gpu_temp)
    hotspot = _valid(snapshot.gpu_hotspot)

    if source == "cpu":
        return cpu
    if source == "gpu":
        return gpu
    if source == "gpu_hotspot":
        return hotspot if hotspot is not None else gpu

    candidates = [v for v in (cpu, gpu) if v is not None]
    if candidates:
        return max(candidates)
    return hotspot


def _fmt_metric(value: float | None, pattern: str) -> str:
    """Formata valor numérico ou retorna ``'N/A'`` quando ausente/inválido."""
    if value is None or math.isnan(value) or math.isinf(value):
        return "N/A"
    return pattern.format(value)


class BackoffTracker:
    """Controlador determinístico de backoff escalonado (ex.: 1s, 2s, 5s, máx. 10s)."""

    def __init__(self, schedule: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0)) -> None:
        if not schedule:
            raise ValueError("schedule de backoff não pode ser vazio")
        self._schedule = schedule
        self._attempt = 0

    @property
    def attempt(self) -> int:
        """Número de tentativas consecutivas desde o último sucesso."""
        return self._attempt

    def next_delay(self) -> float:
        """Retorna próximo tempo de espera em segundos e avança o contador."""
        index = min(self._attempt, len(self._schedule) - 1)
        delay = self._schedule[index]
        self._attempt += 1
        return delay

    def reset(self) -> None:
        """Reinicia o escalonamento após reconexão bem-sucedida."""
        self._attempt = 0


def _safe_backend_health(
    backend: Any,
    fallback_status: BackendStatus,
    fallback_msg: str,
    last_ok_ts: float | None,
) -> BackendHealth:
    """Obtém ``backend.health()`` sem permitir que exceções propaguem."""
    try:
        health: BackendHealth = backend.health()
        if health.status == BackendStatus.OK and fallback_status != BackendStatus.OK:
            return BackendHealth(
                status=fallback_status,
                message=fallback_msg,
                last_ok_ts=health.last_ok_ts if health.last_ok_ts is not None else last_ok_ts,
            )
        return health
    except Exception as exc:
        return BackendHealth(
            status=fallback_status,
            message=f"{fallback_msg} ({exc})",
            last_ok_ts=last_ok_ts,
        )


class _BaseWorker:
    """Base comum de thread, evento de parada e contadores para os workers."""

    def __init__(
        self,
        name: str,
        state_store: StateStore,
        backoff_schedule_s: tuple[float, ...],
    ) -> None:
        self.name = name
        self._state_store = state_store
        self._stop_event = threading.Event()
        self._backoff = BackoffTracker(backoff_schedule_s)
        self._stats_lock = threading.Lock()
        self._error_count = 0
        self._reconnect_count = 0
        self._thread = threading.Thread(
            target=self._run_entry,
            name=f"HwPanel-{name}-worker",
            daemon=True,
        )

    @property
    def error_count(self) -> int:
        with self._stats_lock:
            return self._error_count

    @property
    def reconnect_count(self) -> int:
        with self._stats_lock:
            return self._reconnect_count

    def _inc_error(self) -> None:
        with self._stats_lock:
            self._error_count += 1

    def _inc_reconnect(self) -> None:
        with self._stats_lock:
            self._reconnect_count += 1
            count = self._reconnect_count
        self._state_store.set_reconnect_count(self.name, count)

    def start(self) -> None:
        """Inicia a thread dedicada do worker."""
        self._state_store.set_health(
            self.name,
            BackendHealth(status=BackendStatus.STARTING, message="Iniciando worker"),
        )
        self._thread.start()

    def request_stop(self) -> None:
        """Sinaliza parada cooperativa imediata do loop."""
        self._stop_event.set()

    def join(self, timeout: float | None = 5.0) -> None:
        """Aguarda encerramento da thread dedicada."""
        if self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def is_alive(self) -> bool:
        """Indica se a thread do worker ainda está ativa."""
        return self._thread.is_alive()

    def _current_config(self) -> HwPanelConfig:
        live = self._state_store.get_config()
        return live if isinstance(live, HwPanelConfig) else self._config

    def _run_entry(self) -> None:  # pragma: no cover - sobrescrito nas subclasses
        raise NotImplementedError


class SensorWorker(_BaseWorker):
    """Worker dedicado aos sensores; executa 100% das chamadas LHM em uma única thread."""

    def __init__(
        self,
        backend_or_factory: SensorBackend | Callable[[], SensorBackend],
        config: HwPanelConfig,
        state_store: StateStore,
    ) -> None:
        super().__init__("sensors", state_store, config.backoff_schedule_s)
        self._backend_or_factory = backend_or_factory
        self._config = config
        self._full_tree_enabled = False
        self._reset_minmax_event = threading.Event()
        self._minmax = SessionMinMaxTracker()
        self._alert_state = AlertEngineState()

    def set_full_tree_enabled(self, enabled: bool) -> None:
        """Habilita ou desabilita coleta de ``read_all()`` sob demanda (aba Hardware)."""
        prev = self._full_tree_enabled
        self._full_tree_enabled = bool(enabled)
        if prev != self._full_tree_enabled:
            logger.info(
                "Coleta completa da árvore Hardware %s.",
                "ATIVADA" if self._full_tree_enabled else "DESATIVADA",
            )

    def request_reset_min_max(self) -> None:
        """Solicita limpeza dos valores mín/máx da sessão na thread do SensorWorker."""
        self._reset_minmax_event.set()

    def _resolve_backend(self) -> SensorBackend:
        if callable(self._backend_or_factory) and not isinstance(
            self._backend_or_factory, SensorBackend
        ):
            return self._backend_or_factory()
        return self._backend_or_factory  # type: ignore[return-value]

    def _current_config(self) -> HwPanelConfig:
        live = self._state_store.get_config()
        return live if isinstance(live, HwPanelConfig) else self._config

    def _run_entry(self) -> None:
        backend: SensorBackend | None = None
        connected = False
        had_error_since_connect = False
        last_ok_ts: float | None = None
        last_tree_mono: float = 0.0

        try:
            backend = self._resolve_backend()
            while not self._stop_event.is_set():
                cfg = self._current_config()
                if not cfg.enable_sensors:
                    self._state_store.set_health(
                        "sensors",
                        BackendHealth(
                            status=BackendStatus.DISCONNECTED,
                            message="Sensores desabilitados na configuração",
                            last_ok_ts=last_ok_ts,
                        ),
                    )
                    self._stop_event.wait(cfg.sensor_interval_s)
                    continue

                if not connected:
                    try:
                        backend.open()
                        health = backend.health()
                        if health.status != BackendStatus.OK:
                            raise RuntimeError(
                                health.message or f"status={health.status.value} após open()"
                            )
                        connected = True
                        last_ok_ts = health.last_ok_ts
                        if had_error_since_connect:
                            self._inc_reconnect()
                            logger.info("Backend 'sensors' reconectado com sucesso.")
                        had_error_since_connect = False
                        self._backoff.reset()
                        self._state_store.set_health("sensors", health)
                    except Exception as exc:
                        connected = False
                        had_error_since_connect = True
                        self._inc_error()
                        err_health = _safe_backend_health(
                            backend,
                            BackendStatus.ERROR,
                            str(exc),
                            last_ok_ts,
                        )
                        self._state_store.set_health("sensors", err_health)
                        delay = self._backoff.next_delay()
                        logger.warning(
                            "Falha ao abrir 'sensors' (%s); nova tentativa em %.2fs.",
                            exc,
                            delay,
                        )
                        self._stop_event.wait(delay)
                        continue

                if self._stop_event.is_set():
                    break

                try:
                    if self._reset_minmax_event.is_set():
                        self._reset_minmax_event.clear()
                        self._minmax.reset()
                        last_tree_mono = 0.0

                    if hasattr(backend, "configure_extra_hardware"):
                        backend.configure_extra_hardware(
                            enable_storage=cfg.lhm_enable_storage,
                            enable_network=cfg.lhm_enable_network,
                        )

                    snapshot = backend.read()
                    health = backend.health()
                    self._state_store.set_snapshot(snapshot)
                    self._state_store.set_health("sensors", health)

                    extras = (
                        backend.last_overview_extras()
                        if hasattr(backend, "last_overview_extras")
                        else None
                    )
                    if extras is not None:
                        self._state_store.set_overview_extras(extras)

                    active_alerts, self._alert_state = evaluate_alerts(
                        snapshot,
                        cfg.alert_rules,
                        self._alert_state,
                        extras=extras,
                    )
                    self._state_store.set_alerts(active_alerts, self._alert_state.history)

                    if health.status == BackendStatus.OK and self._full_tree_enabled:
                        now_mono = time.monotonic()
                        if (now_mono - last_tree_mono) >= cfg.full_tree_interval_s:
                            if hasattr(backend, "read_all"):
                                raw_tree = backend.read_all()
                                tracked_tree = self._minmax.apply_to_tree(raw_tree)
                                self._state_store.set_hardware_tree(tracked_tree)
                            last_tree_mono = now_mono

                    if health.status != BackendStatus.OK:
                        connected = False
                        had_error_since_connect = True
                        self._inc_error()
                        delay = self._backoff.next_delay()
                        logger.warning(
                            "Leitura degradada em 'sensors' (%s: %s); reconectando em %.2fs.",
                            health.status.value,
                            health.message,
                            delay,
                        )
                        self._stop_event.wait(delay)
                        continue

                    if health.last_ok_ts is not None:
                        last_ok_ts = health.last_ok_ts
                except Exception as exc:
                    connected = False
                    had_error_since_connect = True
                    self._inc_error()
                    err_health = _safe_backend_health(
                        backend,
                        BackendStatus.ERROR,
                        str(exc),
                        last_ok_ts,
                    )
                    self._state_store.set_health("sensors", err_health)
                    delay = self._backoff.next_delay()
                    logger.warning(
                        "Exceção inesperada em 'sensors.read()' (%s); reconectando em %.2fs.",
                        exc,
                        delay,
                    )
                    self._stop_event.wait(delay)
                    continue

                self._stop_event.wait(self._current_config().sensor_interval_s)
        except Exception as exc:
            self._inc_error()
            self._state_store.set_health(
                "sensors",
                BackendHealth(status=BackendStatus.ERROR, message=str(exc), last_ok_ts=last_ok_ts),
            )
            logger.error("Falha ao inicializar worker 'sensors': %s", exc)
        finally:
            if backend is not None:
                try:
                    backend.close()
                except Exception as exc:
                    logger.warning("Erro ao fechar backend 'sensors' no encerramento: %s", exc)


class RgbWorker(_BaseWorker):
    """Worker dedicado ao controle térmico RGB com deduplicação de cor enviada."""

    def __init__(
        self,
        backend_or_factory: RgbBackend | Callable[[], RgbBackend],
        config: HwPanelConfig,
        state_store: StateStore,
        color_fn: ColorFn | None = None,
    ) -> None:
        super().__init__("rgb", state_store, config.backoff_schedule_s)
        self._backend_or_factory = backend_or_factory
        self._config = config
        self._color_fn: ColorFn = color_fn or default_temp_to_color
        self._last_sent_color: tuple[int, int, int] | None = None
        self._last_target_state: dict[str, tuple[Any, ...]] = {}
        self._refresh_devices_event = threading.Event()

    def request_device_refresh(self) -> None:
        """Solicita nova varredura de dispositivos no OpenRGB no próximo ciclo."""
        self._refresh_devices_event.set()

    def _resolve_backend(self) -> RgbBackend:
        if callable(self._backend_or_factory) and not isinstance(
            self._backend_or_factory, RgbBackend
        ):
            return self._backend_or_factory()
        return self._backend_or_factory  # type: ignore[return-value]

    def _current_config(self) -> HwPanelConfig:
        live = self._state_store.get_config()
        return live if isinstance(live, HwPanelConfig) else self._config

    def _run_entry(self) -> None:
        backend: RgbBackend | None = None
        connected = False
        had_error_since_connect = False
        last_ok_ts: float | None = None
        last_tree_mono: float = 0.0

        try:
            backend = self._resolve_backend()
            while not self._stop_event.is_set():
                cfg = self._current_config()
                if not cfg.enable_rgb:
                    self._state_store.set_health(
                        "rgb",
                        BackendHealth(
                            status=BackendStatus.DISCONNECTED,
                            message="RGB desabilitado na configuração",
                            last_ok_ts=last_ok_ts,
                        ),
                    )
                    self._stop_event.wait(cfg.rgb_interval_s)
                    continue

                if not connected:
                    try:
                        backend.connect()
                        health = backend.health()
                        if health.status != BackendStatus.OK:
                            raise ConnectionError(
                                health.message or f"status={health.status.value} após connect()"
                            )
                        connected = True
                        self._last_sent_color = None
                        self._last_target_state.clear()
                        last_ok_ts = health.last_ok_ts
                        if had_error_since_connect:
                            self._inc_reconnect()
                            logger.info("Backend 'rgb' reconectado com sucesso.")
                        had_error_since_connect = False
                        self._backoff.reset()
                        self._state_store.set_health("rgb", health)
                        self._publish_devices(backend)
                    except Exception as exc:
                        connected = False
                        self._last_sent_color = None
                        had_error_since_connect = True
                        self._inc_error()
                        err_health = _safe_backend_health(
                            backend,
                            BackendStatus.DISCONNECTED,
                            str(exc),
                            last_ok_ts,
                        )
                        self._state_store.set_health("rgb", err_health)
                        delay = self._backoff.next_delay()
                        logger.warning(
                            "Falha ao conectar 'rgb' (%s); nova tentativa em %.2fs.",
                            exc,
                            delay,
                        )
                        self._stop_event.wait(delay)
                        continue

                if self._stop_event.is_set():
                    break

                try:
                    health = backend.health()
                    if health.status != BackendStatus.OK:
                        raise ConnectionError(health.message or f"status={health.status.value}")

                    cfg = self._current_config()
                    if self._refresh_devices_event.is_set():
                        self._refresh_devices_event.clear()
                        if hasattr(backend, "rescan_devices"):
                            try:
                                backend.rescan_devices()
                            except Exception as resc_exc:
                                logger.debug("Falha em rescan_devices: %s", resc_exc)
                        self._publish_devices(backend)

                    if hasattr(backend, "set_target_color") and isinstance(cfg.rgb, dict):
                        self._apply_per_target(backend, cfg)
                        health = backend.health()
                    else:
                        target_color: tuple[int, int, int] | None = None
                        if cfg.rgb_mode == "off":
                            if self._last_sent_color != (0, 0, 0):
                                backend.set_off()
                                post_health = backend.health()
                                if post_health.status != BackendStatus.OK:
                                    raise RuntimeError(
                                        post_health.message
                                        or f"status={post_health.status.value} após set_off()"
                                    )
                                self._last_sent_color = (0, 0, 0)
                                self._state_store.set_rgb_color((0, 0, 0))
                                health = post_health
                        elif cfg.rgb_mode == "static":
                            target_color = cfg.rgb_static_color
                        else:
                            snapshot = self._state_store.get_snapshot()
                            temp = select_rgb_temperature(snapshot, cfg.rgb_temp_source)
                            if temp is not None:
                                raw_r, raw_g, raw_b = self._color_fn(
                                    temp,
                                    cfg.rgb_temp_min,
                                    cfg.rgb_temp_max,
                                )
                                target_color = (
                                    _clamp_u8(raw_r),
                                    _clamp_u8(raw_g),
                                    _clamp_u8(raw_b),
                                )

                        if target_color is not None and target_color != self._last_sent_color:
                            backend.set_color(*target_color)
                            post_health = backend.health()
                            if post_health.status != BackendStatus.OK:
                                raise RuntimeError(
                                    post_health.message
                                    or f"status={post_health.status.value} após set_color()"
                                )
                            self._last_sent_color = target_color
                            self._state_store.set_rgb_color(target_color)
                            health = post_health

                    if health.last_ok_ts is not None:
                        last_ok_ts = health.last_ok_ts
                    self._state_store.set_health("rgb", health)
                except Exception as exc:
                    connected = False
                    self._last_sent_color = None
                    had_error_since_connect = True
                    self._inc_error()
                    err_health = _safe_backend_health(
                        backend,
                        BackendStatus.DISCONNECTED,
                        str(exc),
                        last_ok_ts,
                    )
                    self._state_store.set_health("rgb", err_health)
                    delay = self._backoff.next_delay()
                    logger.warning(
                        "Falha operacional em 'rgb' (%s); reconectando em %.2fs.",
                        exc,
                        delay,
                    )
                    self._stop_event.wait(delay)
                    continue

                self._stop_event.wait(self._current_config().rgb_interval_s)
        except Exception as exc:
            self._inc_error()
            self._state_store.set_health(
                "rgb",
                BackendHealth(status=BackendStatus.ERROR, message=str(exc), last_ok_ts=last_ok_ts),
            )
            logger.error("Falha ao inicializar worker 'rgb': %s", exc)
        finally:
            if backend is not None:
                if self._current_config().rgb_off_on_exit and connected:
                    try:
                        backend.set_off()
                    except Exception as exc:
                        logger.warning("Erro ao desligar LEDs em 'rgb.set_off()': %s", exc)
                try:
                    backend.close()
                except Exception as exc:
                    logger.warning("Erro ao fechar backend 'rgb' no encerramento: %s", exc)

    def _publish_devices(self, backend: RgbBackend) -> None:
        """Publica lista plana e agrupada por alvo (gpu/ram) no StateStore."""
        try:
            if hasattr(backend, "list_devices_by_target"):
                grouped = backend.list_devices_by_target()
                self._state_store.set_rgb_devices_by_target(grouped)
                flat = [*grouped.get("gpu", []), *grouped.get("ram", [])]
                self._state_store.set_rgb_devices(flat)
            else:
                devices = backend.list_devices()
                self._state_store.set_rgb_devices(devices)
            if hasattr(backend, "get_target_health"):
                for tgt, h in backend.get_target_health().items():
                    self._state_store.set_rgb_target_health(tgt, h)
        except Exception as dev_exc:
            logger.debug("Falha ao atualizar lista de dispositivos RGB: %s", dev_exc)

    def _apply_per_target(self, backend: Any, cfg: HwPanelConfig) -> None:
        """Aplica estado RGB independente por alvo (GPU/RAM), respeitando ``linked``."""
        snapshot = self._state_store.get_snapshot()
        linked = bool(cfg.rgb.get("linked", False))
        gpu_cfg = cfg.rgb.get("gpu", {})

        for target in VALID_RGB_TARGETS:
            eff_cfg = gpu_cfg if (linked and target == "ram") else cfg.rgb.get(target, {})
            mode = str(eff_cfg.get("mode", "static")).lower()
            if mode == "off":
                desired: tuple[Any, ...] = ("off",)
                if self._last_target_state.get(target) != desired:
                    backend.set_off(target)
                    self._last_target_state[target] = desired
                    self._state_store.set_rgb_target_color(target, (0, 0, 0))
            elif mode == "device_effect":
                effect = str(eff_cfg.get("effect") or "").strip()
                if effect:
                    desired = ("device_effect", effect)
                    if self._last_target_state.get(target) != desired:
                        backend.set_effect(target, effect)
                        self._last_target_state[target] = desired
                        self._state_store.set_rgb_target_color(target, None)
            elif mode == "temp_gradient":
                grad = eff_cfg.get("gradient", (40.0, 85.0))
                t_min, t_max = float(grad[0]), float(grad[1])
                temp_src = "gpu" if (target == "gpu" or linked) else "cpu"
                temp = select_rgb_temperature(snapshot, temp_src)
                if temp is None and snapshot is not None:
                    temp = select_rgb_temperature(snapshot, "max")
                if temp is not None:
                    raw_r, raw_g, raw_b = self._color_fn(temp, t_min, t_max)
                    color = (_clamp_u8(raw_r), _clamp_u8(raw_g), _clamp_u8(raw_b))
                    desired = ("color", color)
                    if self._last_target_state.get(target) != desired:
                        backend.set_target_color(target, *color)
                        self._last_target_state[target] = desired
                        self._state_store.set_rgb_target_color(target, color)
                        if target == "gpu":
                            self._state_store.set_rgb_color(color)
            else:
                raw_col = eff_cfg.get("color", (0, 120, 255))
                color = (
                    _clamp_u8(raw_col[0]),
                    _clamp_u8(raw_col[1]),
                    _clamp_u8(raw_col[2]),
                )
                desired = ("color", color)
                if self._last_target_state.get(target) != desired:
                    backend.set_target_color(target, *color)
                    self._last_target_state[target] = desired
                    self._state_store.set_rgb_target_color(target, color)
                    if target == "gpu":
                        self._state_store.set_rgb_color(color)

            if hasattr(backend, "target_health"):
                self._state_store.set_rgb_target_health(target, backend.target_health(target))


class OsdWorker(_BaseWorker):
    """Worker dedicado à escrita periódica de telemetria no OSD do RTSS."""

    def __init__(
        self,
        backend_or_factory: OsdBackend | Callable[[], OsdBackend],
        config: HwPanelConfig,
        state_store: StateStore,
    ) -> None:
        super().__init__("osd", state_store, config.backoff_schedule_s)
        self._backend_or_factory = backend_or_factory
        self._config = config

    def _resolve_backend(self) -> OsdBackend:
        if callable(self._backend_or_factory) and not isinstance(
            self._backend_or_factory, OsdBackend
        ):
            return self._backend_or_factory()
        return self._backend_or_factory  # type: ignore[return-value]

    def _current_config(self) -> HwPanelConfig:
        live = self._state_store.get_config()
        return live if isinstance(live, HwPanelConfig) else self._config

    def _run_entry(self) -> None:
        backend: OsdBackend | None = None
        connected = False
        had_error_since_connect = False
        last_ok_ts: float | None = None
        last_tree_mono: float = 0.0

        try:
            backend = self._resolve_backend()
            while not self._stop_event.is_set():
                cfg = self._current_config()
                if not cfg.enable_osd:
                    if connected:
                        try:
                            backend.release()
                        except Exception as rel_exc:
                            logger.warning("Erro ao liberar OSD desabilitado: %s", rel_exc)
                        connected = False
                    self._state_store.set_health(
                        "osd",
                        BackendHealth(
                            status=BackendStatus.DISCONNECTED,
                            message="OSD desabilitado na configuração",
                            last_ok_ts=last_ok_ts,
                        ),
                    )
                    self._stop_event.wait(cfg.osd_interval_s)
                    continue

                if not connected:
                    try:
                        backend.open()
                        health = backend.health()
                        if health.status != BackendStatus.OK:
                            raise OSError(
                                health.message or f"status={health.status.value} após open()"
                            )
                        connected = True
                        last_ok_ts = health.last_ok_ts
                        if had_error_since_connect:
                            self._inc_reconnect()
                            logger.info("Backend 'osd' reconectado com sucesso.")
                        had_error_since_connect = False
                        self._backoff.reset()
                        self._state_store.set_health("osd", health)
                    except Exception as exc:
                        connected = False
                        had_error_since_connect = True
                        self._inc_error()
                        err_health = _safe_backend_health(
                            backend,
                            BackendStatus.DISCONNECTED,
                            str(exc),
                            last_ok_ts,
                        )
                        self._state_store.set_health("osd", err_health)
                        delay = self._backoff.next_delay()
                        logger.warning(
                            "Falha ao abrir 'osd' (%s); nova tentativa em %.2fs.",
                            exc,
                            delay,
                        )
                        self._stop_event.wait(delay)
                        continue

                if self._stop_event.is_set():
                    break

                try:
                    health = backend.health()
                    if health.status != BackendStatus.OK:
                        raise OSError(health.message or f"status={health.status.value}")

                    snapshot = self._state_store.get_snapshot()
                    text = format_osd_text(snapshot, self._current_config())
                    backend.update(text)

                    post_health = backend.health()
                    if post_health.status != BackendStatus.OK:
                        raise OSError(
                            post_health.message
                            or f"status={post_health.status.value} após update()"
                        )
                    if post_health.last_ok_ts is not None:
                        last_ok_ts = post_health.last_ok_ts
                    self._state_store.set_health("osd", post_health)
                except Exception as exc:
                    connected = False
                    had_error_since_connect = True
                    self._inc_error()
                    err_health = _safe_backend_health(
                        backend,
                        BackendStatus.DISCONNECTED,
                        str(exc),
                        last_ok_ts,
                    )
                    self._state_store.set_health("osd", err_health)
                    delay = self._backoff.next_delay()
                    logger.warning(
                        "Falha operacional em 'osd' (%s); reconectando em %.2fs.",
                        exc,
                        delay,
                    )
                    self._stop_event.wait(delay)
                    continue

                self._stop_event.wait(self._current_config().osd_interval_s)
        except Exception as exc:
            self._inc_error()
            self._state_store.set_health(
                "osd",
                BackendHealth(status=BackendStatus.ERROR, message=str(exc), last_ok_ts=last_ok_ts),
            )
            logger.error("Falha ao inicializar worker 'osd': %s", exc)
        finally:
            if backend is not None:
                try:
                    backend.release()
                except Exception as exc:
                    logger.warning("Erro ao liberar backend 'osd' no encerramento: %s", exc)


@dataclass(frozen=True)
class RunReport:
    """Relatório consolidado de execução e resistência do HwPanel."""

    duration_s: float
    initial_rss_bytes: int
    final_rss_bytes: int
    rss_delta_bytes: int
    errors_by_backend: dict[str, int]
    reconnects_by_backend: dict[str, int]
    total_errors: int
    total_reconnects: int


class HwPanelOrchestrator:
    """Orquestrador central dos workers independentes de Sensores, RGB e OSD."""

    def __init__(
        self,
        *,
        config: HwPanelConfig | None = None,
        state_store: StateStore | None = None,
        sensor_backend: SensorBackend | Callable[[], SensorBackend] | None = None,
        rgb_backend: RgbBackend | Callable[[], RgbBackend] | None = None,
        osd_backend: OsdBackend | Callable[[], OsdBackend] | None = None,
        color_fn: ColorFn | None = None,
        config_path: str | Path | None = None,
    ) -> None:
        self.config = config or HwPanelConfig()
        self.state_store = state_store or StateStore()
        self._config_path = Path(config_path) if config_path is not None else None
        self._lock = threading.Lock()
        self._started = False
        self._stopped = False

        self._command_stop_event = threading.Event()
        self._command_thread = threading.Thread(
            target=self._run_command_loop,
            name="HwPanel-command-worker",
            daemon=True,
        )

        self.state_store.set_config(self.config)
        self.state_store.set_is_admin(is_admin())

        self._start_monotonic: float = 0.0
        self._end_monotonic: float = 0.0
        self._initial_rss_bytes: int = 0
        self._final_rss_bytes: int = 0

        self.sensor_worker: SensorWorker | None = None
        self.rgb_worker: RgbWorker | None = None
        self.osd_worker: OsdWorker | None = None

        if self.config.enable_sensors and sensor_backend is not None:
            self.sensor_worker = SensorWorker(sensor_backend, self.config, self.state_store)
        elif not self.config.enable_sensors:
            self.state_store.set_health(
                "sensors",
                BackendHealth(BackendStatus.DISCONNECTED, "Desabilitado na configuração"),
            )
        else:
            self.state_store.set_health(
                "sensors",
                BackendHealth(BackendStatus.ERROR, "Backend de sensores não fornecido"),
            )

        if self.config.enable_rgb and rgb_backend is not None:
            self.rgb_worker = RgbWorker(
                rgb_backend,
                self.config,
                self.state_store,
                color_fn=color_fn,
            )
        elif not self.config.enable_rgb:
            self.state_store.set_health(
                "rgb",
                BackendHealth(BackendStatus.DISCONNECTED, "Desabilitado na configuração"),
            )
        else:
            self.state_store.set_health(
                "rgb",
                BackendHealth(BackendStatus.ERROR, "Backend RGB não fornecido"),
            )

        if self.config.enable_osd and osd_backend is not None:
            self.osd_worker = OsdWorker(osd_backend, self.config, self.state_store)
        elif not self.config.enable_osd:
            self.state_store.set_health(
                "osd",
                BackendHealth(BackendStatus.DISCONNECTED, "Desabilitado na configuração"),
            )
        else:
            self.state_store.set_health(
                "osd",
                BackendHealth(BackendStatus.ERROR, "Backend OSD não fornecido"),
            )

    def apply_command(self, command: Any) -> bool:
        """Valida defensivamente e aplica um comando da fila ``StateStore.command_queue``."""
        try:
            with self._lock:
                cfg = self.config
                new_cfg: HwPanelConfig | None = None

                if isinstance(command, SetRgbMode):
                    if not isinstance(command.mode, str) or command.mode not in VALID_RGB_MODES:
                        logger.warning("Comando SetRgbMode rejeitado: mode=%r", command.mode)
                        return False
                    updated_rgb = {
                        "linked": bool(cfg.rgb.get("linked", False)),
                        "gpu": {**dict(cfg.rgb.get("gpu", {})), "mode": command.mode},
                        "ram": {**dict(cfg.rgb.get("ram", {})), "mode": command.mode},
                    }
                    new_cfg = dataclasses.replace(cfg, rgb_mode=command.mode, rgb=updated_rgb)

                elif isinstance(command, SetRgbColor):
                    channels = (command.r, command.g, command.b)
                    if any(
                        isinstance(c, bool) or not isinstance(c, int) or not (0 <= c <= 255)
                        for c in channels
                    ):
                        logger.warning("Comando SetRgbColor rejeitado: %r", channels)
                        return False
                    col_list = [int(command.r), int(command.g), int(command.b)]
                    updated_rgb = {
                        "linked": bool(cfg.rgb.get("linked", False)),
                        "gpu": {**dict(cfg.rgb.get("gpu", {})), "color": list(col_list)},
                        "ram": {**dict(cfg.rgb.get("ram", {})), "color": list(col_list)},
                    }
                    new_cfg = dataclasses.replace(
                        cfg,
                        rgb_static_color=(int(command.r), int(command.g), int(command.b)),
                        rgb=updated_rgb,
                    )

                elif isinstance(command, SetGradientRange):
                    if (
                        isinstance(command.t_min, bool)
                        or isinstance(command.t_max, bool)
                        or not isinstance(command.t_min, int | float)
                        or not isinstance(command.t_max, int | float)
                        or not (math.isfinite(command.t_min) and math.isfinite(command.t_max))
                        or command.t_max <= command.t_min
                        or command.t_min < 0.0
                        or command.t_max > 120.0
                    ):
                        logger.warning(
                            "Comando SetGradientRange rejeitado: t_min=%r, t_max=%r",
                            command.t_min,
                            command.t_max,
                        )
                        return False
                    grad_list = [float(command.t_min), float(command.t_max)]
                    updated_rgb = {
                        "linked": bool(cfg.rgb.get("linked", False)),
                        "gpu": {**dict(cfg.rgb.get("gpu", {})), "gradient": list(grad_list)},
                        "ram": {**dict(cfg.rgb.get("ram", {})), "gradient": list(grad_list)},
                    }
                    new_cfg = dataclasses.replace(
                        cfg,
                        rgb_temp_min=float(command.t_min),
                        rgb_temp_max=float(command.t_max),
                        rgb=updated_rgb,
                    )

                elif isinstance(command, SetRgbTargetMode):
                    if (
                        command.target not in VALID_RGB_TARGETS
                        or not isinstance(command.mode, str)
                        or command.mode not in VALID_RGB_TARGET_MODES
                    ):
                        logger.warning("Comando SetRgbTargetMode rejeitado: %r", command)
                        return False
                    updated_rgb = {
                        "linked": bool(cfg.rgb.get("linked", False)),
                        "gpu": dict(cfg.rgb.get("gpu", {})),
                        "ram": dict(cfg.rgb.get("ram", {})),
                    }
                    updated_rgb[command.target]["mode"] = command.mode
                    new_cfg = dataclasses.replace(cfg, rgb=updated_rgb)

                elif isinstance(command, SetRgbTargetColor):
                    channels = (command.r, command.g, command.b)
                    if command.target not in VALID_RGB_TARGETS or any(
                        isinstance(c, bool) or not isinstance(c, int) or not (0 <= c <= 255)
                        for c in channels
                    ):
                        logger.warning("Comando SetRgbTargetColor rejeitado: %r", command)
                        return False
                    updated_rgb = {
                        "linked": bool(cfg.rgb.get("linked", False)),
                        "gpu": dict(cfg.rgb.get("gpu", {})),
                        "ram": dict(cfg.rgb.get("ram", {})),
                    }
                    updated_rgb[command.target]["color"] = [
                        int(command.r),
                        int(command.g),
                        int(command.b),
                    ]
                    new_cfg = dataclasses.replace(cfg, rgb=updated_rgb)

                elif isinstance(command, SetRgbTargetGradient):
                    if (
                        command.target not in VALID_RGB_TARGETS
                        or isinstance(command.t_min, bool)
                        or isinstance(command.t_max, bool)
                        or not isinstance(command.t_min, int | float)
                        or not isinstance(command.t_max, int | float)
                        or not (math.isfinite(command.t_min) and math.isfinite(command.t_max))
                        or command.t_max <= command.t_min
                        or command.t_min < 0.0
                        or command.t_max > 120.0
                    ):
                        logger.warning("Comando SetRgbTargetGradient rejeitado: %r", command)
                        return False
                    updated_rgb = {
                        "linked": bool(cfg.rgb.get("linked", False)),
                        "gpu": dict(cfg.rgb.get("gpu", {})),
                        "ram": dict(cfg.rgb.get("ram", {})),
                    }
                    updated_rgb[command.target]["gradient"] = [
                        float(command.t_min),
                        float(command.t_max),
                    ]
                    new_cfg = dataclasses.replace(cfg, rgb=updated_rgb)

                elif isinstance(command, SetRgbTargetEffect):
                    if (
                        command.target not in VALID_RGB_TARGETS
                        or not isinstance(command.effect, str)
                        or not command.effect.strip()
                    ):
                        logger.warning("Comando SetRgbTargetEffect rejeitado: %r", command)
                        return False
                    updated_rgb = {
                        "linked": bool(cfg.rgb.get("linked", False)),
                        "gpu": dict(cfg.rgb.get("gpu", {})),
                        "ram": dict(cfg.rgb.get("ram", {})),
                    }
                    updated_rgb[command.target]["effect"] = command.effect.strip()
                    updated_rgb[command.target]["mode"] = "device_effect"
                    new_cfg = dataclasses.replace(cfg, rgb=updated_rgb)

                elif isinstance(command, SetRgbLink):
                    if not isinstance(command.linked, bool):
                        logger.warning("Comando SetRgbLink rejeitado: %r", command)
                        return False
                    updated_rgb = {
                        "linked": command.linked,
                        "gpu": dict(cfg.rgb.get("gpu", {})),
                        "ram": dict(cfg.rgb.get("ram", {})),
                    }
                    new_cfg = dataclasses.replace(cfg, rgb=updated_rgb)

                elif isinstance(command, RefreshRgbDevices):
                    if self.rgb_worker is not None:
                        self.rgb_worker.request_device_refresh()
                    return True

                elif isinstance(command, SetFullTreeEnabled):
                    if not isinstance(command.enabled, bool):
                        return False
                    if self.sensor_worker is not None:
                        self.sensor_worker.set_full_tree_enabled(command.enabled)
                    return True

                elif isinstance(command, ResetMinMax):
                    if self.sensor_worker is not None:
                        self.sensor_worker.request_reset_min_max()
                    return True

                elif isinstance(command, SetLhmExtraHardware):
                    if not isinstance(command.enable_storage, bool) or not isinstance(
                        command.enable_network, bool
                    ):
                        return False
                    new_cfg = dataclasses.replace(
                        cfg,
                        lhm_enable_storage=command.enable_storage,
                        lhm_enable_network=command.enable_network,
                    )

                elif isinstance(command, SetHiddenHardwareIds):
                    if not isinstance(command.hidden_ids, tuple | list):
                        return False
                    new_cfg = dataclasses.replace(
                        cfg,
                        hidden_hardware_ids=[str(x) for x in command.hidden_ids if x],
                    )

                elif isinstance(command, SetAlertRules):
                    if not isinstance(command.rules, dict):
                        return False
                    new_cfg = dataclasses.replace(
                        cfg,
                        alert_rules=sanitize_alert_rules(command.rules),
                        alert_notify_tray=bool(command.notify_tray),
                        alert_rgb_override=bool(command.rgb_override),
                    )

                elif isinstance(command, SetTheme):
                    if not isinstance(command.theme, str) or command.theme not in VALID_THEMES:
                        return False
                    new_cfg = dataclasses.replace(cfg, theme=command.theme)

                elif isinstance(command, SetOsdEnabled):
                    if not isinstance(command.enabled, bool):
                        logger.warning("Comando SetOsdEnabled rejeitado: %r", command.enabled)
                        return False
                    new_cfg = dataclasses.replace(cfg, enable_osd=command.enabled)

                elif isinstance(command, SetOsdMetrics):
                    if not isinstance(command.metrics, tuple | list):
                        logger.warning("Comando SetOsdMetrics rejeitado: %r", command.metrics)
                        return False
                    unknown = [m for m in command.metrics if m not in OSD_METRIC_TO_CONFIG_ATTR]
                    if unknown:
                        logger.warning(
                            "Comando SetOsdMetrics rejeitado (desconhecidas): %r", unknown
                        )
                        return False
                    selected = set(command.metrics)
                    updates = {
                        attr: (key in selected) for key, attr in OSD_METRIC_TO_CONFIG_ATTR.items()
                    }
                    new_cfg = dataclasses.replace(cfg, **updates)

                elif isinstance(command, SetPollInterval):
                    sec = command.seconds
                    if (
                        isinstance(sec, bool)
                        or not isinstance(sec, int | float)
                        or not math.isfinite(sec)
                        or sec < 0.1
                        or sec > 60.0
                    ):
                        logger.warning("Comando SetPollInterval rejeitado: seconds=%r", sec)
                        return False
                    sec_f = float(sec)
                    new_cfg = dataclasses.replace(
                        cfg,
                        sensor_interval_s=sec_f,
                        rgb_interval_s=sec_f,
                        osd_interval_s=sec_f,
                    )

                elif isinstance(command, SetBackendEnabled):
                    if command.backend not in VALID_BACKEND_NAMES or not isinstance(
                        command.enabled, bool
                    ):
                        logger.warning("Comando SetBackendEnabled rejeitado: %r", command)
                        return False
                    attr_map = {
                        "sensors": "enable_sensors",
                        "rgb": "enable_rgb",
                        "osd": "enable_osd",
                    }
                    new_cfg = dataclasses.replace(
                        cfg,
                        **{attr_map[command.backend]: command.enabled},
                    )

                elif isinstance(command, SetOpenRgbSettings):
                    if not isinstance(command.path, str) or not isinstance(
                        command.auto_launch, bool
                    ):
                        logger.warning("Comando SetOpenRgbSettings rejeitado: %r", command)
                        return False
                    new_cfg = dataclasses.replace(
                        cfg,
                        openrgb_path=command.path.strip(),
                        openrgb_auto_launch=command.auto_launch,
                    )

                elif isinstance(command, SetUiSettings):
                    if (
                        not isinstance(command.start_minimized, bool)
                        or not isinstance(command.enable_tray, bool)
                        or not isinstance(command.autostart_enabled, bool)
                    ):
                        logger.warning("Comando SetUiSettings rejeitado: %r", command)
                        return False
                    new_cfg = dataclasses.replace(
                        cfg,
                        start_minimized=command.start_minimized,
                        enable_tray=command.enable_tray,
                        autostart_enabled=command.autostart_enabled,
                    )

                elif isinstance(command, SetTempUnit):
                    if not isinstance(command.unit, str) or command.unit not in VALID_TEMP_UNITS:
                        logger.warning("Comando SetTempUnit rejeitado: unit=%r", command.unit)
                        return False
                    new_cfg = dataclasses.replace(cfg, temp_unit=command.unit)

                elif isinstance(command, ToggleOsd | RgbOff | SetProfile | SaveProfile):
                    handled, exp_cfg = handle_experience_command(
                        command,
                        cfg,
                        self.state_store.enqueue_command,
                    )
                    if not handled:
                        return False
                    if exp_cfg is not None:
                        new_cfg = exp_cfg
                    else:
                        return True

                elif isinstance(command, ResetConfig):
                    new_cfg = HwPanelConfig()

                elif isinstance(command, SaveConfig):
                    try:
                        save_config(cfg, self._config_path)
                        return True
                    except Exception as exc:
                        logger.error("Falha ao salvar configuração: %s", exc)
                        return False

                else:
                    logger.warning("Comando desconhecido ignorado na fila: %r", command)
                    return False

                if new_cfg is not None:
                    self.config = new_cfg
                    self.state_store.set_config(new_cfg)
                    return True
                return False
        except Exception as exc:
            logger.error("Erro defensivo ao processar comando %r: %s", command, exc)
            return False

    def _run_command_loop(self) -> None:
        """Consome continuamente comandos da fila do ``StateStore`` sem bloquear a UI."""
        while not self._command_stop_event.is_set():
            try:
                cmd = self.state_store.command_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            self.apply_command(cmd)

    def start(self) -> None:
        """Inicia os workers habilitados na ordem direta: Comandos -> Sensores -> RGB -> OSD."""
        with self._lock:
            if self._started:
                return
            self._started = True
            self._start_monotonic = time.monotonic()
            self._initial_rss_bytes = get_process_rss_bytes()

        logger.info(
            "Iniciando HwPanel (RSS inicial=%.2f MB).",
            self._initial_rss_bytes / (1024.0 * 1024.0),
        )

        self._command_thread.start()
        if self.sensor_worker is not None:
            self.sensor_worker.start()
        if self.rgb_worker is not None:
            self.rgb_worker.start()
        if self.osd_worker is not None:
            self.osd_worker.start()

    def stop(self, join_timeout_s: float = 5.0) -> RunReport:
        """Para workers e libera recursos na ordem inversa estrita: 1º OSD, 2º RGB, 3º Sensores."""
        with self._lock:
            if not self._started or self._stopped:
                return self.get_report()
            self._stopped = True

        logger.info("Encerrando HwPanel em ordem inversa (1º OSD -> 2º RGB -> 3º Sensores)...")

        self._command_stop_event.set()
        if self._command_thread.is_alive():
            self._command_thread.join(timeout=join_timeout_s)

        # 1º OSD (release())
        if self.osd_worker is not None:
            self.osd_worker.request_stop()
            self.osd_worker.join(timeout=join_timeout_s)

        # 2º RGB (set_off() opcional/seguro + close())
        if self.rgb_worker is not None:
            self.rgb_worker.request_stop()
            self.rgb_worker.join(timeout=join_timeout_s)

        # 3º Sensores (close() na mesma thread dedicada do LHM)
        if self.sensor_worker is not None:
            self.sensor_worker.request_stop()
            self.sensor_worker.join(timeout=join_timeout_s)

        self._end_monotonic = time.monotonic()
        self._final_rss_bytes = get_process_rss_bytes()
        report = self.get_report()
        logger.info(
            "HwPanel encerrado | duração=%.2fs | RSS inicial=%.2f MB | RSS final=%.2f MB | "
            "delta=%+.2f MB | erros=%d %s | reconexões=%d %s",
            report.duration_s,
            report.initial_rss_bytes / (1024.0 * 1024.0),
            report.final_rss_bytes / (1024.0 * 1024.0),
            report.rss_delta_bytes / (1024.0 * 1024.0),
            report.total_errors,
            report.errors_by_backend,
            report.total_reconnects,
            report.reconnects_by_backend,
        )
        return report

    def get_report(self) -> RunReport:
        """Gera relatório instantâneo de memória RSS, erros e reconexões."""
        end_ts = self._end_monotonic if self._stopped else time.monotonic()
        duration = max(0.0, end_ts - self._start_monotonic) if self._started else 0.0
        final_rss = self._final_rss_bytes if self._stopped else get_process_rss_bytes()
        errors = {
            "sensors": self.sensor_worker.error_count if self.sensor_worker else 0,
            "rgb": self.rgb_worker.error_count if self.rgb_worker else 0,
            "osd": self.osd_worker.error_count if self.osd_worker else 0,
        }
        reconnects = {
            "sensors": self.sensor_worker.reconnect_count if self.sensor_worker else 0,
            "rgb": self.rgb_worker.reconnect_count if self.rgb_worker else 0,
            "osd": self.osd_worker.reconnect_count if self.osd_worker else 0,
        }
        return RunReport(
            duration_s=duration,
            initial_rss_bytes=self._initial_rss_bytes,
            final_rss_bytes=final_rss,
            rss_delta_bytes=final_rss - self._initial_rss_bytes,
            errors_by_backend=errors,
            reconnects_by_backend=reconnects,
            total_errors=sum(errors.values()),
            total_reconnects=sum(reconnects.values()),
        )

    def log_status_summary(self) -> None:
        """Registra no log um resumo periódico da saúde, telemetria e consumo RSS."""
        health_map = self.state_store.get_all_health()
        health_str = ", ".join(f"{name}={h.status.value}" for name, h in sorted(health_map.items()))
        snap = self.state_store.get_snapshot()
        osd_preview = format_osd_text(snap, self.config) if snap is not None else "sem snapshot"
        rss_mb = get_process_rss_bytes() / (1024.0 * 1024.0)
        report = self.get_report()
        logger.info(
            "Status HwPanel | saúde=[%s] | telemetria=[%s] | RSS=%.2f MB | "
            "erros=%d | reconexões=%d",
            health_str,
            osd_preview,
            rss_mb,
            report.total_errors,
            report.total_reconnects,
        )

    def run(self, duration_s: float | None = None) -> RunReport:
        """Executa o orquestrador até ``duration_s`` expirar ou ``KeyboardInterrupt``."""
        self.start()
        deadline = (
            time.monotonic() + duration_s if duration_s is not None and duration_s >= 0 else None
        )
        next_status_log = time.monotonic() + self.config.status_log_interval_s

        try:
            while True:
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    break
                if now >= next_status_log:
                    self.log_status_summary()
                    next_status_log = now + self.config.status_log_interval_s

                sleep_slice = 0.2
                if deadline is not None:
                    sleep_slice = min(sleep_slice, max(0.0, deadline - now))
                time.sleep(sleep_slice)
        except KeyboardInterrupt:
            logger.info("Interrupção recebida (Ctrl+C); iniciando desligamento limpo.")
        finally:
            report = self.stop()
        return report


def _instantiate_backend_class(cls: type[Any], kwargs_candidates: dict[str, Any]) -> Any:
    """Instancia classe de backend repassando apenas argumentos aceitos pela assinatura."""
    try:
        sig = inspect.signature(cls)
    except (TypeError, ValueError):
        return cls()

    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    filtered = {k: v for k, v in kwargs_candidates.items() if has_var_kw or k in sig.parameters}
    return cls(**filtered)


def _find_backend_class(
    module: Any,
    preferred_names: tuple[str, ...],
    required_methods: tuple[str, ...],
) -> type[Any] | None:
    """Localiza classe concreta de backend no módulo carregado tardiamente."""
    for name in preferred_names:
        candidate = getattr(module, name, None)
        if inspect.isclass(candidate):
            return candidate

    for _, obj in inspect.getmembers(module, inspect.isclass):
        if obj.__module__ != module.__name__:
            continue
        if all(callable(getattr(obj, m, None)) for m in required_methods):
            return obj
    return None


def _adapt_color_fn(fn: Any) -> ColorFn | None:
    """Adapta ``temp_to_color`` do backend RGB real para a assinatura ``ColorFn``."""
    if not callable(fn):
        return None
    try:
        sig = inspect.signature(fn)
        param_count = len(sig.parameters)
    except (TypeError, ValueError):
        param_count = 3

    def _wrapped(temp: float, t_min: float, t_max: float) -> tuple[int, int, int]:
        if param_count >= 3:
            res = fn(temp, t_min, t_max)
        elif param_count == 1:
            res = fn(temp)
        else:
            res = default_temp_to_color(temp, t_min, t_max)
        return (int(res[0]), int(res[1]), int(res[2]))

    return _wrapped


def build_real_backends(
    config: HwPanelConfig,
) -> tuple[
    Callable[[], SensorBackend] | None,
    Callable[[], RgbBackend] | None,
    Callable[[], OsdBackend] | None,
    ColorFn | None,
]:
    """Carrega backends reais tardiamente via ``importlib`` sem imports estáticos."""
    sensor_factory: Callable[[], SensorBackend] | None = None
    rgb_factory: Callable[[], RgbBackend] | None = None
    osd_factory: Callable[[], OsdBackend] | None = None
    color_fn: ColorFn | None = None

    if config.enable_sensors:
        try:
            sensors_mod = importlib.import_module("backends.sensors_lhm")
            sensor_cls = _find_backend_class(
                sensors_mod,
                ("LhmSensorBackend", "SensorsLhmBackend", "LibreHardwareMonitorBackend"),
                ("open", "read", "close", "health"),
            )
            if sensor_cls is None:
                raise ImportError("Nenhuma classe SensorBackend encontrada em backends.sensors_lhm")

            def _make_sensor(cls: type[Any] = sensor_cls) -> SensorBackend:
                return _instantiate_backend_class(  # type: ignore[no-any-return]
                    cls,
                    {
                        "gpu_name_filter": config.gpu_name_filter,
                        "enable_storage": config.lhm_enable_storage,
                        "enable_network": config.lhm_enable_network,
                    },
                )

            sensor_factory = _make_sensor
        except Exception as exc:
            logger.error("Backend real 'sensors_lhm' indisponível: %s", exc)

    if config.enable_rgb:
        try:
            rgb_mod = importlib.import_module("backends.rgb_openrgb")
            color_fn = _adapt_color_fn(getattr(rgb_mod, "temp_to_color", None))
            rgb_cls = _find_backend_class(
                rgb_mod,
                ("OpenRgbBackend", "RgbOpenRgbBackend"),
                ("connect", "list_devices", "set_color", "set_off", "close", "health"),
            )
            if rgb_cls is None:
                raise ImportError("Nenhuma classe RgbBackend encontrada em backends.rgb_openrgb")

            def _make_rgb(cls: type[Any] = rgb_cls) -> RgbBackend:
                return _instantiate_backend_class(  # type: ignore[no-any-return]
                    cls,
                    {
                        "host": config.openrgb_host,
                        "port": config.openrgb_port,
                        "client_name": "HwPanel",
                        "name": "HwPanel",
                        "restore_on_close": not config.rgb_off_on_exit,
                    },
                )

            rgb_factory = _make_rgb
        except Exception as exc:
            logger.error("Backend real 'rgb_openrgb' indisponível: %s", exc)

    if config.enable_osd:
        try:
            osd_mod = importlib.import_module("backends.osd_rtss")
            osd_cls = _find_backend_class(
                osd_mod,
                ("RtssOsdBackend", "OsdRtssBackend"),
                ("open", "update", "release", "health"),
            )
            if osd_cls is None:
                raise ImportError("Nenhuma classe OsdBackend encontrada em backends.osd_rtss")

            def _make_osd(cls: type[Any] = osd_cls) -> OsdBackend:
                return _instantiate_backend_class(  # type: ignore[no-any-return]
                    cls,
                    {
                        "owner": config.rtss_app_name,
                        "app_name": config.rtss_app_name,
                        "owner_name": config.rtss_app_name,
                        "backoff_schedule": config.backoff_schedule_s,
                    },
                )

            osd_factory = _make_osd
        except Exception as exc:
            logger.error("Backend real 'osd_rtss' indisponível: %s", exc)

    return sensor_factory, rgb_factory, osd_factory, color_fn


def _build_fake_backends() -> tuple[SensorBackend, RgbBackend, OsdBackend]:
    """Importa e instancia os fakes apenas sob demanda (``--use-fakes``)."""
    fakes_mod = importlib.import_module("tests.fakes")
    sensors, rgb, osd, _ = fakes_mod.build_fake_suite()
    return sensors, rgb, osd


def _configure_logging(log_level: str) -> None:
    """Configura logging em console e arquivo rotacionado em ``%APPDATA%\\HwPanel\\logs``."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    try:
        logs_dir = get_logs_dir()
        logs_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            logs_dir / "hwpanel.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handlers.append(file_handler)
    except OSError as exc:
        logging.getLogger(__name__).warning(
            "Log em arquivo indisponível (%s); usando console.", exc
        )

    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _show_fatal_error_dialog(title: str, message: str) -> None:
    """Exibe MessageBox Win32 amigável apenas quando congelado (PyInstaller --noconsole)."""
    if not is_frozen():
        return
    try:
        windll = getattr(ctypes, "windll", None)
        if windll is not None:
            windll.user32.MessageBoxW(0, str(message), str(title), 0x10)
    except Exception:
        pass


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Analisa argumentos de linha de comando do ``app.py``."""
    parser = argparse.ArgumentParser(
        prog="hwpanel",
        description="HwPanel — Monitoramento térmico, controle RGB e OSD RTSS.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=False,
        help="Executa sem interface gráfica (modo daemon/CLI).",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Caminho opcional para arquivo de configuração TOML ou JSON.",
    )
    parser.add_argument(
        "--use-fakes",
        action="store_true",
        help="Usa backends simulados (FakeSensors, FakeRgb, FakeOsd).",
    )
    parser.add_argument(
        "--allow-non-admin",
        action="store_true",
        help="Permite iniciar em modo degradado mesmo sem privilégio de Administrador.",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Duração máxima de execução em segundos (ex.: 1800 para teste de 30 min).",
    )
    parser.add_argument(
        "--log-level",
        type=str,
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Nível de verbosidade do log.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada unificado do HwPanel (GUI por padrão ou ``--headless``)."""
    args = parse_args(argv)
    _configure_logging(args.log_level)

    config_warning: str | None = None
    try:
        if args.config is not None:
            config = load_config(args.config)
        elif args.headless:
            config = HwPanelConfig()
        else:
            config, config_warning = load_user_config()
    except Exception as exc:
        msg = f"Erro fatal ao carregar configuração: {exc}"
        logger.error("%s", msg)
        _show_fatal_error_dialog("HwPanel — Erro de Configuração", msg)
        return 1

    try:
        enforce_admin_policy(
            config,
            allow_non_admin=args.allow_non_admin,
            use_fakes=args.use_fakes,
        )
    except PermissionError as exc:
        _show_fatal_error_dialog("HwPanel — Privilégio de Administrador Necessário", str(exc))
        return 2

    state_store = StateStore()
    state_store.set_config_warning(config_warning)

    openrgb_launcher: Any | None = None
    if not args.use_fakes and config.enable_rgb and config.openrgb_auto_launch:
        try:
            launcher_mod = load_packaging_module("openrgb_launcher")
            openrgb_launcher = launcher_mod.OpenRgbLauncher(
                executable_path=config.openrgb_path or None,
                host=config.openrgb_host,
                port=config.openrgb_port,
            )
            openrgb_launcher.ensure_running()
        except Exception as exc:
            logger.warning("Auto-inicialização do OpenRGB indisponível: %s", exc)

    if args.use_fakes:
        sensor_b, rgb_b, osd_b = _build_fake_backends()
        orchestrator = HwPanelOrchestrator(
            config=config,
            state_store=state_store,
            sensor_backend=sensor_b,
            rgb_backend=rgb_b,
            osd_backend=osd_b,
            config_path=args.config,
        )
    else:
        sensor_f, rgb_f, osd_f, color_fn = build_real_backends(config)
        orchestrator = HwPanelOrchestrator(
            config=config,
            state_store=state_store,
            sensor_backend=sensor_f,
            rgb_backend=rgb_f,
            osd_backend=osd_f,
            color_fn=color_fn,
            config_path=args.config,
        )

    try:
        if args.headless:
            orchestrator.run(duration_s=args.duration)
            return 0

        try:
            app_window_mod = importlib.import_module("ui.app_window")
        except Exception as exc:
            msg = f"Falha ao carregar interface gráfica CustomTkinter: {exc}"
            logger.error("%s", msg)
            _show_fatal_error_dialog("HwPanel — Erro de Interface", msg)
            return 1

        return int(app_window_mod.run_gui(orchestrator, state_store))
    finally:
        if openrgb_launcher is not None:
            try:
                openrgb_launcher.stop_if_started()
            except Exception as exc:
                logger.warning("Erro ao encerrar instância própria do OpenRGB: %s", exc)


if __name__ == "__main__":
    sys.exit(main())
