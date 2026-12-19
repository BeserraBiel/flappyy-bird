"""Testes unitários completos do backend LibreHardwareMonitor e CLI dump_sensors."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backends.sensors_lhm import (
    HardwareNodeDump,
    LhmSensorBackend,
    SensorRecord,
    SensorWorker,
    map_sensor_records_to_snapshot,
)
from core.interfaces import SensorBackend
from core.models import BackendHealth, BackendStatus, Snapshot
from core.state import StateStore
from tools import dump_sensors


class FakeDotNetEnum:
    """Simula enum .NET exposto pelo pythonnet com método ToString()."""

    def __init__(self, name: str) -> None:
        self._name = name

    def ToString(self) -> str:  # noqa: N802
        return self._name


class FakeNullableSingle:
    """Simula System.Nullable<Single> não desembrulhado."""

    def __init__(self, value: float | None) -> None:
        self.HasValue = value is not None
        self.Value = value


class FakeSensor:
    """Simula ISensor do LibreHardwareMonitor."""

    def __init__(
        self,
        sensor_type: str | FakeDotNetEnum,
        name: str,
        value: Any,
        min_val: float | None = None,
        max_val: float | None = None,
    ) -> None:
        self.SensorType = sensor_type
        self.Name = name
        self.Value = value
        self.Min = min_val
        self.Max = max_val


class FakeHardware:
    """Simula IHardware do LibreHardwareMonitor com suporte recursivo a SubHardware."""

    def __init__(
        self,
        hw_type: str | FakeDotNetEnum,
        name: str,
        sensors: list[FakeSensor] | None = None,
        sub_hardware: list[FakeHardware] | None = None,
        fail_on_update: bool = False,
    ) -> None:
        self.HardwareType = hw_type
        self.Name = name
        self.Sensors = sensors or []
        self.SubHardware = sub_hardware or []
        self.fail_on_update = fail_on_update
        self.update_calls = 0

    def Update(self) -> None:  # noqa: N802
        self.update_calls += 1
        if self.fail_on_update:
            raise RuntimeError(f"Falha simulada em Update() de {self.Name}")


class FakeComputer:
    """Simula LibreHardwareMonitor.Hardware.Computer."""

    def __init__(
        self,
        hardware: list[FakeHardware] | None = None,
        fail_on_open: bool = False,
        fail_on_close: bool = False,
    ) -> None:
        self.IsCpuEnabled = False
        self.IsGpuEnabled = False
        self.IsMemoryEnabled = False
        self.IsMotherboardEnabled = False
        self.Hardware = hardware or []
        self.fail_on_open = fail_on_open
        self.fail_on_close = fail_on_close
        self.open_calls = 0
        self.close_calls = 0

    def Open(self) -> None:  # noqa: N802
        self.open_calls += 1
        if self.fail_on_open:
            raise OSError("Driver de kernel indisponível")

    def Close(self) -> None:  # noqa: N802
        self.close_calls += 1
        if self.fail_on_close:
            raise RuntimeError("Erro ao liberar handle do Computer")


def test_backend_satisfies_sensor_backend_protocol() -> None:
    """Garante conformidade estrita com o protocolo congelado SensorBackend."""
    backend = LhmSensorBackend()
    assert isinstance(backend, SensorBackend)
    assert backend.health().status == BackendStatus.STARTING


def test_mapping_ryzen_5700g_vega_and_rx_7600_ignores_igpu() -> None:
    """Prova que a iGPU Radeon Vega do 5700G é ignorada e a RX 7600 dedicada é selecionada."""
    records = [
        # CPU Ryzen 7 5700G
        SensorRecord("Cpu", "AMD Ryzen 7 5700G", "Temperature", "Core (Tctl/Tdie)", 58.5),
        SensorRecord("Cpu", "AMD Ryzen 7 5700G", "Load", "CPU Core #1", 80.0),
        SensorRecord("Cpu", "AMD Ryzen 7 5700G", "Load", "CPU Total", 37.2),
        SensorRecord("Cpu", "AMD Ryzen 7 5700G", "Power", "Package", 44.8),
        # iGPU integrada Radeon Vega (listada ANTES da RX 7600 para testar filtragem!)
        SensorRecord("GpuAmd", "AMD Radeon(TM) Graphics", "Temperature", "GPU Core", 41.0),
        SensorRecord("GpuAmd", "AMD Radeon(TM) Graphics", "Temperature", "GPU Hot Spot", 45.0),
        SensorRecord("GpuAmd", "AMD Radeon(TM) Graphics", "Load", "GPU Core", 4.0),
        SensorRecord("GpuAmd", "AMD Radeon(TM) Graphics", "Clock", "GPU Core", 400.0),
        SensorRecord("GpuAmd", "AMD Radeon(TM) Graphics", "Power", "GPU Package", 7.5),
        # GPU dedicada Gigabyte Radeon RX 7600
        SensorRecord("GpuAmd", "Gigabyte Radeon RX 7600", "Temperature", "GPU Core", 66.0),
        SensorRecord("GpuAmd", "Gigabyte Radeon RX 7600", "Temperature", "GPU Hot Spot", 82.5),
        SensorRecord("GpuAmd", "Gigabyte Radeon RX 7600", "Load", "GPU Core", 95.0),
        SensorRecord("GpuAmd", "Gigabyte Radeon RX 7600", "Clock", "GPU Core", 2645.0),
        SensorRecord("GpuAmd", "Gigabyte Radeon RX 7600", "Power", "GPU Package", 163.0),
        # Memória Virtual (deve ser ignorada!) vs Memória Física XPG D35
        SensorRecord("Memory", "Virtual Memory", "Data", "Memory Used", 21.3),
        SensorRecord("Memory", "Total Memory", "Data", "Memory Used", 12.4),
    ]

    snap = map_sensor_records_to_snapshot(records, ts=1700000000.0, gpu_name_filter="rx 7600")

    assert snap == Snapshot(
        ts=1700000000.0,
        cpu_temp=58.5,
        cpu_load=37.2,
        cpu_power=44.8,
        gpu_temp=66.0,
        gpu_hotspot=82.5,
        gpu_load=95.0,
        gpu_clock=2645.0,
        gpu_power=163.0,
        ram_used_gb=12.4,
    )


def test_mapping_priority_fallbacks_and_duck_typed_inputs() -> None:
    """Verifica prioridade de candidatos e aceitação de tuplas e objetos duck-typed."""
    records: list[Any] = [
        # CPU Package aparece antes, mas Core (Tctl/Tdie) tem prioridade maior
        ("Cpu", "AMD Ryzen 7 5700G", "Temperature", "CPU Package", 61.0),
        ("Cpu", "AMD Ryzen 7 5700G", "Temperature", "Core (Tctl/Tdie)", 57.0),
        # Aliases alternativos da GPU RX 7600 via SimpleNamespace duck-typed
        SimpleNamespace(
            hardware_type="GpuAmd",
            hardware_name="AMD Radeon RX 7600",
            sensor_type="Temperature",
            sensor_name="Core",
            value=64,
        ),
        SimpleNamespace(
            hardware_type="GpuAmd",
            hardware_name="AMD Radeon RX 7600",
            sensor_type="Temperature",
            sensor_name="Hot Spot",
            value=79.25,
        ),
        SimpleNamespace(
            hardware_type="GpuAmd",
            hardware_name="AMD Radeon RX 7600",
            sensor_type="Power",
            sensor_name="GPU Total",
            value=155.0,
        ),
    ]

    snap = map_sensor_records_to_snapshot(records, ts=100.0)
    assert snap.cpu_temp == 57.0
    assert snap.gpu_temp == 64.0
    assert snap.gpu_hotspot == 79.25
    assert snap.gpu_power == 155.0
    assert snap.gpu_load is None
    assert snap.gpu_clock is None


def test_mapping_handles_none_nan_and_missing_rx_7600() -> None:
    """Trata sensor.Value None/NaN e mantém GPU None quando a RX 7600 está ausente."""
    records = [
        # Tctl/Tdie está None na primeira leitura -> faz fallback para CPU Package válido
        SensorRecord("Cpu", "AMD Ryzen 7 5700G", "Temperature", "Core (Tctl/Tdie)", None),
        SensorRecord("Cpu", "AMD Ryzen 7 5700G", "Temperature", "CPU Package", 52.0),
        SensorRecord("Cpu", "AMD Ryzen 7 5700G", "Load", "CPU Total", None),
        SensorRecord("Cpu", "AMD Ryzen 7 5700G", "Power", "Package", float("nan")),
        # Apenas a iGPU Vega presente -> nenhum campo gpu_* pode ser preenchido!
        SensorRecord("GpuAmd", "AMD Radeon(TM) Graphics", "Temperature", "GPU Core", 39.0),
        SensorRecord("GpuAmd", "AMD Radeon(TM) Graphics", "Load", "GPU Core", 12.0),
        SensorRecord("Memory", "Generic Memory", "Data", "Memory Used", 8.5),
    ]

    snap = map_sensor_records_to_snapshot(records, ts=200.0)
    assert snap.cpu_temp == 52.0
    assert snap.cpu_load is None
    assert snap.cpu_power is None
    assert snap.gpu_temp is None
    assert snap.gpu_hotspot is None
    assert snap.gpu_load is None
    assert snap.gpu_clock is None
    assert snap.gpu_power is None
    assert snap.ram_used_gb == 8.5


def test_missing_dll_sets_error_health_and_read_never_raises(tmp_path: Path) -> None:
    """Sem DLLs em libs/, open() registra ERROR e read() retorna Nones sem levantar."""
    empty_libs = tmp_path / "libs_vazia"
    empty_libs.mkdir()

    backend = LhmSensorBackend(libs_dir=empty_libs)
    backend.open()

    health = backend.health()
    assert health.status == BackendStatus.ERROR
    assert "LibreHardwareMonitorLib.dll" in health.message
    assert health.last_ok_ts is None

    snap = backend.read()
    assert isinstance(snap.ts, float)
    assert snap.cpu_temp is None
    assert snap.cpu_load is None
    assert snap.cpu_power is None
    assert snap.gpu_temp is None
    assert snap.gpu_hotspot is None
    assert snap.gpu_load is None
    assert snap.gpu_clock is None
    assert snap.gpu_power is None
    assert snap.ram_used_gb is None
    assert backend.health().status == BackendStatus.ERROR

    # close() idempotente mesmo após falha de abertura
    backend.close()
    backend.close()


def test_lhm_backend_recursive_subhardware_update_error_isolation_and_idempotent_close() -> None:
    """Verifica Update() recursivo em SubHardware, isolamento de falhas e close() idempotente."""
    super_io = FakeHardware(
        FakeDotNetEnum("SuperIO"),
        "Nuvoton NCT6797D",
        sensors=[FakeSensor(FakeDotNetEnum("Temperature"), "System", 38.0)],
    )
    motherboard = FakeHardware(
        FakeDotNetEnum("Motherboard"),
        "MSI B450M PRO-VDH MAX",
        sub_hardware=[super_io],
    )
    cpu = FakeHardware(
        FakeDotNetEnum("Cpu"),
        "AMD Ryzen 7 5700G",
        sensors=[
            FakeSensor(FakeDotNetEnum("Temperature"), "Core (Tctl/Tdie)", FakeNullableSingle(60.5)),
            FakeSensor(FakeDotNetEnum("Load"), "CPU Total", FakeNullableSingle(None)),
            FakeSensor(FakeDotNetEnum("Power"), "Package", 48.0),
        ],
    )
    rx7600 = FakeHardware(
        FakeDotNetEnum("GpuAmd"),
        "AMD Radeon RX 7600",
        sensors=[
            FakeSensor(FakeDotNetEnum("Temperature"), "GPU Core", 65.0),
            FakeSensor(FakeDotNetEnum("Temperature"), "GPU Hot Spot", 80.0),
            FakeSensor(FakeDotNetEnum("Load"), "GPU Core", 99.0),
            FakeSensor(FakeDotNetEnum("Clock"), "GPU Core", 2700.0),
            FakeSensor(FakeDotNetEnum("Power"), "GPU Package", 165.0),
        ],
    )
    ram = FakeHardware(
        FakeDotNetEnum("Memory"),
        "Total Memory",
        sensors=[FakeSensor(FakeDotNetEnum("Data"), "Memory Used", 14.2)],
    )

    fake_comp = FakeComputer(hardware=[motherboard, cpu, rx7600, ram])
    backend = LhmSensorBackend(computer_factory=lambda: fake_comp)

    backend.open()
    assert fake_comp.IsCpuEnabled is True
    assert fake_comp.IsGpuEnabled is True
    assert fake_comp.IsMemoryEnabled is True
    assert fake_comp.open_calls == 1
    assert backend.health().status == BackendStatus.OK

    snap = backend.read()
    assert motherboard.update_calls == 1
    assert super_io.update_calls == 1
    assert cpu.update_calls == 1
    assert rx7600.update_calls == 1
    assert ram.update_calls == 1

    assert snap.cpu_temp == 60.5
    assert snap.cpu_load is None
    assert snap.cpu_power == 48.0
    assert snap.gpu_temp == 65.0
    assert snap.gpu_hotspot == 80.0
    assert snap.gpu_load == 99.0
    assert snap.gpu_clock == 2700.0
    assert snap.gpu_power == 165.0
    assert snap.ram_used_gb == 14.2
    last_ok = backend.health().last_ok_ts
    assert last_ok is not None

    # Simula falha em tempo de execução no Update() do sub-hardware
    super_io.fail_on_update = True
    failed_snap = backend.read()
    assert failed_snap.cpu_temp is None
    assert failed_snap.gpu_temp is None
    assert backend.health().status == BackendStatus.ERROR
    assert backend.health().last_ok_ts == last_ok

    # Simula erro no Close() para provar proteção try/finally e idempotência
    super_io.fail_on_update = False
    _ = backend.read()
    assert backend.health().status == BackendStatus.OK

    fake_comp.fail_on_close = True
    backend.close()
    backend.close()
    assert fake_comp.close_calls == 1
    assert backend.health().status == BackendStatus.DISCONNECTED


def test_sensor_worker_single_thread_affinity_and_state_store() -> None:
    """Garante que open, read e close rodam em UMA única thread dedicada e atualizam StateStore."""
    main_tid = threading.get_ident()
    seen_tids: set[int] = set()
    second_read_done = threading.Event()
    closed_event = threading.Event()

    class ThreadTrackingBackend:
        def __init__(self) -> None:
            self._reads = 0
            self._health = BackendHealth(BackendStatus.STARTING)

        def open(self) -> None:
            seen_tids.add(threading.get_ident())
            self._health = BackendHealth(BackendStatus.OK, "aberto", last_ok_ts=1.0)

        def read(self) -> Snapshot:
            seen_tids.add(threading.get_ident())
            self._reads += 1
            if self._reads >= 2:
                second_read_done.set()
            return Snapshot(
                ts=float(self._reads),
                cpu_temp=55.0,
                cpu_load=25.0,
                cpu_power=35.0,
                gpu_temp=62.0,
                gpu_hotspot=75.0,
                gpu_load=90.0,
                gpu_clock=2600.0,
                gpu_power=150.0,
                ram_used_gb=10.5,
            )

        def close(self) -> None:
            seen_tids.add(threading.get_ident())
            self._health = BackendHealth(BackendStatus.DISCONNECTED, "fechado", last_ok_ts=1.0)
            closed_event.set()

        def health(self) -> BackendHealth:
            return self._health

    store = StateStore()
    backend = ThreadTrackingBackend()
    worker = SensorWorker(store, backend=backend, interval_s=0.01)

    worker.start()
    assert second_read_done.wait(timeout=2.0), "Worker não completou duas leituras a tempo"
    worker.stop(timeout=2.0)

    assert not worker.is_running
    assert closed_event.is_set()
    assert len(seen_tids) == 1
    assert main_tid not in seen_tids

    snap = store.get_snapshot()
    assert snap is not None
    assert snap.cpu_temp == 55.0
    assert snap.gpu_temp == 62.0
    health = store.get_health("sensors")
    assert health is not None
    assert health.status == BackendStatus.OK


def test_sensor_worker_reconnect_backoff_schedule_1_2_5_10_and_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifica backoff escalonado (1s, 2s, 5s, máx. 10s), reconexão e reset após sucesso."""
    # Sequência de 7 tentativas:
    # 1..3: falha no open() -> waits: 1.0, 2.0, 5.0
    # 4..5: open() OK, falha no read() -> fecha e waits: 10.0, 10.0 (teto de 10s!)
    # 6: open() OK + read() OK -> reseta backoff e aguarda interval_s (0.25)
    # 7: falha no read() -> backoff voltou para 1.0!
    script = [
        ("open_fail",),
        ("open_fail",),
        ("open_fail",),
        ("read_fail",),
        ("read_fail",),
        ("ok",),
        ("read_fail",),
    ]

    class ScriptedBackend:
        def __init__(self) -> None:
            self.step = 0
            self.open_count = 0
            self.close_count = 0
            self._current_mode = "ok"
            self._health = BackendHealth(BackendStatus.STARTING)

        def open(self) -> None:
            self.open_count += 1
            mode = script[min(self.step, len(script) - 1)][0]
            self._current_mode = mode
            if mode == "open_fail":
                self.step += 1
                self._health = BackendHealth(BackendStatus.ERROR, "falha ao abrir")
            else:
                self._health = BackendHealth(BackendStatus.OK, "aberto", last_ok_ts=10.0)

        def read(self) -> Snapshot:
            mode = self._current_mode
            self.step += 1
            if mode == "read_fail":
                self._health = BackendHealth(BackendStatus.ERROR, "falha na leitura")
                return Snapshot(10.0, None, None, None, None, None, None, None, None, None)
            self._current_mode = "read_fail"
            self._health = BackendHealth(BackendStatus.OK, "leitura ok", last_ok_ts=20.0)
            return Snapshot(20.0, 50.0, 20.0, 30.0, 60.0, 70.0, 80.0, 2500.0, 140.0, 9.0)

        def close(self) -> None:
            self.close_count += 1

        def health(self) -> BackendHealth:
            return self._health

    store = StateStore()
    backend = ScriptedBackend()
    worker = SensorWorker(store, backend=backend, interval_s=0.25)

    recorded_waits: list[float] = []
    observed_statuses: list[BackendStatus] = []
    done_event = threading.Event()

    def fake_wait(timeout: float | None = None) -> bool:
        recorded_waits.append(float(timeout or 0.0))
        current_health = store.get_health("sensors")
        if current_health is not None:
            observed_statuses.append(current_health.status)
        if len(recorded_waits) >= 7:
            done_event.set()
            worker.stop_event.set()
            return True
        return False

    monkeypatch.setattr(worker.stop_event, "wait", fake_wait)

    worker.start()
    assert done_event.wait(timeout=2.0)
    worker.stop(timeout=2.0)

    assert recorded_waits == [1.0, 2.0, 5.0, 10.0, 10.0, 0.25, 1.0]
    assert observed_statuses == [
        BackendStatus.ERROR,
        BackendStatus.ERROR,
        BackendStatus.ERROR,
        BackendStatus.ERROR,
        BackendStatus.ERROR,
        BackendStatus.OK,
        BackendStatus.ERROR,
    ]
    # 6 falhas + 1 encerramento final no finally = 7 chamadas a close()
    assert backend.close_count == 7


