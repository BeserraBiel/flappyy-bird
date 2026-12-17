"""Backend RGB via OpenRGB SDK com mapeamento térmico, isolamento de falhas e backoff."""

import atexit
import logging
import math
import threading
import time
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, overload

from openrgb import OpenRGBClient
from openrgb.utils import DeviceType, ModeColors, OpenRGBDisconnected, RGBColor

from core.models import BackendHealth, BackendStatus, Snapshot

logger = logging.getLogger(__name__)

BACKOFF_SCHEDULE_SECONDS: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0)
FALLBACK_COLD_COLOR: tuple[int, int, int] = (0, 0, 255)
HOT_COLOR: tuple[int, int, int] = (255, 0, 0)
TARGET_DEVICE_TYPES: frozenset[DeviceType] = frozenset({DeviceType.DRAM, DeviceType.GPU})
TARGET_DEVICE_TYPE_NAMES: frozenset[str] = frozenset({"DRAM", "GPU"})
VALID_TARGETS: tuple[str, ...] = ("gpu", "ram")

# TODO: Confirmar nomes reais dos modos da XPG D35 e Gigabyte RX 7600
# via 'python tools/rgb_test.py --list'
DEFAULT_PREFERRED_MODES: tuple[str, ...] = ("Direct", "Static")


def _select_target_temperature(snapshot: Snapshot | None, target: str) -> float | None:
    """Seleciona a temperatura em °C apropriada para o gradiente de cada alvo.

    - ``"gpu"``: usa ``snapshot.gpu_temp`` (fallback ``gpu_hotspot``, depois ``cpu_temp``).
    - ``"ram"``: usa ``snapshot.cpu_temp`` (fallback ``gpu_temp``), pois módulos XPG D35
      não expõem sensor térmico confiável via SMBus no LHM.
    """
    if snapshot is None:
        return None

    def _valid(v: float | None) -> float | None:
        if v is None or isinstance(v, bool) or not math.isfinite(v):
            return None
        return float(v)

    cpu = _valid(snapshot.cpu_temp)
    gpu = _valid(snapshot.gpu_temp)
    hotspot = _valid(snapshot.gpu_hotspot)

    if target == "gpu":
        for val in (gpu, hotspot, cpu):
            if val is not None:
                return val
        return None

    for val in (cpu, gpu, hotspot):
        if val is not None:
            return val
    return None


def target_color(
    target_cfg: Mapping[str, Any],
    snapshot: Snapshot | None,
    *,
    target: str = "gpu",
) -> tuple[int, int, int]:
    """Calcula cor ``(r, g, b)`` pura para um alvo (``'gpu'`` ou ``'ram'``).

    - ``mode == "off"`` → ``(0, 0, 0)``.
    - ``mode == "static"`` → cor fixa clampada em ``0..255``.
    - ``mode == "temp_gradient"`` → gradiente azul→vermelho usando temperatura do alvo
      (GPU usa ``gpu_temp``; RAM usa ``cpu_temp`` com fallback para ``gpu_temp``).
    """
    mode = str(target_cfg.get("mode", "static")).lower()
    if mode == "off":
        return (0, 0, 0)

    if mode == "temp_gradient":
        grad = target_cfg.get("gradient", (40.0, 85.0))
        if isinstance(grad, list | tuple) and len(grad) == 2:
            t_min, t_max = float(grad[0]), float(grad[1])
        else:
            t_min, t_max = (40.0, 85.0)
        if t_max <= t_min:
            t_min, t_max = (40.0, 85.0)
        temp = _select_target_temperature(snapshot, target)
        return temp_to_color(temp, t_min=t_min, t_max=t_max)

    raw_color = target_cfg.get("color", (0, 120, 255))
    if isinstance(raw_color, list | tuple) and len(raw_color) == 3:
        return (
            _clamp_channel(raw_color[0]),
            _clamp_channel(raw_color[1]),
            _clamp_channel(raw_color[2]),
        )
    return (0, 120, 255)


