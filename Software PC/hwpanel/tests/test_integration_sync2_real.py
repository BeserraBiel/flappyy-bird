"""Testes de integração do Sync 2: substituição sequencial Sensores -> RGB -> OSD."""

from __future__ import annotations

import ctypes
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openrgb.utils import DeviceType, RGBColor

from app import HwPanelOrchestrator, build_real_backends, main
from backends.osd_rtss import (
    HEADER_SIZE,
    OSD_EX_MIN_ENTRY_SIZE,
    OSD_FRAME_OFFSET,
    OSD_OWNER_OFFSET,
    OSD_OWNER_SIZE,
    OSD_TEXT_OFFSET,
    OSD_TEXT_SIZE,
    RTSS_EXTENDED_OSD_MIN_VERSION,
    RTSS_SIGNATURE_V2,
    RtssOsdBackend,
    RtssSharedMemoryHeader,
    encode_c_string_field,
    parse_header,
    read_slot_owner,
    read_slot_text,
)
from backends.rgb_openrgb import OpenRgbBackend, temp_to_color
from backends.sensors_lhm import LhmSensorBackend
from core.config import HwPanelConfig
from core.models import BackendStatus
from core.state import StateStore
from tests.fakes import FakeOsd, FakeRgb


def _wait_until(predicate: Any, timeout_s: float = 3.0, step_s: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step_s)
    return bool(predicate())


@dataclass
class _StubSensor:
    SensorType: str
    Name: str
    Value: float | None
    Min: float | None = None
    Max: float | None = None


@dataclass
class _StubHardware:
    HardwareType: str
    Name: str
    Sensors: list[_StubSensor] = field(default_factory=list)
    SubHardware: list[_StubHardware] = field(default_factory=list)
    update_calls: int = 0

    def Update(self) -> None:
        self.update_calls += 1


class _StubLhmComputer:
    """Simula Computer do LibreHardwareMonitor com Ryzen 7 5700G + iGPU Vega + RX 7600."""

    def __init__(self, shutdown_log: list[str] | None = None) -> None:
        self.IsCpuEnabled = False
        self.IsGpuEnabled = False
        self.IsMemoryEnabled = False
        self.opened = False
        self.closed = False
        self._shutdown_log = shutdown_log
        self.Hardware: list[_StubHardware] = [
            _StubHardware(
                HardwareType="Cpu",
                Name="AMD Ryzen 7 5700G",
                Sensors=[
                    _StubSensor("Temperature", "Core (Tctl/Tdie)", 58.0),
                    _StubSensor("Load", "CPU Total", 34.0),
                    _StubSensor("Power", "Package", 45.0),
                ],
            ),
            _StubHardware(
                HardwareType="GpuAmd",
                Name="AMD Radeon(TM) Graphics (Vega)",
                Sensors=[
                    _StubSensor("Temperature", "GPU Core", 99.0),
                    _StubSensor("Temperature", "GPU Hot Spot", 105.0),
                    _StubSensor("Load", "GPU Core", 1.0),
                ],
            ),
            _StubHardware(
                HardwareType="GpuAmd",
                Name="Gigabyte AMD Radeon RX 7600",
                Sensors=[
                    _StubSensor("Temperature", "GPU Core", 67.0),
                    _StubSensor("Temperature", "GPU Hot Spot", 79.0),
                    _StubSensor("Load", "GPU Core", 88.0),
                    _StubSensor("Clock", "GPU Core", 2520.0),
                    _StubSensor("Power", "GPU Package", 155.0),
                ],
            ),
            _StubHardware(
                HardwareType="Memory",
                Name="Generic Memory",
                Sensors=[_StubSensor("Data", "Memory Used", 13.6)],
            ),
            _StubHardware(
                HardwareType="Memory",
                Name="Virtual Memory",
                Sensors=[_StubSensor("Data", "Memory Used", 24.0)],
            ),
        ]

    def Open(self) -> None:
        self.opened = True

    def Close(self) -> None:
        if not self.closed:
            self.closed = True
            if self._shutdown_log is not None:
                self._shutdown_log.append("sensors")


@dataclass
class _StubMode:
    name: str
    id: int = 0


