"""Testes do Overview, aba Hardware (~800 sensores < 30ms), Alertas e read_all sob demanda."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from app import HwPanelOrchestrator
from backends.sensors_lhm import LhmSensorBackend, map_records_to_overview_extras
from core.alerts import (
    ALERT_LEVEL_CRITICAL,
    ALERT_LEVEL_WARN,
    AlertEngineState,
    default_alert_rules,
    evaluate_alerts,
    validate_alert_thresholds,
)
from core.commands import ResetMinMax, SetFullTreeEnabled, SetHiddenHardwareIds, SetTempUnit
from core.config import HwPanelConfig, load_config, save_config
from core.hardware_tree import SessionMinMaxTracker, filter_hardware_tree
from core.models import BackendHealth, BackendStatus, HardwareNode, OverviewExtras, SensorItem, Snapshot
from core.state import StateStore
from ui.app_window import PANEL_REGISTRY, HwPanelWindow
from ui.panels.hardware import HardwarePanel, flatten_visible_rows


@dataclass
class _StubLhmSensor:
    SensorType: str
    Name: str
    Value: float | None
    Min: float | None = None
    Max: float | None = None
    Identifier: str | None = None


@dataclass
class _StubLhmHw:
    HardwareType: str
    Name: str
    Sensors: list[_StubLhmSensor] = field(default_factory=list)
    SubHardware: list[_StubLhmHw] = field(default_factory=list)
    Identifier: str | None = None
    update_count: int = 0

    def Update(self) -> None:
        self.update_count += 1


class _StubComputer:
    def __init__(self, hardware: list[_StubLhmHw]) -> None:
        self.Hardware = hardware
        self.IsCpuEnabled = False
        self.IsGpuEnabled = False
        self.IsMemoryEnabled = False
        self.IsStorageEnabled = False
        self.IsNetworkEnabled = False
        self.IsBatteryEnabled = False

    def Open(self) -> None:
        return None

    def Close(self) -> None:
        return None


def _build_800_sensor_tree() -> list[HardwareNode]:
    """Constrói árvore realista simulada com ~800 sensores (CPU, RX 7600, Vega, RAM, Storage)."""
    devices: list[HardwareNode] = []
    specs = [
        ("/amdcpu/0", "AMD Ryzen 7 5700G", "Cpu", 220),
        ("/gpu-amd/0", "Gigabyte Radeon RX 7600 GAMING OC 8G", "GpuAmd", 180),
        ("/gpu-amd/1", "AMD Radeon(TM) Graphics (Vega)", "GpuAmd", 80),
        ("/ram", "Generic Memory", "Memory", 40),
        ("/nvme/0", "NVMe SSD 1TB", "Storage", 140),
        ("/nic/0", "Realtek PCIe GbE", "Network", 140),
    ]
    kinds = ("temperature", "load", "power", "voltage", "clock", "fan", "data")
    units = ("°C", "%", "W", "V", "MHz", "RPM", "GB")
    for dev_id, name, hw_type, count in specs:
        items = tuple(
            SensorItem(
                id=f"{dev_id}/sensor/{i}",
                name=f"Sensor {i} ({kinds[i % len(kinds)]})",
                kind=kinds[i % len(kinds)],
                value=float(35 + (i % 50)),
                min=30.0,
                max=88.0,
                unit=units[i % len(units)],
            )
            for i in range(count)
        )
        devices.append(HardwareNode(id=dev_id, name=name, hw_type=hw_type, sensors=items))
    return devices


def test_evaluate_alerts_thresholds_sustained_duration_and_hysteresis() -> None:
    """Valida tempo mínimo sustentado (5s), promoção aviso->crítico e histerese (3°C)."""
    rules = default_alert_rules()
    state = AlertEngineState()

    # Pico de 92°C por apenas 2s (< 5s): não deve disparar ainda
    active, state = evaluate_alerts({"cpu_temp": 92.0}, rules, state, now_ts=100.0)
    assert active == []
    active, state = evaluate_alerts({"cpu_temp": 92.0}, rules, state, now_ts=102.0)
    assert active == []

    # Sustentado >= 5s (t=105.0): dispara CRÍTICO e entra no histórico
    active, state = evaluate_alerts({"cpu_temp": 92.0}, rules, state, now_ts=105.0)
    assert len(active) == 1
    assert active[0].level == ALERT_LEVEL_CRITICAL
    assert len(state.history) == 1

    # Cai para 88°C (ainda >= 90 - 3 = 87°C): histerese mantém CRÍTICO sem oscilar
    active, state = evaluate_alerts({"cpu_temp": 88.0}, rules, state, now_ts=106.0)
    assert len(active) == 1
    assert active[0].level == ALERT_LEVEL_CRITICAL

    # Cai para 85°C (< 87°C, mas >= 80 - 3 = 77°C): rebaixa para AVISO
    active, state = evaluate_alerts({"cpu_temp": 85.0}, rules, state, now_ts=107.0)
    assert len(active) == 1
    assert active[0].level == ALERT_LEVEL_WARN

    # Cai para 75°C (< 77°C): limpa alerta
    active, state = evaluate_alerts({"cpu_temp": 75.0}, rules, state, now_ts=108.0)
    assert active == []

    assert validate_alert_thresholds(80.0, 90.0)[0] is True
    assert validate_alert_thresholds(95.0, 90.0)[0] is False


def test_session_minmax_tracker_and_reset_minmax() -> None:
    """Rastreia mín/máx desde o início da sessão e limpa completamente no ResetMinMax."""
    tracker = SessionMinMaxTracker()
    node1 = HardwareNode(
        id="/cpu/0",
        name="Ryzen 7 5700G",
        hw_type="Cpu",
        sensors=(SensorItem("/cpu/0/t", "Core (Tctl/Tdie)", "temperature", 55.0, None, None, "°C"),),
    )
    node2 = HardwareNode(
        id="/cpu/0",
        name="Ryzen 7 5700G",
        hw_type="Cpu",
        sensors=(SensorItem("/cpu/0/t", "Core (Tctl/Tdie)", "temperature", 72.0, None, None, "°C"),),
    )
    node3 = HardwareNode(
        id="/cpu/0",
        name="Ryzen 7 5700G",
        hw_type="Cpu",
        sensors=(SensorItem("/cpu/0/t", "Core (Tctl/Tdie)", "temperature", 48.0, None, None, "°C"),),
    )

    tracker.apply_to_tree([node1])
    tracker.apply_to_tree([node2])
    res = tracker.apply_to_tree([node3])[0].sensors[0]
    assert res.min == 48.0
    assert res.max == 72.0

    tracker.reset()
    res_after = tracker.apply_to_tree([node2])[0].sensors[0]
    assert res_after.min == 72.0
    assert res_after.max == 72.0


def test_hardware_tree_filter_search_and_hidden_persistence(tmp_path: Path) -> None:
    """Filtra por busca, tipo e itens ocultos; persistência em config.json restaura ocultos."""
    tree = _build_800_sensor_tree()

    # Busca por RX 7600 + filtro temperature
    filtered = filter_hardware_tree(tree, search_query="RX 7600", kind_filter="temperature")
    assert len(filtered) == 1
    assert "RX 7600" in filtered[0].name
    assert all(s.kind == "temperature" for s in filtered[0].sensors)

    # Ocultar um dispositivo inteiro e persistir em config.json
    hidden = {"/gpu-amd/1"}
    without_vega = filter_hardware_tree(tree, hidden_ids=hidden, show_hidden=False)
    assert all(n.id != "/gpu-amd/1" for n in without_vega)
    with_vega = filter_hardware_tree(tree, hidden_ids=hidden, show_hidden=True)
    assert any(n.id == "/gpu-amd/1" for n in with_vega)

    cfg = HwPanelConfig(hidden_hardware_ids=["/gpu-amd/1", "/amdcpu/0/sensor/0"])
    saved = save_config(cfg, tmp_path / "config.json")
    reloaded = load_config(saved)
    assert reloaded.hidden_hardware_ids == ["/gpu-amd/1", "/amdcpu/0/sensor/0"]


def test_sensor_worker_read_all_only_runs_when_full_tree_enabled() -> None:
    """Fora da aba Hardware, read_all() NÃO é chamado; ao ativar SetFullTreeEnabled(True), coleta."""
    read_all_calls = 0

    class _TrackingSensors:
        def open(self) -> None:
            return None

        def read(self) -> Snapshot:
            return Snapshot(time.time(), 55.0, 20.0, 35.0, 62.0, 74.0, 80.0, 2400.0, 150.0, 12.0)

        def read_all(self) -> list[HardwareNode]:
            nonlocal read_all_calls
            read_all_calls += 1
            return _build_800_sensor_tree()[:2]

        def close(self) -> None:
            return None

        def health(self) -> BackendHealth:
            return BackendHealth(BackendStatus.OK, "OK", time.time())

    store = StateStore()
    cfg = HwPanelConfig(
        sensor_interval_s=0.05,
        full_tree_interval_s=0.25,
        enable_rgb=False,
        enable_osd=False,
        require_admin=False,
    )
    orch = HwPanelOrchestrator(config=cfg, state_store=store, sensor_backend=_TrackingSensors())
    orch.start()
    try:
        time.sleep(0.25)
        assert read_all_calls == 0  # fora da aba Hardware: zero chamadas a read_all()!

        store.enqueue_command(SetFullTreeEnabled(True))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and read_all_calls == 0:
            time.sleep(0.02)
        assert read_all_calls >= 1
        assert len(store.get_hardware_tree()) == 2

        store.enqueue_command(ResetMinMax())
        store.enqueue_command(SetFullTreeEnabled(False))
        time.sleep(0.15)
        calls_after_disable = read_all_calls
        time.sleep(0.35)
        assert read_all_calls == calls_after_disable
    finally:
        orch.stop()


def test_overview_extras_and_storage_network_isolation() -> None:
    """Valida OverviewExtras (CPU clock, VRAM, Vega, RAM %, Storage, Network) e read_all()."""
    hw_list = [
        _StubLhmHw(
            "Cpu",
            "AMD Ryzen 7 5700G",
            [
                _StubLhmSensor("Temperature", "Core (Tctl/Tdie)", 52.0),
                _StubLhmSensor("Load", "CPU Total", 28.0),
                _StubLhmSensor("Clock", "Core #1", 4450.0),
            ],
            Identifier="/amdcpu/0",
        ),
        _StubLhmHw(
            "GpuAmd",
            "Gigabyte Radeon RX 7600 GAMING OC 8G",
            [
                _StubLhmSensor("Temperature", "GPU Core", 64.0),
                _StubLhmSensor("SmallData", "GPU Memory Used", 4096.0),
                _StubLhmSensor("SmallData", "GPU Memory Total", 8192.0),
            ],
            Identifier="/gpu-amd/0",
        ),
        _StubLhmHw(
            "GpuAmd",
            "AMD Radeon(TM) Graphics",
            [_StubLhmSensor("Load", "GPU Core", 5.0)],
            Identifier="/gpu-amd/1",
        ),
        _StubLhmHw(
            "Memory",
            "Generic Memory",
            [
                _StubLhmSensor("Data", "Memory Used", 16.0),
                _StubLhmSensor("Data", "Memory Available", 16.0),
            ],
            Identifier="/ram",
        ),
    ]
    backend = LhmSensorBackend(
        gpu_name_filter="RX 7600",
        computer_factory=lambda: _StubComputer(hw_list),
    )
    backend.open()
    snap = backend.read()
    extras = backend.last_overview_extras()
    assert snap.gpu_temp == 64.0
    assert extras.cpu_clock_mhz == 4450.0
    assert extras.gpu_vram_used_gb == 4.0
    assert extras.gpu_vram_total_gb == 8.0
    assert extras.igpu_name == "AMD Radeon(TM) Graphics"
    assert extras.ram_total_gb == 32.0
    assert extras.ram_load_pct == 50.0
    assert extras.battery_pct is None

    nodes = backend.read_all()
    assert len(nodes) == 4
    assert nodes[0].id == "/amdcpu/0"
    assert map_records_to_overview_extras([]).battery_pct is None
    backend.close()


def test_800_sensors_hardware_panel_refresh_under_30ms_and_overview_unit_conversion() -> None:
    """Árvore com 800 sensores atualiza HardwarePanel.refresh() em < 30 ms e °C/°F funciona."""
    labels = [label for _, label, _, _ in PANEL_REGISTRY]
    assert labels == ["Início", "Hardware", "Alertas", "Iluminação", "OSD", "Status", "Configurações"]

    store = StateStore()
    cfg = HwPanelConfig(
        require_admin=False,
        tray_enabled=False,
        enable_tray=False,
        first_run_done=True,
        hotkeys={},
    )
    orch = HwPanelOrchestrator(config=cfg, state_store=store)
    store.set_snapshot(Snapshot(1.0, 30.0, 25.0, 40.0, 60.0, 72.0, 80.0, 2400.0, 150.0, 16.0))
    store.set_overview_extras(OverviewExtras(cpu_clock_mhz=4400.0, ram_total_gb=32.0, ram_load_pct=50.0))
    tree_800 = _build_800_sensor_tree()
    store.set_hardware_tree(tree_800)

    win = HwPanelWindow(orch, store)
    win.withdraw()
    try:
        # 1. Overview em °C e depois °F
        dash = win._panels["dashboard"]
        dash.refresh()
        assert "60.0 °C" in dash._card_gpu._big_val.cget("text")
        assert orch.apply_command(SetTempUnit("F")) is True
        dash.refresh()
        assert "140.0 °F" in dash._card_gpu._big_val.cget("text")

        # 2. HardwarePanel com 800 sensores expandidos: medir refresh()
        win.select_panel("hardware")
        hw_panel: HardwarePanel = win._panels["hardware"]  # type: ignore[assignment]
        hw_panel.expand_all()
        assert len(hw_panel._rows) == 806  # 6 dispositivos + 800 sensores

        # Aquece e mede 5 ciclos de refresh()
        hw_panel.refresh()
        t0 = time.perf_counter()
        hw_panel.refresh()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 30.0, f"HardwarePanel.refresh() levou {elapsed_ms:.2f} ms (>= 30 ms)"

        # Verifica que flatten_visible_rows converte temperaturas para °F mantendo outras unidades
        rows = flatten_visible_rows(tree_800[:1], {"/amdcpu/0"}, temp_unit="F")
        temp_row = next(r for r in rows if not r.is_group and r.subtitle == "temperature")
        assert temp_row.unit_str == "°F"

        # 3. AlertsPanel instancia e atualiza sem erro
        win.select_panel("alerts")
        win._panels["alerts"].refresh()

        # 4. Ocultar item via comando
        assert orch.apply_command(SetHiddenHardwareIds(("/gpu-amd/1",))) is True
        assert store.get_config().hidden_hardware_ids == ["/gpu-amd/1"]
    finally:
        win.shutdown()