def temp_to_color(
    temp: float | None,
    t_min: float = 40.0,
    t_max: float = 85.0,
) -> tuple[int, int, int]:
    """Converte temperatura (°C) em cor RGB no gradiente suave azul → vermelho.

    - ``temp <= t_min`` → azul frio ``(0, 0, 255)``.
    - ``temp >= t_max`` → vermelho quente ``(255, 0, 0)``.
    - ``temp is None`` ou ``NaN`` → fallback seguro azul frio ``(0, 0, 255)``.
    - Levanta ``ValueError`` se ``t_max <= t_min`` ou se os limites não forem finitos.
    """
    if (
        isinstance(t_min, bool)
        or isinstance(t_max, bool)
        or not (math.isfinite(t_min) and math.isfinite(t_max))
        or t_max <= t_min
    ):
        raise ValueError(
            f"Limites térmicos inválidos: t_min={t_min!r}, t_max={t_max!r} (requer t_max > t_min)."
        )

    if temp is None or isinstance(temp, bool) or math.isnan(temp):
        return FALLBACK_COLD_COLOR

    if temp <= t_min:
        return FALLBACK_COLD_COLOR
    if temp >= t_max:
        return HOT_COLOR

    ratio = max(0.0, min(1.0, (temp - t_min) / (t_max - t_min)))
    red = max(0, min(255, round(255.0 * ratio)))
    blue = max(0, min(255, round(255.0 * (1.0 - ratio))))
    return (red, 0, blue)