class _StubRgbDevice:
    def __init__(self, dev_id: int, name: str, dev_type: DeviceType) -> None:
        self.id = dev_id
        self.name = name
        self.type = dev_type
        self.modes = [_StubMode("Direct", 0), _StubMode("Static", 1)]
        self.active_mode = 0
        self.colors: list[RGBColor] = []
        self.set_color_calls: list[RGBColor] = []
        self.set_mode_calls: list[str] = []

    def set_mode(self, mode: str | int) -> None:
        self.set_mode_calls.append(str(mode))

    def set_color(self, color: RGBColor) -> None:
        self.set_color_calls.append(color)


class _StubOpenRgbClient:
    def __init__(self, shutdown_log: list[str] | None = None) -> None:
        self.dram = _StubRgbDevice(0, "XPG Spectrix D35", DeviceType.DRAM)
        self.gpu = _StubRgbDevice(1, "Gigabyte Radeon RX 7600", DeviceType.GPU)
        self.mobo = _StubRgbDevice(2, "MSI B450 Tomahawk", DeviceType.MOTHERBOARD)
        self.devices = [self.dram, self.gpu, self.mobo]
        self.disconnected = False
        self._shutdown_log = shutdown_log

    def update(self) -> None:
        return None

    def disconnect(self) -> None:
        if not self.disconnected:
            self.disconnected = True
            if self._shutdown_log is not None:
                self._shutdown_log.append("rgb")


class _InMemoryRtssMapping:
    """Simula a região RTSSSharedMemoryV2 em bytearray para validação ponta a ponta."""

    def __init__(self, buf: bytearray, shutdown_log: list[str] | None = None) -> None:
        self._buf = buf
        self.closed = False
        self._shutdown_log = shutdown_log

    @property
    def buffer(self) -> bytearray:
        return self._buf

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            if self._shutdown_log is not None:
                self._shutdown_log.append("osd")


def _build_rtss_buffer(num_slots: int = 8, slot0_owner: str = "MSI Afterburner") -> bytearray:
    entry_size = OSD_EX_MIN_ENTRY_SIZE
    arr_offset = HEADER_SIZE
    total_size = arr_offset + num_slots * entry_size
    buf = bytearray(total_size)

    header = RtssSharedMemoryHeader(
        dwSignature=RTSS_SIGNATURE_V2,
        dwVersion=RTSS_EXTENDED_OSD_MIN_VERSION,
        dwAppEntrySize=0,
        dwAppArrOffset=0,
        dwAppArrSize=0,
        dwOSDEntrySize=entry_size,
        dwOSDArrOffset=arr_offset,
        dwOSDArrSize=num_slots,
        dwOSDFrame=10,
    )
    buf[:HEADER_SIZE] = bytes(header)

    if slot0_owner:
        slot0_off = arr_offset
        buf[slot0_off + OSD_TEXT_OFFSET : slot0_off + OSD_TEXT_OFFSET + OSD_TEXT_SIZE] = (
            encode_c_string_field("Afterburner Slot 0", OSD_TEXT_SIZE)
        )
        buf[slot0_off + OSD_OWNER_OFFSET : slot0_off + OSD_OWNER_OFFSET + OSD_OWNER_SIZE] = (
            encode_c_string_field(slot0_owner, OSD_OWNER_SIZE)
        )
    return buf


def _fast_config() -> HwPanelConfig:
    return HwPanelConfig(
        sensor_interval_s=0.05,
        rgb_interval_s=0.05,
        osd_interval_s=0.05,
        status_log_interval_s=10.0,
        backoff_schedule_s=(0.05, 0.05, 0.1, 0.1),
        require_admin=False,
    )


