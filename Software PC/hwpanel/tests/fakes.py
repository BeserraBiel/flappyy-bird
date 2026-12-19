"""Backends falsos (Fakes) com injeção de falhas para testes de integração."""

from __future__ import annotations

import dataclasses
import threading
import time
from typing import Any

from core.models import BackendHealth, BackendStatus, HardwareNode, Snapshot


def make_default_snapshot(ts: float | None = None) -> Snapshot:
    """Cria um ``Snapshot`` realista padrão para uso nos fakes e testes."""
    return Snapshot(
        ts=ts if ts is not None else time.time(),
        cpu_temp=55.0,
        cpu_load=25.0,
        cpu_power=45.0,
        gpu_temp=62.0,
        gpu_hotspot=74.0,
        gpu_load=80.0,
        gpu_clock=2400.0,
        gpu_power=180.0,
        ram_used_gb=12.4,
    )


def make_empty_snapshot(ts: float | None = None) -> Snapshot:
    """Cria um ``Snapshot`` com todos os sensores ausentes (``None``)."""
    return Snapshot(
        ts=ts if ts is not None else time.time(),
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


class FakeSensors:
    """Implementação fake de ``SensorBackend`` com injeção de falhas."""

    def __init__(
        self,
        *,
        initial_snapshot: Snapshot | None = None,
        fail_open: bool = False,
        fail_operation: bool = False,
        raise_on_read: bool = False,
        shutdown_log: list[str] | None = None,
        shutdown_lock: threading.RLock | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._shutdown_lock = shutdown_lock or threading.RLock()
        self.shutdown_log: list[str] = shutdown_log if shutdown_log is not None else []

        self._snapshot: Snapshot = initial_snapshot or make_default_snapshot()
        self.fail_open: bool = fail_open
        self.fail_operation: bool = fail_operation
        self.raise_on_read: bool = raise_on_read

        self._connected: bool = False
        self._last_ok_ts: float | None = None
        self._health: BackendHealth = BackendHealth(
            status=BackendStatus.STARTING,
            message="Aguardando open()",
            last_ok_ts=None,
        )

        self.open_calls: int = 0
        self.read_calls: int = 0
        self.close_calls: int = 0
        self.thread_ids: set[int] = set()

    def set_snapshot(self, snapshot: Snapshot) -> None:
        """Substitui o snapshot retornado pelas próximas leituras bem-sucedidas."""
        with self._lock:
            self._snapshot = snapshot

    def set_temperatures(
        self,
        *,
        cpu_temp: float | None = ...,  # type: ignore[assignment]
        gpu_temp: float | None = ...,  # type: ignore[assignment]
        gpu_hotspot: float | None = ...,  # type: ignore[assignment]
    ) -> None:
        """Atualiza seletivamente as temperaturas do snapshot atual."""
        with self._lock:
            updates: dict[str, Any] = {}
            if cpu_temp is not ...:
                updates["cpu_temp"] = cpu_temp
            if gpu_temp is not ...:
                updates["gpu_temp"] = gpu_temp
            if gpu_hotspot is not ...:
                updates["gpu_hotspot"] = gpu_hotspot
            self._snapshot = dataclasses.replace(self._snapshot, **updates)

    def disconnect(self, message: str = "FakeSensors desconectado") -> None:
        """Derruba o backend e passa a recusar conexões/leituras até ``recover()``."""
        with self._lock:
            self._connected = False
            self.fail_open = True
            self.fail_operation = True
            self._health = BackendHealth(
                status=BackendStatus.DISCONNECTED,
                message=message,
                last_ok_ts=self._last_ok_ts,
            )

    def recover(self) -> None:
        """Volta a aceitar ``open()`` e ``read()`` na próxima tentativa do worker."""
        with self._lock:
            self.fail_open = False
            self.fail_operation = False
            self.raise_on_read = False

    def open(self) -> None:
        """Inicializa o backend fake de sensores."""
        with self._lock:
            self.thread_ids.add(threading.get_ident())
            self.open_calls += 1
            if self.fail_open:
                self._connected = False
                self._health = BackendHealth(
                    status=BackendStatus.ERROR,
                    message="Falha simulada em FakeSensors.open()",
                    last_ok_ts=self._last_ok_ts,
                )
                raise RuntimeError("FakeSensors: falha simulada em open()")

            self._connected = True
            now = time.time()
            self._last_ok_ts = now
            self._health = BackendHealth(
                status=BackendStatus.OK,
                message="Sensores operacionais",
                last_ok_ts=now,
            )

    def read(self) -> Snapshot:
        """Lê telemetria atual; por contrato nunca levanta exceção em modo normal."""
        with self._lock:
            self.thread_ids.add(threading.get_ident())
            self.read_calls += 1
            now = time.time()

            if self.raise_on_read:
                self._health = BackendHealth(
                    status=BackendStatus.ERROR,
                    message="Exceção forçada em FakeSensors.read()",
                    last_ok_ts=self._last_ok_ts,
                )
                raise RuntimeError("FakeSensors: exceção forçada em read()")

            if not self._connected or self.fail_operation:
                status = BackendStatus.DISCONNECTED if not self._connected else BackendStatus.ERROR
                self._health = BackendHealth(
                    status=status,
                    message="Falha simulada na leitura de sensores",
                    last_ok_ts=self._last_ok_ts,
                )
                return make_empty_snapshot(ts=now)

            self._last_ok_ts = now
            self._health = BackendHealth(
                status=BackendStatus.OK,
                message="OK",
                last_ok_ts=now,
            )
            return dataclasses.replace(self._snapshot, ts=now)

    def read_all(self) -> list[HardwareNode]:
        """Retorna árvore completa fake (vazia por padrão)."""
        with self._lock:
            self.thread_ids.add(threading.get_ident())
            return []

    def close(self) -> None:
        """Fecha o backend e registra ``'sensors'`` no ``shutdown_log``."""
        with self._lock:
            self.thread_ids.add(threading.get_ident())
            self.close_calls += 1
            self._connected = False
            self._health = BackendHealth(
                status=BackendStatus.DISCONNECTED,
                message="Sensores encerrados",
                last_ok_ts=self._last_ok_ts,
            )
        with self._shutdown_lock:
            self.shutdown_log.append("sensors")

    def health(self) -> BackendHealth:
        """Retorna o estado atual de saúde do backend fake."""
        with self._lock:
            self.thread_ids.add(threading.get_ident())
            return self._health


class FakeRgb:
    """Implementação fake de ``RgbBackend`` com injeção de falhas."""

    def __init__(
        self,
        *,
        devices: list[dict[str, Any]] | None = None,
        fail_open: bool = False,
        fail_operation: bool = False,
        fail_set_off: bool = False,
        shutdown_log: list[str] | None = None,
        shutdown_lock: threading.RLock | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._shutdown_lock = shutdown_lock or threading.RLock()
        self.shutdown_log: list[str] = shutdown_log if shutdown_log is not None else []

        self._devices: list[dict[str, Any]] = (
            list(devices)
            if devices is not None
            else [
                {
                    "name": "Fake Motherboard RGB",
                    "type": "motherboard",
                    "modes": ["Direct", "Static", "Off"],
                }
            ]
        )
        self.fail_open: bool = fail_open
        self.fail_operation: bool = fail_operation
        self.fail_set_off: bool = fail_set_off

        self._connected: bool = False
        self._last_ok_ts: float | None = None
        self._health: BackendHealth = BackendHealth(
            status=BackendStatus.STARTING,
            message="Aguardando connect()",
            last_ok_ts=None,
        )

        self.connect_calls: int = 0
        self.list_devices_calls: int = 0
        self.set_color_calls: int = 0
        self.set_off_calls: int = 0
        self.close_calls: int = 0
        self.color_history: list[tuple[int, int, int]] = []
        self.last_color: tuple[int, int, int] | None = None

    def disconnect(self, message: str = "FakeRgb desconectado") -> None:
        """Simula queda do servidor OpenRGB até ``recover()``."""
        with self._lock:
            self._connected = False
            self.fail_open = True
            self.fail_operation = True
            self._health = BackendHealth(
                status=BackendStatus.DISCONNECTED,
                message=message,
                last_ok_ts=self._last_ok_ts,
            )

    def recover(self) -> None:
        """Volta a aceitar conexões TCP simuladas em ``connect()``."""
        with self._lock:
            self.fail_open = False
            self.fail_operation = False

    def connect(self) -> None:
        """Conecta ao servidor RGB fake."""
        with self._lock:
            self.connect_calls += 1
            if self.fail_open:
                self._connected = False
                self._health = BackendHealth(
                    status=BackendStatus.DISCONNECTED,
                    message="Falha simulada em FakeRgb.connect()",
                    last_ok_ts=self._last_ok_ts,
                )
                raise ConnectionError("FakeRgb: servidor OpenRGB indisponível")

            self._connected = True
            now = time.time()
            self._last_ok_ts = now
            self._health = BackendHealth(
                status=BackendStatus.OK,
                message="OpenRGB conectado",
                last_ok_ts=now,
            )

    def list_devices(self) -> list[dict[str, Any]]:
        """Lista controladores RGB simulados."""
        with self._lock:
            self.list_devices_calls += 1
            if not self._connected or self.fail_operation:
                status = BackendStatus.DISCONNECTED if not self._connected else BackendStatus.ERROR
                self._health = BackendHealth(
                    status=status,
                    message="Falha simulada em FakeRgb.list_devices()",
                    last_ok_ts=self._last_ok_ts,
                )
                raise RuntimeError("FakeRgb: falha ao listar dispositivos")
            return [dict(dev) for dev in self._devices]

    def set_color(self, r: int, g: int, b: int) -> None:
        """Aplica cor ``(r, g, b)`` e registra histórico para teste de deduplicação."""
        with self._lock:
            self.set_color_calls += 1
            if not self._connected or self.fail_operation:
                status = BackendStatus.DISCONNECTED if not self._connected else BackendStatus.ERROR
                self._health = BackendHealth(
                    status=status,
                    message="Falha simulada em FakeRgb.set_color()",
                    last_ok_ts=self._last_ok_ts,
                )
                raise RuntimeError("FakeRgb: falha ao enviar cor")

            color = (int(r), int(g), int(b))
            self.color_history.append(color)
            self.last_color = color
            now = time.time()
            self._last_ok_ts = now
            self._health = BackendHealth(
                status=BackendStatus.OK,
                message="OK",
                last_ok_ts=now,
            )

    def set_off(self) -> None:
        """Apaga LEDs simulados."""
        with self._lock:
            self.set_off_calls += 1
            if self.fail_set_off or not self._connected or self.fail_operation:
                raise RuntimeError("FakeRgb: falha ao desligar LEDs")
            self.last_color = (0, 0, 0)

    def close(self) -> None:
        """Fecha conexão RGB e registra ``'rgb'`` no ``shutdown_log``."""
        with self._lock:
            self.close_calls += 1
            self._connected = False
            self._health = BackendHealth(
                status=BackendStatus.DISCONNECTED,
                message="RGB encerrado",
                last_ok_ts=self._last_ok_ts,
            )
        with self._shutdown_lock:
            self.shutdown_log.append("rgb")

    def health(self) -> BackendHealth:
        """Retorna o estado atual de saúde do RGB fake."""
        with self._lock:
            return self._health


class FakeOsd:
    """Implementação fake de ``OsdBackend`` com injeção de falhas."""

    def __init__(
        self,
        *,
        fail_open: bool = False,
        fail_operation: bool = False,
        shutdown_log: list[str] | None = None,
        shutdown_lock: threading.RLock | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._shutdown_lock = shutdown_lock or threading.RLock()
        self.shutdown_log: list[str] = shutdown_log if shutdown_log is not None else []

        self.fail_open: bool = fail_open
        self.fail_operation: bool = fail_operation

        self._connected: bool = False
        self._last_ok_ts: float | None = None
        self._health: BackendHealth = BackendHealth(
            status=BackendStatus.STARTING,
            message="Aguardando open()",
            last_ok_ts=None,
        )

        self.open_calls: int = 0
        self.update_calls: int = 0
        self.release_calls: int = 0
        self.text_history: list[str] = []
        self.last_text: str | None = None

    def disconnect(self, message: str = "FakeOsd desconectado") -> None:
        """Simula fechamento do RTSS até ``recover()``."""
        with self._lock:
            self._connected = False
            self.fail_open = True
            self.fail_operation = True
            self._health = BackendHealth(
                status=BackendStatus.DISCONNECTED,
                message=message,
                last_ok_ts=self._last_ok_ts,
            )

    def recover(self) -> None:
        """Volta a aceitar ``open()`` da memória compartilhada simulada."""
        with self._lock:
            self.fail_open = False
            self.fail_operation = False

    def open(self) -> None:
        """Abre memória compartilhada fake do RTSS."""
        with self._lock:
            self.open_calls += 1
            if self.fail_open:
                self._connected = False
                self._health = BackendHealth(
                    status=BackendStatus.DISCONNECTED,
                    message="Falha simulada em FakeOsd.open()",
                    last_ok_ts=self._last_ok_ts,
                )
                raise OSError("FakeOsd: RTSSSharedMemoryV2 não encontrada")

            self._connected = True
            now = time.time()
            self._last_ok_ts = now
            self._health = BackendHealth(
                status=BackendStatus.OK,
                message="RTSS conectado",
                last_ok_ts=now,
            )

    def update(self, text: str) -> None:
        """Escreve texto no slot OSD simulado."""
        with self._lock:
            self.update_calls += 1
            if not self._connected or self.fail_operation:
                status = BackendStatus.DISCONNECTED if not self._connected else BackendStatus.ERROR
                self._health = BackendHealth(
                    status=status,
                    message="Falha simulada em FakeOsd.update()",
                    last_ok_ts=self._last_ok_ts,
                )
                raise OSError("FakeOsd: falha ao atualizar memória compartilhada")

            self.text_history.append(text)
            self.last_text = text
            now = time.time()
            self._last_ok_ts = now
            self._health = BackendHealth(
                status=BackendStatus.OK,
                message="OK",
                last_ok_ts=now,
            )

    def release(self) -> None:
        """Limpa o slot OSD e registra ``'osd'`` no ``shutdown_log``."""
        with self._lock:
            self.release_calls += 1
            self.last_text = ""
            self._connected = False
            self._health = BackendHealth(
                status=BackendStatus.DISCONNECTED,
                message="Slot OSD liberado",
                last_ok_ts=self._last_ok_ts,
            )
        with self._shutdown_lock:
            self.shutdown_log.append("osd")

    def health(self) -> BackendHealth:
        """Retorna o estado atual de saúde do OSD fake."""
        with self._lock:
            return self._health


def build_fake_suite(
    shutdown_log: list[str] | None = None,
) -> tuple[FakeSensors, FakeRgb, FakeOsd, list[str]]:
    """Cria os três fakes compartilhando o mesmo ``shutdown_log`` thread-safe."""
    shared_log = shutdown_log if shutdown_log is not None else []
    shared_lock = threading.RLock()
    sensors = FakeSensors(shutdown_log=shared_log, shutdown_lock=shared_lock)
    rgb = FakeRgb(shutdown_log=shared_log, shutdown_lock=shared_lock)
    osd = FakeOsd(shutdown_log=shared_log, shutdown_lock=shared_lock)
    return sensors, rgb, osd, shared_log