def _clamp_channel(value: int | float) -> int:
    """Valida e limita um canal de cor RGB ao intervalo inteiro ``0..255``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or math.isnan(value):
        raise ValueError(f"Canal RGB inválido: {value!r}")
    if math.isinf(value):
        return 255 if value > 0 else 0
    return max(0, min(255, round(value)))


@dataclass(frozen=True)
class _SavedDeviceState:
    """Snapshot do modo e cores originais de um dispositivo RGB alvo."""

    device_key: tuple[int, str, str]
    fallback_key: tuple[str, str]
    mode_name: str | None
    mode_index: int | None
    color_mode: Any
    colors: tuple[RGBColor, ...]


class OpenRgbBackend:
    """Implementação de ``RgbBackend`` sobre OpenRGB SDK (apenas DRAM e GPU)."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 6742,
        client_name: str = "HwPanel",
        socket_timeout: float = 2.5,
        preferred_modes: Sequence[str] = DEFAULT_PREFERRED_MODES,
        restore_on_close: bool = True,
        register_atexit: bool = True,
        client_factory: Callable[..., Any] | None = None,
        monotonic_fn: Callable[[], float] = time.monotonic,
        time_fn: Callable[[], float] = time.time,
    ) -> None:
        self._host = host
        self._port = port
        self._client_name = client_name
        self._socket_timeout = max(0.1, float(socket_timeout))
        self._preferred_modes = tuple(preferred_modes) or DEFAULT_PREFERRED_MODES
        self._restore_on_close = restore_on_close
        self._client_factory: Callable[..., Any] = client_factory or OpenRGBClient
        self._monotonic_fn = monotonic_fn
        self._time_fn = time_fn

        self._lock = threading.RLock()
        self._client: Any | None = None
        self._last_ok_ts: float | None = None
        self._health = BackendHealth(
            status=BackendStatus.STARTING,
            message="Aguardando conexão ao OpenRGB SDK.",
            last_ok_ts=None,
        )

        self._failure_count = 0
        self._next_retry_at = 0.0
        self._initial_states: dict[tuple[int, str, str], _SavedDeviceState] = {}
        self._mode_initialized: set[tuple[int, str, str]] = set()
        self._fallback_warned: set[tuple[int, str, str]] = set()
        self._target_health: dict[str, BackendHealth] = {
            "gpu": BackendHealth(BackendStatus.STARTING, "Aguardando OpenRGB"),
            "ram": BackendHealth(BackendStatus.STARTING, "Aguardando OpenRGB"),
        }

        self._atexit_cb: Callable[[], None] | None = None
        if register_atexit:
            weak_self = weakref.ref(self)

            def _cleanup() -> None:
                instance = weak_self()
                if instance is not None:
                    try:
                        instance.close()
                    except Exception:
                        pass

            self._atexit_cb = _cleanup
            atexit.register(_cleanup)

    def health(self) -> BackendHealth:
        """Retorna o último ``BackendHealth`` consolidado."""
        with self._lock:
            return self._health

    def target_health(self, target: str) -> BackendHealth:
        """Retorna o ``BackendHealth`` isolado do alvo ``'gpu'`` ou ``'ram'``."""
        with self._lock:
            return self._target_health.get(
                target,
                BackendHealth(BackendStatus.ERROR, f"Alvo RGB desconhecido: {target!r}"),
            )

    def get_target_health(self) -> dict[str, BackendHealth]:
        """Retorna cópia do mapa de saúde por alvo (``'gpu'`` e ``'ram'``)."""
        with self._lock:
            return dict(self._target_health)

    def rescan_devices(self) -> dict[str, list[dict[str, Any]]]:
        """Força atualização da lista de dispositivos junto ao servidor OpenRGB SDK."""
        with self._lock:
            if self._client is None:
                self._failure_count = 0
                self._next_retry_at = 0.0
                self.connect()
            elif self._client is not None:
                try:
                    # Reconecta ou força update completo da lista de controladores do SDK
                    update_fn = getattr(self._client, "update", None)
                    if callable(update_fn):
                        update_fn()
                except Exception as exc:
                    logger.debug("Reabrindo cliente OpenRGB durante rescan: %s", exc)
                    self._safe_disconnect_client(self._client)
                    self._client = None
                    self._failure_count = 0
                    self._next_retry_at = 0.0
                    self.connect()
            return self.list_devices_by_target()

    def list_devices_by_target(self) -> dict[str, list[dict[str, Any]]]:
        """Retorna dispositivos detectados agrupados em ``{'gpu': [...], 'ram': [...]}``."""
        devices = self.list_devices()
        grouped: dict[str, list[dict[str, Any]]] = {"gpu": [], "ram": []}
        for dev in devices:
            t_name = str(dev.get("type", "")).upper()
            if t_name == "GPU":
                grouped["gpu"].append(dev)
            elif t_name == "DRAM":
                grouped["ram"].append(dev)
        with self._lock:
            now = self._time_fn()
            if self._client is not None:
                for tgt in VALID_TARGETS:
                    if grouped[tgt]:
                        self._target_health[tgt] = BackendHealth(
                            BackendStatus.OK,
                            f"{len(grouped[tgt])} dispositivo(s) detectado(s).",
                            now,
                        )
                    else:
                        self._target_health[tgt] = BackendHealth(
                            BackendStatus.DISCONNECTED,
                            "Dispositivo não encontrado no OpenRGB.",
                            self._target_health[tgt].last_ok_ts,
                        )
        return grouped

    def connect(self) -> None:
        """Conecta ao servidor OpenRGB SDK respeitando timeout local e backoff."""
        with self._lock:
            if self._client is not None:
                return

            now_mono = self._monotonic_fn()
            if now_mono < self._next_retry_at:
                remaining = self._next_retry_at - now_mono
                logger.debug(
                    "Reconexão OpenRGB aguardando backoff (restam %.2fs).",
                    remaining,
                )
                return

            try:
                client = self._client_factory(
                    address=self._host,
                    port=self._port,
                    name=self._client_name,
                )
                self._apply_socket_timeout(client)
                devices = list(getattr(client, "devices", ()) or ())
            except Exception as exc:
                self._schedule_backoff(exc)
                return

            self._client = client
            self._failure_count = 0
            self._next_retry_at = 0.0
            self._mode_initialized.clear()
            self._fallback_warned.clear()

            self._capture_initial_states(devices)
            target_count = sum(1 for dev in devices if self._is_target_device(dev))
            self._last_ok_ts = self._time_fn()

            if target_count == 0:
                msg = (
                    f"Conectado ao OpenRGB ({self._host}:{self._port}), "
                    "porém nenhum dispositivo DRAM/GPU foi detectado."
                )
                logger.warning(msg)
            else:
                msg = (
                    f"Conectado ao OpenRGB ({self._host}:{self._port}) "
                    f"com {target_count} dispositivo(s) alvo (DRAM/GPU)."
                )
                logger.info(msg)

            self._health = BackendHealth(
                status=BackendStatus.OK,
                message=msg,
                last_ok_ts=self._last_ok_ts,
            )

    def list_devices(self) -> list[dict[str, Any]]:
        """Lista todos os dispositivos reportados pelo OpenRGB (`name`, `type`, `modes`)."""
        with self._lock:
            if self._client is None:
                self.connect()
                if self._client is None:
                    return []

            client = self._client
            try:
                update_fn = getattr(client, "update", None)
                if callable(update_fn):
                    update_fn()
                devices = list(getattr(client, "devices", ()) or ())
                result: list[dict[str, Any]] = []
                for dev in devices:
                    modes = [
                        str(getattr(m, "name", m)) for m in (getattr(dev, "modes", None) or ())
                    ]
                    active_mode_name, _, _ = self._resolve_active_mode_info(dev)
                    result.append(
                        {
                            "name": str(getattr(dev, "name", "Unknown")),
                            "type": self._device_type_name(getattr(dev, "type", None)),
                            "modes": modes,
                            "active_mode": active_mode_name,
                        }
                    )
                self._last_ok_ts = self._time_fn()
                self._health = BackendHealth(
                    status=BackendStatus.OK,
                    message=f"{len(result)} dispositivo(s) listado(s) no OpenRGB.",
                    last_ok_ts=self._last_ok_ts,
                )
                return result
            except (OpenRGBDisconnected, ConnectionError, TimeoutError, OSError) as exc:
                self._mark_disconnected(exc)
                return []
            except Exception as exc:
                logger.error("Erro inesperado ao listar dispositivos OpenRGB: %s", exc)
                self._health = BackendHealth(
                    status=BackendStatus.ERROR,
                    message=f"Erro ao listar dispositivos OpenRGB: {exc}",
                    last_ok_ts=self._last_ok_ts,
                )
                return []

    @overload
    def set_color(self, r: int, g: int, b: int) -> None: ...

    @overload
    def set_color(self, target: str, r: int, g: int, b: int) -> None: ...

    def set_color(self, *args: Any) -> None:
        """Aplica cor RGB em ambos os alvos ``(r, g, b)`` ou em um alvo ``(target, r, g, b)``."""
        if len(args) == 3:
            r, g, b = args
            self._apply_rgb(r, g, b, target=None)
        elif len(args) == 4:
            target, r, g, b = args
            self.set_target_color(str(target), r, g, b)
        else:
            raise TypeError(
                "set_color espera (r, g, b) ou (target, r, g, b)."
            )

    def set_target_color(self, target: str, r: int, g: int, b: int) -> None:
        """Aplica cor ``(r, g, b)`` exclusivamente no alvo ``'gpu'`` ou ``'ram'``."""
        if target not in VALID_TARGETS:
            logger.warning("Alvo RGB inválido em set_target_color: %r", target)
            return
        self._apply_rgb(r, g, b, target=target)

    def set_off(self, target: str | None = None) -> None:
        """Apaga (``0, 0, 0``) ambos os alvos ou apenas ``target`` (``'gpu'``/``'ram'``)."""
        if target is not None and target not in VALID_TARGETS:
            logger.warning("Alvo RGB inválido em set_off: %r", target)
            return
        self._apply_rgb(0, 0, 0, target=target)

    def set_effect(self, target: str, effect: str) -> None:
        """Aplica um modo nativo real (vindo de ``list_devices()``) no alvo informado."""
        if target not in VALID_TARGETS:
            logger.warning("Alvo RGB inválido em set_effect: %r", target)
            return
        effect_clean = str(effect or "").strip()
        if not effect_clean:
            logger.warning("Efeito vazio ignorado para alvo '%s'.", target)
            return

        with self._lock:
            if self._client is None:
                self.connect()
                if self._client is None:
                    self._target_health[target] = BackendHealth(
                        BackendStatus.DISCONNECTED,
                        "OpenRGB desconectado.",
                        self._target_health[target].last_ok_ts,
                    )
                    return

            client = self._client
            try:
                devices = list(getattr(client, "devices", ()) or ())
            except (OpenRGBDisconnected, ConnectionError, TimeoutError, OSError) as exc:
                self._mark_disconnected(exc)
                return
            except Exception as exc:
                self._target_health[target] = BackendHealth(
                    BackendStatus.ERROR,
                    f"Erro ao acessar dispositivos: {exc}",
                    self._target_health[target].last_ok_ts,
                )
                return

            targets = [
                (idx, dev)
                for idx, dev in enumerate(devices)
                if self._device_target(dev) == target
            ]
            if not targets:
                self._target_health[target] = BackendHealth(
                    BackendStatus.DISCONNECTED,
                    "Dispositivo não encontrado no OpenRGB.",
                    self._target_health[target].last_ok_ts,
                )
                return

            succeeded: list[str] = []
            errors: list[str] = []
            disconnect_exc: Exception | None = None

            for idx, dev in targets:
                dev_name = str(getattr(dev, "name", f"device-{idx}"))
                dev_key = self._make_device_key(idx, dev)
                raw_modes = list(getattr(dev, "modes", None) or ())
                mode_map = {
                    str(getattr(m, "name", m)).lower(): str(getattr(m, "name", m))
                    for m in raw_modes
                }
                real_mode = mode_map.get(effect_clean.lower())
                if real_mode is None:
                    errors.append(f"{dev_name}: modo '{effect_clean}' indisponível")
                    continue
                try:
                    set_mode_fn = getattr(dev, "set_mode", None)
                    if callable(set_mode_fn):
                        set_mode_fn(real_mode)
                    # Ao sair de Direct/Static para efeito nativo, forçamos re-seleção depois
                    self._mode_initialized.discard(dev_key)
                    succeeded.append(dev_name)
                except (OpenRGBDisconnected, ConnectionError, TimeoutError) as exc:
                    disconnect_exc = exc
                    errors.append(f"{dev_name}: {exc}")
                except Exception as exc:
                    errors.append(f"{dev_name}: {exc}")

            if disconnect_exc is not None:
                self._mark_disconnected(disconnect_exc)
                return

            now = self._time_fn()
            if succeeded:
                self._last_ok_ts = now
            if errors:
                self._target_health[target] = BackendHealth(
                    BackendStatus.ERROR,
                    "; ".join(errors),
                    now if succeeded else self._target_health[target].last_ok_ts,
                )
            else:
                self._target_health[target] = BackendHealth(
                    BackendStatus.OK,
                    f"Efeito '{effect_clean}' aplicado em {len(succeeded)} dispositivo(s).",
                    now,
                )

    def close(self) -> None:
        """Restaura modos originais (se configurado) e desconecta com segurança (idempotente)."""
        with self._lock:
            if self._atexit_cb is not None:
                atexit.unregister(self._atexit_cb)
                self._atexit_cb = None

            client = self._client
            if client is None:
                self._mode_initialized.clear()
                self._fallback_warned.clear()
                self._initial_states.clear()
                return

            try:
                if self._restore_on_close and self._initial_states:
                    self._restore_initial_states(client)
            finally:
                self._safe_disconnect_client(client)
                self._client = None
                self._mode_initialized.clear()
                self._fallback_warned.clear()
                self._initial_states.clear()
                self._failure_count = 0
                self._next_retry_at = 0.0
                self._health = BackendHealth(
                    status=BackendStatus.DISCONNECTED,
                    message="Conexão OpenRGB encerrada.",
                    last_ok_ts=self._last_ok_ts,
                )

    def _apply_rgb(self, r: int, g: int, b: int, *, target: str | None = None) -> None:
        """Rotina interna comum para ``set_color`` e ``set_off`` com isolamento por alvo/dispositivo."""
        with self._lock:
            try:
                r_clamped = _clamp_channel(r)
                g_clamped = _clamp_channel(g)
                b_clamped = _clamp_channel(b)
            except ValueError as exc:
                logger.error("Parâmetros RGB inválidos (%r, %r, %r): %s", r, g, b, exc)
                self._health = BackendHealth(
                    status=BackendStatus.ERROR,
                    message=str(exc),
                    last_ok_ts=self._last_ok_ts,
                )
                return

            if self._client is None:
                self.connect()
                if self._client is None:
                    if target is not None:
                        self._target_health[target] = BackendHealth(
                            BackendStatus.DISCONNECTED,
                            "OpenRGB desconectado.",
                            self._target_health[target].last_ok_ts,
                        )
                    return

            client = self._client
            try:
                devices = list(getattr(client, "devices", ()) or ())
            except (OpenRGBDisconnected, ConnectionError, TimeoutError, OSError) as exc:
                self._mark_disconnected(exc)
                return
            except Exception as exc:
                logger.error("Falha ao obter lista de dispositivos OpenRGB: %s", exc)
                self._health = BackendHealth(
                    status=BackendStatus.ERROR,
                    message=f"Falha ao acessar dispositivos OpenRGB: {exc}",
                    last_ok_ts=self._last_ok_ts,
                )
                return

            if target is not None:
                targets = [
                    (idx, dev)
                    for idx, dev in enumerate(devices)
                    if self._device_target(dev) == target
                ]
            else:
                targets = [
                    (idx, dev) for idx, dev in enumerate(devices) if self._is_target_device(dev)
                ]

            if not targets:
                if target is not None:
                    self._target_health[target] = BackendHealth(
                        status=BackendStatus.DISCONNECTED,
                        message="Dispositivo não encontrado no OpenRGB.",
                        last_ok_ts=self._target_health[target].last_ok_ts,
                    )
                    return
                self._last_ok_ts = self._time_fn()
                self._health = BackendHealth(
                    status=BackendStatus.OK,
                    message="Nenhum dispositivo DRAM/GPU disponível para aplicar cor.",
                    last_ok_ts=self._last_ok_ts,
                )
                return

            color = RGBColor(r_clamped, g_clamped, b_clamped)
            succeeded: list[str] = []
            device_errors: list[tuple[str, Exception]] = []
            disconnect_exc: Exception | None = None

            for idx, dev in targets:
                dev_name = str(getattr(dev, "name", f"device-{idx}"))
                dev_key = self._make_device_key(idx, dev)
                try:
                    self._ensure_device_mode(dev_key, dev)
                    dev.set_color(color)
                    succeeded.append(dev_name)
                except (OpenRGBDisconnected, ConnectionError, TimeoutError) as exc:
                    disconnect_exc = exc
                    device_errors.append((dev_name, exc))
                    logger.warning(
                        "Queda de conexão OpenRGB ao atualizar %r: %s",
                        dev_name,
                        exc,
                    )
                except Exception as exc:
                    device_errors.append((dev_name, exc))
                    logger.error(
                        "Falha isolada ao atualizar RGB do dispositivo %r: %s",
                        dev_name,
                        exc,
                    )

            if disconnect_exc is not None:
                self._mark_disconnected(disconnect_exc)
                return

            now = self._time_fn()
            if succeeded:
                self._last_ok_ts = now

            if target is not None:
                if device_errors:
                    summary = "; ".join(f"{name}: {err}" for name, err in device_errors)
                    self._target_health[target] = BackendHealth(
                        status=BackendStatus.ERROR,
                        message=f"Falha em {target.upper()} ({summary})",
                        last_ok_ts=now if succeeded else self._target_health[target].last_ok_ts,
                    )
                else:
                    self._target_health[target] = BackendHealth(
                        status=BackendStatus.OK,
                        message=f"RGB ({r_clamped}, {g_clamped}, {b_clamped}) aplicado.",
                        last_ok_ts=now,
                    )
                return

            if device_errors:
                failed_summary = "; ".join(f"{name}: {err}" for name, err in device_errors)
                prefix = "Falha parcial" if succeeded else "Falha"
                self._health = BackendHealth(
                    status=BackendStatus.ERROR,
                    message=f"{prefix} ao aplicar RGB ({failed_summary})",
                    last_ok_ts=self._last_ok_ts,
                )
                return

            self._health = BackendHealth(
                status=BackendStatus.OK,
                message=(
                    f"RGB ({r_clamped}, {g_clamped}, {b_clamped}) aplicado em "
                    f"{len(succeeded)} dispositivo(s) (DRAM/GPU)."
                ),
                last_ok_ts=self._last_ok_ts,
            )

    def _ensure_device_mode(self, dev_key: tuple[int, str, str], dev: Any) -> None:
        """Seleciona modo controlável case-insensitive (ex.: Direct → fallback Static)."""
        # TODO: Confirmar nomes reais dos modos da XPG D35 e Gigabyte RX 7600
        # via 'python tools/rgb_test.py --list'
        raw_modes = list(getattr(dev, "modes", None) or ())
        if not raw_modes:
            if dev_key not in self._fallback_warned:
                logger.warning(
                    "Dispositivo %r não reportou lista de modos; enviando set_color direto.",
                    dev_key[1],
                )
                self._fallback_warned.add(dev_key)
            return

        available_by_lower: dict[str, str] = {}
        for mode in raw_modes:
            mode_name = str(getattr(mode, "name", mode))
            available_by_lower.setdefault(mode_name.lower(), mode_name)

        matched_name: str | None = None
        matched_rank = -1
        for rank, candidate in enumerate(self._preferred_modes):
            found = available_by_lower.get(candidate.lower())
            if found is not None:
                matched_name = found
                matched_rank = rank
                break

        if matched_name is None:
            if dev_key not in self._fallback_warned:
                logger.warning(
                    "Nenhum modo preferencial %s encontrado em %r (disponíveis: %s); "
                    "mantendo modo ativo.",
                    self._preferred_modes,
                    dev_key[1],
                    list(available_by_lower.values()),
                )
                self._fallback_warned.add(dev_key)
            return

        if matched_rank > 0 and dev_key not in self._fallback_warned:
            logger.warning(
                "Modo primário %r indisponível em %r; usando fallback %r.",
                self._preferred_modes[0],
                dev_key[1],
                matched_name,
            )
            self._fallback_warned.add(dev_key)

        active_name, _, _ = self._resolve_active_mode_info(dev)
        already_active = (
            dev_key in self._mode_initialized
            and active_name is not None
            and active_name.lower() == matched_name.lower()
        )
        if already_active or (dev_key in self._mode_initialized and active_name is None):
            return

        set_mode_fn = getattr(dev, "set_mode", None)
        if callable(set_mode_fn):
            set_mode_fn(matched_name)
        self._mode_initialized.add(dev_key)

    def _capture_initial_states(self, devices: Sequence[Any]) -> None:
        """Captura modo e cores iniciais dos dispositivos alvo ainda não registrados."""
        for idx, dev in enumerate(devices):
            if not self._is_target_device(dev):
                continue
            dev_key = self._make_device_key(idx, dev)
            if dev_key in self._initial_states:
                continue
            try:
                mode_name, mode_index, color_mode = self._resolve_active_mode_info(dev)
                raw_colors = tuple(getattr(dev, "colors", None) or ())
                self._initial_states[dev_key] = _SavedDeviceState(
                    device_key=dev_key,
                    fallback_key=(dev_key[1], dev_key[2]),
                    mode_name=mode_name,
                    mode_index=mode_index,
                    color_mode=color_mode,
                    colors=raw_colors,
                )
            except Exception as exc:
                logger.debug(
                    "Não foi possível capturar estado inicial de %r: %s",
                    dev_key[1],
                    exc,
                )

    def _restore_initial_states(self, client: Any) -> None:
        """Tenta restaurar modo/cores originais de cada dispositivo DRAM/GPU com segurança."""
        try:
            devices = list(getattr(client, "devices", ()) or ())
        except Exception as exc:
            logger.debug("Não foi possível ler dispositivos durante restauração: %s", exc)
            return

        by_fallback: dict[tuple[str, str], _SavedDeviceState] = {
            state.fallback_key: state for state in self._initial_states.values()
        }

        for idx, dev in enumerate(devices):
            if not self._is_target_device(dev):
                continue
            dev_key = self._make_device_key(idx, dev)
            saved = self._initial_states.get(dev_key) or by_fallback.get((dev_key[1], dev_key[2]))
            if saved is None:
                continue

            try:
                self._restore_single_device(dev, saved)
            except Exception as exc:
                logger.warning(
                    "Não foi possível restaurar estado original de %r no close(): %s",
                    dev_key[1],
                    exc,
                )

    def _restore_single_device(self, dev: Any, saved: _SavedDeviceState) -> None:
        """Restaura modo e, se aplicável, cores anteriores de um único dispositivo."""
        set_mode_fn = getattr(dev, "set_mode", None)
        if not callable(set_mode_fn):
            return

        raw_modes = list(getattr(dev, "modes", None) or ())
        mode_map = {
            str(getattr(m, "name", m)).lower(): str(getattr(m, "name", m)) for m in raw_modes
        }

        restored_mode = False
        if saved.mode_name is not None:
            target_mode = mode_map.get(saved.mode_name.lower())
            if target_mode is not None:
                set_mode_fn(target_mode)
                restored_mode = True
            elif not raw_modes:
                set_mode_fn(saved.mode_name)
                restored_mode = True

        if (
            not restored_mode
            and saved.mode_index is not None
            and 0 <= saved.mode_index < len(raw_modes)
        ):
            set_mode_fn(saved.mode_index)
            restored_mode = True

        if (
            restored_mode
            and saved.colors
            and isinstance(saved.color_mode, ModeColors)
            and saved.color_mode in (ModeColors.PER_LED, ModeColors.MODE_SPECIFIC)
        ):
            set_colors_fn = getattr(dev, "set_colors", None)
            if callable(set_colors_fn):
                try:
                    set_colors_fn(list(saved.colors))
                except Exception as exc:
                    logger.debug(
                        "Restauração de cores individuais ignorada para %r: %s",
                        saved.device_key[1],
                        exc,
                    )

    def _apply_socket_timeout(self, client: Any) -> None:
        """Configura timeout apenas na instância de socket do cliente, sem efeito global."""
        comms = getattr(client, "comms", None)
        sock = getattr(comms, "sock", None)
        settimeout_fn = getattr(sock, "settimeout", None)
        if callable(settimeout_fn):
            try:
                settimeout_fn(self._socket_timeout)
            except OSError as exc:
                logger.debug("Não foi possível ajustar timeout do socket OpenRGB: %s", exc)

    def _mark_disconnected(self, exc: Exception) -> None:
        """Descarta cliente desconectado e agenda próxima tentativa com backoff."""
        if self._client is not None:
            self._safe_disconnect_client(self._client)
            self._client = None
        self._mode_initialized.clear()
        self._fallback_warned.clear()
        self._schedule_backoff(exc)

    def _schedule_backoff(self, exc: Exception) -> None:
        """Atualiza contador de falhas, janela de backoff e ``BackendHealth``."""
        idx = min(self._failure_count, len(BACKOFF_SCHEDULE_SECONDS) - 1)
        delay = BACKOFF_SCHEDULE_SECONDS[idx]
        self._failure_count += 1
        self._next_retry_at = self._monotonic_fn() + delay

        msg = (
            f"OpenRGB desconectado em {self._host}:{self._port} ({exc}). "
            f"Nova tentativa em {delay:.0f}s."
        )
        logger.warning(msg)
        self._health = BackendHealth(
            status=BackendStatus.DISCONNECTED,
            message=msg,
            last_ok_ts=self._last_ok_ts,
        )

    @staticmethod
    def _safe_disconnect_client(client: Any) -> None:
        """Chama ``client.disconnect()`` engolindo erros de socket já fechado."""
        disconnect_fn = getattr(client, "disconnect", None)
        if callable(disconnect_fn):
            try:
                disconnect_fn()
            except Exception as exc:
                logger.debug("Exceção ignorada ao desconectar OpenRGBClient: %s", exc)

    @classmethod
    def _device_target(cls, dev: Any) -> str | None:
        """Mapeia um dispositivo OpenRGB para ``'gpu'``, ``'ram'`` ou ``None``."""
        type_name = cls._device_type_name(getattr(dev, "type", None)).upper()
        if type_name == "GPU":
            return "gpu"
        if type_name == "DRAM":
            return "ram"
        return None

    @classmethod
    def _is_target_device(cls, dev: Any) -> bool:
        """Retorna ``True`` apenas para dispositivos ``DRAM`` e ``GPU``."""
        return cls._device_target(dev) is not None

    @staticmethod
    def _device_type_name(dev_type: Any) -> str:
        """Normaliza o tipo de dispositivo para string legível (ex.: ``'DRAM'``, ``'GPU'``)."""
        if isinstance(dev_type, Enum):
            return dev_type.name
        if isinstance(dev_type, int) and not isinstance(dev_type, bool):
            try:
                return DeviceType(dev_type).name
            except ValueError:
                return str(dev_type)
        if dev_type is None:
            return "UNKNOWN"
        return str(dev_type)

    @classmethod
    def _make_device_key(cls, index: int, dev: Any) -> tuple[int, str, str]:
        """Gera chave determinística para rastrear um dispositivo na sessão."""
        raw_id = getattr(dev, "id", index)
        dev_id = raw_id if isinstance(raw_id, int) and not isinstance(raw_id, bool) else index
        name = str(getattr(dev, "name", f"device-{index}"))
        type_name = cls._device_type_name(getattr(dev, "type", None))
        return (dev_id, name, type_name)

    @staticmethod
    def _resolve_active_mode_info(dev: Any) -> tuple[str | None, int | None, Any]:
        """Obtém ``(nome_modo, indice_modo, color_mode)`` do modo ativo sem levantar."""
        modes = list(getattr(dev, "modes", None) or ())
        active = getattr(dev, "active_mode", None)

        if isinstance(active, int) and not isinstance(active, bool):
            if 0 <= active < len(modes):
                mode_obj = modes[active]
                return (
                    str(getattr(mode_obj, "name", mode_obj)),
                    active,
                    getattr(mode_obj, "color_mode", None),
                )
            for idx, mode_obj in enumerate(modes):
                if getattr(mode_obj, "id", None) == active:
                    return (
                        str(getattr(mode_obj, "name", mode_obj)),
                        idx,
                        getattr(mode_obj, "color_mode", None),
                    )
            return (None, None, None)

        if isinstance(active, str):
            return (active, None, None)

        if active is not None and hasattr(active, "name"):
            raw_idx = getattr(active, "id", None)
            is_valid_idx = isinstance(raw_idx, int) and not isinstance(raw_idx, bool)
            idx_val = raw_idx if is_valid_idx else None
            return (str(active.name), idx_val, getattr(active, "color_mode", None))

        return (None, None, None)