def test_sync2_stage1_real_lhm_sensors_with_fake_rgb_and_osd() -> None:
    """Sync 2 Etapa 1: LhmSensorBackend real + FakeRgb + FakeOsd (ignora Vega e Virtual Memory)."""
    computer = _StubLhmComputer()
    sensors = LhmSensorBackend(
        gpu_name_filter="RX 7600",
        computer_factory=lambda: computer,
    )
    fake_rgb = FakeRgb()
    fake_osd = FakeOsd()
    store = StateStore()

    orch = HwPanelOrchestrator(
        config=_fast_config(),
        state_store=store,
        sensor_backend=sensors,
        rgb_backend=fake_rgb,
        osd_backend=fake_osd,
        color_fn=temp_to_color,
    )
    orch.start()
    try:
        assert _wait_until(
            lambda: store.get_snapshot() is not None
            and len(fake_rgb.color_history) >= 1
            and len(fake_osd.text_history) >= 1
        )
        snap = store.get_snapshot()
        assert snap is not None
        assert snap.cpu_temp == 58.0
        assert snap.gpu_temp == 67.0  # RX 7600 selecionada; Vega (99.0C) ignorada
        assert snap.gpu_hotspot == 79.0
        assert snap.ram_used_gb == 13.6  # Generic Memory; Virtual Memory (24.0) ignorada

        expected_color = temp_to_color(67.0, 40.0, 85.0)
        assert fake_rgb.color_history[-1] == expected_color
        assert "CPU 58C 34%" in fake_osd.text_history[-1]
        assert "GPU 67C (HS 79C) 88%" in fake_osd.text_history[-1]
        assert "RAM 13.6GB" in fake_osd.text_history[-1]
    finally:
        orch.stop()

    assert computer.closed is True


def test_sync2_stage1_missing_lhm_dlls_does_not_affect_rgb_or_osd(tmp_path: Path) -> None:
    """Sync 2 Etapa 1: libs/ sem DLLs coloca sensors em ERROR sem derrubar RGB nem OSD."""
    sensors = LhmSensorBackend(libs_dir=tmp_path)
    fake_rgb = FakeRgb()
    fake_osd = FakeOsd()
    store = StateStore()

    orch = HwPanelOrchestrator(
        config=_fast_config(),
        state_store=store,
        sensor_backend=sensors,
        rgb_backend=fake_rgb,
        osd_backend=fake_osd,
    )
    orch.start()
    try:
        assert _wait_until(
            lambda: (h_s := store.get_health("sensors")) is not None
            and h_s.status == BackendStatus.ERROR
            and (h_r := store.get_health("rgb")) is not None
            and h_r.status == BackendStatus.OK
            and (h_o := store.get_health("osd")) is not None
            and h_o.status == BackendStatus.OK
            and len(fake_osd.text_history) >= 1
        )
    finally:
        orch.stop()


def test_sync2_stage2_real_sensors_and_real_openrgb_with_fake_osd() -> None:
    """Sync 2 Etapa 2: LhmSensorBackend + OpenRgbBackend + temp_to_color reais + FakeOsd."""
    computer = _StubLhmComputer()
    client = _StubOpenRgbClient()

    sensors = LhmSensorBackend(gpu_name_filter="RX 7600", computer_factory=lambda: computer)
    rgb = OpenRgbBackend(
        restore_on_close=False,
        register_atexit=False,
        client_factory=lambda **_: client,
    )
    fake_osd = FakeOsd()
    store = StateStore()

    orch = HwPanelOrchestrator(
        config=_fast_config(),
        state_store=store,
        sensor_backend=sensors,
        rgb_backend=rgb,
        osd_backend=fake_osd,
        color_fn=temp_to_color,
    )
    orch.start()
    try:
        assert _wait_until(
            lambda: len(client.dram.set_color_calls) >= 1
            and len(client.gpu.set_color_calls) >= 1
            and len(fake_osd.text_history) >= 1
        )
        # Deduplicação: esperar múltiplos ciclos com temperatura estável
        time.sleep(0.2)
        expected = RGBColor(*temp_to_color(67.0, 40.0, 85.0))
        assert client.dram.set_color_calls == [expected]
        assert client.gpu.set_color_calls == [expected]
        assert client.mobo.set_color_calls == []  # MSI B450 ignorada
    finally:
        orch.stop()

    assert client.dram.set_color_calls[-1] == RGBColor(0, 0, 0)
    assert client.gpu.set_color_calls[-1] == RGBColor(0, 0, 0)
    assert client.disconnected is True


