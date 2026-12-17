"""Testes do controle RGB independente (GPU/RAM), migração de config e layout Iluminação."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from openrgb.utils import DeviceType, RGBColor

from app import HwPanelOrchestrator
from backends.rgb_openrgb import OpenRgbBackend, target_color, temp_to_color
from core.commands import (
    RgbOff,
    SetRgbColor,
    SetRgbLink,
    SetRgbMode,
    SetRgbTargetColor,
    SetRgbTargetEffect,
    SetRgbTargetGradient,
    SetRgbTargetMode,
)
from core.config import HwPanelConfig, load_config, save_config
from core.models import BackendStatus, Snapshot
from core.profiles import profile_to_commands, snapshot_to_profile, validate_profile
from core.state import StateStore
from ui.app_window import PANEL_REGISTRY, HwPanelWindow


@dataclass
class _StubMode:
    name: str
    id: int = 0


class _StubDevice:
    def __init__(
        self,
        dev_id: int,
        name: str,
        dev_type: DeviceType,
        modes: list[str] | None = None,
        fail_on_color: bool = False,
    ) -> None:
        self.id = dev_id
        self.name = name
        self.type = dev_type
        self.modes = [_StubMode(m, i) for i, m in enumerate(modes or ["Direct", "Static", "Wave"])]
        self.active_mode = 0
        self.colors: list[RGBColor] = []
        self.fail_on_color = fail_on_color
        self.set_color_calls: list[RGBColor] = []
        self.set_mode_calls: list[str] = []

    def set_mode(self, mode: str | int) -> None:
        self.set_mode_calls.append(str(mode))

    def set_color(self, color: RGBColor) -> None:
        if self.fail_on_color:
            raise RuntimeError(f"Falha simulada em {self.name}")
        self.set_color_calls.append(color)


class _StubClient:
    def __init__(self, devices: list[_StubDevice]) -> None:
        self.devices = devices
        self.disconnected = False

    def update(self) -> None:
        return None

    def disconnect(self) -> None:
        self.disconnected = True


def test_target_color_gpu_uses_gpu_temp_and_ram_uses_cpu_temp() -> None:
    """GPU usa gpu_temp; RAM usa cpu_temp (com fallback), static devolve cor e off devolve preto."""
    snap = Snapshot(1.0, 40.0, 10.0, 30.0, 85.0, 95.0, 90.0, 2400.0, 160.0, 10.0)

    gpu_grad = {"mode": "temp_gradient", "gradient": [40.0, 85.0]}
    ram_grad = {"mode": "temp_gradient", "gradient": [40.0, 85.0]}

    assert target_color(gpu_grad, snap, target="gpu") == (255, 0, 0)
    assert target_color(ram_grad, snap, target="ram") == (0, 0, 255)
    assert target_color({"mode": "static", "color": [10, 20, 30]}, snap, target="ram") == (
        10,
        20,
        30,
    )
    assert target_color({"mode": "off", "color": [255, 255, 255]}, snap, target="gpu") == (0, 0, 0)


def test_config_migration_and_validation_and_roundtrip(tmp_path: Path) -> None:
    """Config legado migra para ambos os alvos; valores inválidos caem no padrão; roundtrip preserva."""
    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_text(
        json.dumps({"rgb_mode": "static", "rgb_color": [12, 34, 56], "rgb_temp_min": 35.0}),
        encoding="utf-8",
    )
    migrated = load_config(legacy_path)
    assert migrated.rgb["linked"] is False
    assert migrated.rgb["gpu"]["mode"] == "static"
    assert migrated.rgb["gpu"]["color"] == [12, 34, 56]
    assert migrated.rgb["ram"]["mode"] == "static"
    assert migrated.rgb["ram"]["color"] == [12, 34, 56]

    # Valores inválidos em rgb caem no padrão sem exceção
    bad_cfg = HwPanelConfig(
        rgb={
            "linked": "sim",
            "gpu": {"mode": "invalido", "color": [999, -1, 0], "gradient": [90, 40]},
            "ram": "corrompido",
        }
    )
    assert bad_cfg.rgb["linked"] is False
    assert bad_cfg.rgb["gpu"]["mode"] == "static"
    assert bad_cfg.rgb["gpu"]["color"] == [0, 120, 255]
    assert bad_cfg.rgb["gpu"]["gradient"] == [40.0, 85.0]
    assert bad_cfg.rgb["ram"]["color"] == [255, 0, 80]

    # Roundtrip completo
    custom = HwPanelConfig(
        rgb={
            "linked": True,
            "gpu": {"mode": "temp_gradient", "color": [1, 2, 3], "gradient": [45.0, 80.0], "effect": None},
            "ram": {"mode": "device_effect", "color": [4, 5, 6], "gradient": [30.0, 70.0], "effect": "Wave"},
        }
    )
    saved_path = save_config(custom, tmp_path / "config.json")
    reloaded = load_config(saved_path)
    assert reloaded.rgb == custom.rgb


def test_openrgb_backend_isolates_gpu_and_ram_and_restores_direct_after_effect() -> None:
    """Alterar GPU não toca RAM; múltiplos DIMMs formam alvo 'ram'; efeito -> static volta a Direct."""
    gpu = _StubDevice(0, "Gigabyte Radeon RX 7600", DeviceType.GPU, ["Direct", "Wave"])
    ram1 = _StubDevice(1, "XPG D35 Slot 1", DeviceType.DRAM, ["Direct", "Rainbow"])
    ram2 = _StubDevice(2, "XPG D35 Slot 2", DeviceType.DRAM, ["Direct", "Rainbow"])
    client = _StubClient([gpu, ram1, ram2])

    backend = OpenRgbBackend(
        restore_on_close=False,
        register_atexit=False,
        client_factory=lambda **_: client,
    )
    backend.connect()

    grouped = backend.list_devices_by_target()
    assert len(grouped["gpu"]) == 1
    assert len(grouped["ram"]) == 2

    # Alterar só GPU não mexe na RAM
    backend.set_color("gpu", 10, 20, 30)
    assert gpu.set_color_calls == [RGBColor(10, 20, 30)]
    assert ram1.set_color_calls == []
    assert ram2.set_color_calls == []

    # Alterar só RAM atualiza os 2 módulos sem mexer na GPU
    backend.set_color("ram", 200, 0, 50)
    assert ram1.set_color_calls == [RGBColor(200, 0, 50)]
    assert ram2.set_color_calls == [RGBColor(200, 0, 50)]
    assert len(gpu.set_color_calls) == 1

    # Efeito nativo na GPU e depois volta para cor estática deve chamar set_mode("Direct") de novo
    backend.set_effect("gpu", "Wave")
    assert gpu.set_mode_calls[-1] == "Wave"
    backend.set_color("gpu", 5, 6, 7)
    assert gpu.set_mode_calls[-1] == "Direct"

    # Falha isolada na GPU não impede RAM
    gpu.fail_on_color = True
    backend.set_color("gpu", 1, 1, 1)
    assert backend.target_health("gpu").status == BackendStatus.ERROR
    backend.set_color("ram", 9, 9, 9)
    assert backend.target_health("ram").status == BackendStatus.OK
    assert ram1.set_color_calls[-1] == RGBColor(9, 9, 9)


def test_command_routing_per_target_and_legacy_and_profiles() -> None:
    """Comandos por alvo alteram só seu alvo; comandos legados alteram ambos; perfis suportam ambos."""
    store = StateStore()
    orch = HwPanelOrchestrator(config=HwPanelConfig(require_admin=False), state_store=store)

    assert orch.apply_command(SetRgbTargetColor("gpu", 11, 22, 33)) is True
    assert store.get_config().rgb["gpu"]["color"] == [11, 22, 33]
    assert store.get_config().rgb["ram"]["color"] == [255, 0, 80]

    assert orch.apply_command(SetRgbTargetMode("gpu", "temp_gradient")) is True
    assert orch.apply_command(SetRgbTargetGradient("gpu", 45.0, 80.0)) is True
    assert orch.apply_command(SetRgbTargetEffect("ram", "Wave")) is True
    assert store.get_config().rgb["gpu"]["mode"] == "temp_gradient"
    assert store.get_config().rgb["ram"]["mode"] == "device_effect"
    assert store.get_config().rgb["ram"]["effect"] == "Wave"

    # Rejeição defensiva
    assert orch.apply_command(SetRgbTargetColor("motherboard", 1, 2, 3)) is False
    assert orch.apply_command(SetRgbTargetGradient("gpu", 80.0, 40.0)) is False

    # Link
    assert orch.apply_command(SetRgbLink(True)) is True
    assert store.get_config().rgb["linked"] is True

    # Comandos legados valem para os dois alvos
    assert orch.apply_command(SetRgbColor(7, 8, 9)) is True
    assert store.get_config().rgb["gpu"]["color"] == [7, 8, 9]
    assert store.get_config().rgb["ram"]["color"] == [7, 8, 9]
    assert orch.apply_command(SetRgbMode("off")) is True
    assert store.get_config().rgb["gpu"]["mode"] == "off"
    assert store.get_config().rgb["ram"]["mode"] == "off"
    assert orch.apply_command(RgbOff()) is True

    # Perfis novos e legados
    prof_new = snapshot_to_profile(store.get_config())
    assert validate_profile(prof_new)[0] is True
    cmds_new = profile_to_commands(prof_new)
    assert any(isinstance(c, SetRgbLink) for c in cmds_new)
    assert any(isinstance(c, SetRgbTargetMode) for c in cmds_new)

    prof_legacy = {"rgb_mode": "static", "rgb_color": [1, 2, 3], "osd_enabled": False}
    assert validate_profile(prof_legacy)[0] is True
    assert any(isinstance(c, SetRgbColor) for c in profile_to_commands(prof_legacy))


def test_rgb_worker_independent_and_linked_modes() -> None:
    """RgbWorker aplica modos independentes (GPU gradiente, RAM estática) e espelha quando linked."""
    gpu = _StubDevice(0, "Gigabyte Radeon RX 7600", DeviceType.GPU)
    ram = _StubDevice(1, "XPG D35", DeviceType.DRAM)
    client = _StubClient([gpu, ram])
    backend = OpenRgbBackend(
        restore_on_close=False,
        register_atexit=False,
        client_factory=lambda **_: client,
    )
    store = StateStore()
    store.set_snapshot(Snapshot(1.0, 40.0, 10.0, 30.0, 85.0, 95.0, 90.0, 2400.0, 160.0, 10.0))

    cfg = HwPanelConfig(
        sensor_interval_s=0.05,
        rgb_interval_s=0.05,
        osd_interval_s=0.05,
        enable_sensors=False,
        enable_osd=False,
        require_admin=False,
        rgb={
            "linked": False,
            "gpu": {"mode": "temp_gradient", "color": [0, 0, 255], "gradient": [40.0, 85.0], "effect": None},
            "ram": {"mode": "static", "color": [0, 255, 0], "gradient": [30.0, 70.0], "effect": None},
        },
    )
    orch = HwPanelOrchestrator(config=cfg, state_store=store, rgb_backend=backend, color_fn=temp_to_color)
    orch.start()
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (not gpu.set_color_calls or not ram.set_color_calls):
            time.sleep(0.02)
        assert gpu.set_color_calls[-1] == RGBColor(255, 0, 0)
        assert ram.set_color_calls[-1] == RGBColor(0, 255, 0)

        # Ativa sincronização: RAM passa a espelhar GPU (vermelho 255,0,0)
        store.enqueue_command(SetRgbLink(True))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and ram.set_color_calls[-1] != RGBColor(255, 0, 0):
            time.sleep(0.02)
        assert ram.set_color_calls[-1] == RGBColor(255, 0, 0)
    finally:
        orch.stop()


def test_sidebar_order_and_lighting_panel_sync_no_feedback_loop() -> None:
    """Sidebar segue ordem Início · Iluminação · OSD · Status · Configurações e abre em Início."""
    labels = [label for _, label, _, _ in PANEL_REGISTRY]
    assert labels == ["Início", "Iluminação", "OSD", "Status", "Configurações"]

    store = StateStore()
    store.set_config(
        HwPanelConfig(
            require_admin=False,
            tray_enabled=False,
            enable_tray=False,
            first_run_done=True,
            hotkeys={},
        )
    )
    orch = HwPanelOrchestrator(config=store.get_config(), state_store=store)
    win = HwPanelWindow(orch, store)
    win.withdraw()
    try:
        assert win._active_key == "dashboard"
        win.select_panel("lighting")
        lighting_panel = win._panels["lighting"]
        assert store.command_queue.empty()
        lighting_panel.refresh()
        assert store.command_queue.empty()  # sem loop de feedback
    finally:
        win.shutdown()