def test_dump_sensors_cli_missing_dll_exits_cleanly(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verifica que dump_sensors.py sai com código != 0 e mensagem clara sem DLLs."""
    exit_code = dump_sensors.main(["--libs-dir", str(tmp_path)])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert "LibreHardwareMonitorLib.dll" in captured.out
    assert "Traceback" not in captured.out
    assert "Traceback" not in captured.err


def test_format_hardware_tree_dump_renders_hierarchy_and_snapshot_preview() -> None:
    """Verifica formatação legível de hardwares, sub-hardwares, min/max e prévia do Snapshot."""
    nodes = [
        HardwareNodeDump(
            hardware_type="Motherboard",
            hardware_name="MSI B450M PRO-VDH MAX",
            parent_hardware_name=None,
            depth=0,
            sensors=(),
        ),
        HardwareNodeDump(
            hardware_type="SuperIO",
            hardware_name="Nuvoton NCT6797D",
            parent_hardware_name="MSI B450M PRO-VDH MAX",
            depth=1,
            sensors=(
                SensorRecord(
                    hardware_type="SuperIO",
                    hardware_name="Nuvoton NCT6797D",
                    sensor_type="Temperature",
                    sensor_name="System",
                    value=36.5,
                    min_value=34.0,
                    max_value=41.0,
                    parent_hardware_name="MSI B450M PRO-VDH MAX",
                ),
            ),
        ),
        HardwareNodeDump(
            hardware_type="GpuAmd",
            hardware_name="Gigabyte Radeon RX 7600",
            parent_hardware_name=None,
            depth=0,
            sensors=(
                SensorRecord(
                    hardware_type="GpuAmd",
                    hardware_name="Gigabyte Radeon RX 7600",
                    sensor_type="Temperature",
                    sensor_name="GPU Core",
                    value=63.0,
                    min_value=42.0,
                    max_value=68.0,
                ),
            ),
        ),
    ]

    output = dump_sensors.format_hardware_tree_dump(nodes, gpu_filter="RX 7600")
    assert "[Hardware] type=Motherboard | name='MSI B450M PRO-VDH MAX'" in output
    expected_sub = (
        "[SubHardware] type=SuperIO | name='Nuvoton NCT6797D' [pai: MSI B450M PRO-VDH MAX]"
    )
    assert expected_sub in output
    assert "63.000" in output
    assert "gpu_temp    (°C) : 63.000" in output