def test_sync2_stage3_full_real_stack_and_reverse_shutdown() -> None:
    """Sync 2 Etapa 3: Stack completa real (LHM + OpenRGB + RTSS) e shutdown OSD -> RGB -> LHM."""
    shutdown_log: list[str] = []
    computer = _StubLhmComputer(shutdown_log=shutdown_log)
    client = _StubOpenRgbClient(shutdown_log=shutdown_log)
    rtss_buf = _build_rtss_buffer(num_slots=8, slot0_owner="MSI Afterburner")
    mapping = _InMemoryRtssMapping(rtss_buf, shutdown_log=shutdown_log)

    sensors = LhmSensorBackend(gpu_name_filter="RX 7600", computer_factory=lambda: computer)
    rgb = OpenRgbBackend(
        restore_on_close=False,
        register_atexit=False,
        client_factory=lambda **_: client,
    )
    osd = RtssOsdBackend(
        owner="HwPanel",
        backoff_schedule=(0.05, 0.05, 0.1, 0.1),
        mapping_opener=lambda: mapping,
    )
    store = StateStore()

    orch = HwPanelOrchestrator(
        config=_fast_config(),
        state_store=store,
        sensor_backend=sensors,
        rgb_backend=rgb,
        osd_backend=osd,
        color_fn=temp_to_color,
    )
    orch.start()
    try:
        header = parse_header(rtss_buf)
        assert _wait_until(
            lambda: read_slot_owner(rtss_buf, header, 1) == "HwPanel"
            and len(client.dram.set_color_calls) >= 1
            and store.get_snapshot() is not None
        )
        # Slot 0 (MSI Afterburner) preservado intacto
        assert read_slot_owner(rtss_buf, header, 0) == "MSI Afterburner"
        assert read_slot_text(rtss_buf, header, 0) == "Afterburner Slot 0"

        # Slot 1 (HwPanel) preenchido com texto real formatado
        slot1_text = read_slot_text(rtss_buf, header, 1)
        assert "CPU 58C 34%" in slot1_text
        assert "GPU 67C (HS 79C) 88%" in slot1_text
        assert "RAM 13.6GB" in slot1_text

        (frame_before_stop,) = struct.unpack_from("<I", rtss_buf, OSD_FRAME_OFFSET)
        assert frame_before_stop > 10
    finally:
        orch.stop()

    # Após shutdown: slot 1 zerado, frame incrementado, ordem inversa estrita OSD -> RGB -> LHM
    header_after = parse_header(rtss_buf)
    assert read_slot_owner(rtss_buf, header_after, 1) == ""
    assert read_slot_text(rtss_buf, header_after, 1) == ""
    assert read_slot_owner(rtss_buf, header_after, 0) == "MSI Afterburner"
    (frame_after_stop,) = struct.unpack_from("<I", rtss_buf, OSD_FRAME_OFFSET)
    assert frame_after_stop > frame_before_stop
    assert shutdown_log == ["osd", "rgb", "sensors"]


def test_sync2_build_real_backends_wires_exact_constructor_arguments() -> None:
    """Garante que build_real_backends() resolve e configura os 3 backends reais corretamente."""
    cfg = HwPanelConfig(
        gpu_name_filter="RX 7600",
        openrgb_host="127.0.0.1",
        openrgb_port=6742,
        rtss_app_name="HwPanel",
        rgb_off_on_exit=True,
        require_admin=False,
    )
    sensor_f, rgb_f, osd_f, color_fn = build_real_backends(cfg)
    assert sensor_f is not None
    assert rgb_f is not None
    assert osd_f is not None
    assert color_fn is not None

    s_inst = sensor_f()
    r_inst = rgb_f()
    o_inst = osd_f()

    assert isinstance(s_inst, LhmSensorBackend)
    assert isinstance(r_inst, OpenRgbBackend)
    assert isinstance(o_inst, RtssOsdBackend)
    assert color_fn(40.0, 40.0, 85.0) == (0, 0, 255)
    assert color_fn(85.0, 40.0, 85.0) == (255, 0, 0)
    # Verifica consistência de restore_on_close com rgb_off_on_exit=True
    assert r_inst._restore_on_close is False  # noqa: SLF001
    assert o_inst._owner == "HwPanel"  # noqa: SLF001


def test_sync2_stage4_real_cli_degraded_smoke_test() -> None:
    """Sync 2 Etapa 4: Smoke test real da CLI app.py --headless sem fakes em ambiente degradado."""
    assert ctypes.sizeof(RtssSharedMemoryHeader) == HEADER_SIZE
    exit_code = main(
        [
            "--headless",
            "--allow-non-admin",
            "--duration",
            "0.6",
            "--log-level",
            "WARNING",
        ]
    )
    assert exit_code == 0
