"""Testes unitários dos controles de UI do Agente F (RGB, OSD, Configurações e comandos)."""

from __future__ import annotations

import ast
import types
from pathlib import Path
from typing import Any

import pytest

from app import HwPanelOrchestrator
from core.commands import (
    ResetConfig,
    SaveConfig,
    SetBackendEnabled,
    SetGradientRange,
    SetOpenRgbSettings,
    SetOsdEnabled,
    SetOsdMetrics,
    SetPollInterval,
    SetRgbColor,
    SetRgbMode,
    SetUiSettings,
)
from core.config import HwPanelConfig, load_config
from core.models import Snapshot
from core.osd_format import (
    OSD_METRIC_KEYS,
    format_osd_text,
    format_osd_text_from_metrics,
    get_enabled_osd_metrics,
)
from core.state import StateStore
from ui.panels.rgb import (
    Debouncer,
    compute_gradient_preview_colors,
    format_rgb_hex,
    validate_gradient_range,
    validate_rgb_hex,
)
from ui.panels.settings import apply_autostart_preference, validate_poll_interval

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class _FakeClock:
    """Relógio monotônico determinístico em segundos para testes do Debouncer."""

    def __init__(self, initial_s: float = 100.0) -> None:
        self.now = initial_s

    def __call__(self) -> float:
        return self.now

    def advance_ms(self, ms: float) -> None:
        self.now += ms / 1000.0


# ---------------------------------------------------------------------------
# 1. Validação de faixa de gradiente térmico
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_min", "raw_max", "expected"),
    [
        ("40", "85", (40.0, 85.0)),
        ("35.5", "79,5", (35.5, 79.5)),
        ("0", "120", (0.0, 120.0)),
        ("  42.25 ", " 88.75 ", (42.25, 88.75)),
    ],
)
def test_validate_gradient_range_valid(
    raw_min: str,
    raw_max: str,
    expected: tuple[float, float],
) -> None:
    assert validate_gradient_range(raw_min, raw_max) == expected


@pytest.mark.parametrize(
    ("raw_min", "raw_max"),
    [
        ("85", "40"),  # invertida
        ("50", "50"),  # igual
        ("", "85"),  # t_min vazio
        ("40", ""),  # t_max vazio
        ("   ", "   "),  # espaços
        ("abc", "85"),  # não numérico
        ("40", "xyz"),  # não numérico
        ("nan", "85"),  # NaN
        ("40", "inf"),  # Inf
        ("-1", "80"),  # abaixo de 0
        ("40", "121"),  # acima de 120
        ("-10", "-1"),  # ambos negativos
        ("125", "130"),  # ambos > 120
    ],
)
def test_validate_gradient_range_invalid(raw_min: str, raw_max: str) -> None:
    with pytest.raises(ValueError):
        validate_gradient_range(raw_min, raw_max)


# ---------------------------------------------------------------------------
# 2. Validação de Hex RGB e preview de gradiente
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_hex", "expected"),
    [
        ("#0080FF", (0, 128, 255)),
        ("0080ff", (0, 128, 255)),
        ("  #ff00aa  ", (255, 0, 170)),
        ("#000000", (0, 0, 0)),
        ("FFFFFF", (255, 255, 255)),
    ],
)
def test_validate_rgb_hex_valid(raw_hex: str, expected: tuple[int, int, int]) -> None:
    assert validate_rgb_hex(raw_hex) == expected


@pytest.mark.parametrize(
    "raw_hex",
    ["", "   ", "#", "#FFF", "#12345", "#1234567", "#GG0000", "ZZZZZZ", "##00FF00"],
)
def test_validate_rgb_hex_invalid(raw_hex: str) -> None:
    with pytest.raises(ValueError):
        validate_rgb_hex(raw_hex)


def test_format_rgb_hex_clamps_and_formats() -> None:
    assert format_rgb_hex(0, 128, 255) == "#0080FF"
    assert format_rgb_hex(-10, 300, 15) == "#00FF0F"


def test_compute_gradient_preview_colors() -> None:
    colors = compute_gradient_preview_colors(steps=24)
    assert len(colors) == 24
    assert colors[0] == "#0000FF"
    assert colors[-1] == "#FF0000"
    for item in colors:
        r, g, b = validate_rgb_hex(item)
        assert g == 0
        assert 0 <= r <= 255
        assert 0 <= b <= 255

    with pytest.raises(ValueError):
        compute_gradient_preview_colors(steps=1)


# ---------------------------------------------------------------------------
# 3. Validação de intervalo de polling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0.1", 0.1),
        ("1", 1.0),
        ("1,5", 1.5),
        ("60", 60.0),
        (" 2.25 ", 2.25),
    ],
)
def test_validate_poll_interval_valid(raw: str, expected: float) -> None:
    assert validate_poll_interval(raw) == pytest.approx(expected)


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "0", "-1", "0.05", "0.099", "60.1", "120", "abc", "nan", "inf"],
)
def test_validate_poll_interval_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        validate_poll_interval(raw)


# ---------------------------------------------------------------------------
# 4. Debouncer (150 ms) com relógio determinístico
# ---------------------------------------------------------------------------


def test_debouncer_enforces_150ms_interval() -> None:
    clock = _FakeClock(initial_s=50.0)
    debouncer = Debouncer(min_interval_ms=150.0, clock_fn=clock)

    assert debouncer.min_interval_ms == pytest.approx(150.0)
    assert debouncer.remaining_ms() == pytest.approx(0.0)

    # Primeiro disparo sempre permitido
    assert debouncer.should_dispatch() is True
    assert debouncer.remaining_ms() == pytest.approx(150.0)

    # Dentro de 150 ms: bloqueado
    clock.advance_ms(50.0)
    assert debouncer.should_dispatch() is False
    assert debouncer.remaining_ms() == pytest.approx(100.0)

    clock.advance_ms(99.0)
    assert debouncer.should_dispatch() is False

    # Atingiu 150 ms: liberado novamente
    clock.advance_ms(1.0)
    assert debouncer.should_dispatch() is True

    # Testa helper call() e reset()
    calls: list[int] = []
    assert debouncer.call(calls.append, 1) is False
    assert calls == []

    debouncer.reset()
    assert debouncer.call(calls.append, 2) is True
    assert calls == [2]


def test_debouncer_rejects_negative_interval() -> None:
    with pytest.raises(ValueError):
        Debouncer(min_interval_ms=-1.0)


# ---------------------------------------------------------------------------
# 5. Formatação exata do OSD (core.osd_format)
# ---------------------------------------------------------------------------


def test_osd_format_full_snapshot_and_all_metrics() -> None:
    snap = Snapshot(
        ts=1000.0,
        cpu_temp=62.4,
        cpu_load=38.2,
        cpu_power=65.0,
        gpu_temp=58.0,
        gpu_hotspot=71.3,
        gpu_load=94.0,
        gpu_clock=2650.0,
        gpu_power=165.4,
        ram_used_gb=14.3,
    )
    text = format_osd_text_from_metrics(snap, OSD_METRIC_KEYS)
    assert text == "CPU 62C 38% 65W | GPU 58C (HS 71C) 94% 2650MHz 165W | RAM 14.3GB"


def test_osd_format_handles_none_nan_inf_and_empty_metrics() -> None:
    snap = Snapshot(
        ts=1000.0,
        cpu_temp=float("nan"),
        cpu_load=None,
        cpu_power=float("inf"),
        gpu_temp=55.0,
        gpu_hotspot=None,
        gpu_load=50.0,
        gpu_clock=None,
        gpu_power=None,
        ram_used_gb=None,
    )
    text = format_osd_text_from_metrics(
        snap,
        ("cpu_temp", "cpu_load", "cpu_power", "gpu_temp", "gpu_hotspot", "ram_used_gb"),
        separator=" / ",
    )
    assert text == "CPU N/A N/A N/A / GPU 55C (HS N/A) / RAM N/A"
    assert format_osd_text_from_metrics(None, ("cpu_temp", "ram_used_gb")) == "CPU N/A | RAM N/A"
    assert format_osd_text_from_metrics(snap, ()) == ""


def test_osd_format_matches_config_flags() -> None:
    cfg = HwPanelConfig(
        osd_show_cpu_temp=True,
        osd_show_cpu_load=False,
        osd_show_cpu_power=False,
        osd_show_gpu_temp=True,
        osd_show_gpu_hotspot=False,
        osd_show_gpu_load=False,
        osd_show_gpu_clock=True,
        osd_show_gpu_power=False,
        osd_show_ram=True,
        osd_separator=" - ",
    )
    enabled = get_enabled_osd_metrics(cfg)
    assert enabled == ("cpu_temp", "gpu_temp", "gpu_clock", "ram_used_gb")

    snap = Snapshot(
        ts=1.0,
        cpu_temp=50.0,
        cpu_load=20.0,
        cpu_power=40.0,
        gpu_temp=60.0,
        gpu_hotspot=72.0,
        gpu_load=80.0,
        gpu_clock=2400.0,
        gpu_power=150.0,
        ram_used_gb=12.5,
    )
    assert format_osd_text(snap, cfg) == "CPU 50C - GPU 60C 2400MHz - RAM 12.5GB"


# ---------------------------------------------------------------------------
# 6. Helper de autostart (com mock e fallback gracioso)
# ---------------------------------------------------------------------------


def test_apply_autostart_preference_success_and_fallbacks() -> None:
    events: list[str] = []
    fake_mod = types.SimpleNamespace(
        enable_autostart=lambda: events.append("enable"),
        disable_autostart=lambda: events.append("disable"),
    )

    ok_on, msg_on = apply_autostart_preference(True, loader=lambda _n: fake_mod)
    assert ok_on is True
    assert "ativado" in msg_on.lower()
    assert events == ["enable"]

    ok_off, msg_off = apply_autostart_preference(False, loader=lambda _n: fake_mod)
    assert ok_off is True
    assert "removido" in msg_off.lower()
    assert events == ["enable", "disable"]

    def _missing(_name: str) -> Any:
        raise FileNotFoundError("não existe")

    ok_missing, msg_missing = apply_autostart_preference(True, loader=_missing)
    assert ok_missing is False
    assert "não está disponível" in msg_missing.lower()

    def _denied() -> None:
        raise PermissionError("sem elevação")

    denied_mod = types.SimpleNamespace(enable_autostart=_denied, disable_autostart=_denied)
    ok_denied, msg_denied = apply_autostart_preference(True, loader=lambda _n: denied_mod)
    assert ok_denied is False
    assert "administrador" in msg_denied.lower()


# ---------------------------------------------------------------------------
# 7. Validação defensiva em HwPanelOrchestrator.apply_command
# ---------------------------------------------------------------------------


def _make_orchestrator(config_path: Path | None = None) -> HwPanelOrchestrator:
    cfg = HwPanelConfig(enable_sensors=False, enable_rgb=False, enable_osd=False)
    store = StateStore()
    return HwPanelOrchestrator(
        config=cfg,
        state_store=store,
        config_path=config_path,
    )


@pytest.mark.parametrize(
    "bad_command",
    [
        SetRgbMode(mode="rainbow"),
        SetRgbColor(r=256, g=0, b=0),
        SetRgbColor(r=-1, g=0, b=0),
        SetRgbColor(r=True, g=0, b=0),  # type: ignore[arg-type]
        SetGradientRange(t_min=85.0, t_max=40.0),
        SetGradientRange(t_min=50.0, t_max=50.0),
        SetGradientRange(t_min=-5.0, t_max=60.0),
        SetGradientRange(t_min=40.0, t_max=130.0),
        SetGradientRange(t_min=float("nan"), t_max=80.0),
        SetPollInterval(seconds=0.0),
        SetPollInterval(seconds=0.05),
        SetPollInterval(seconds=61.0),
        SetPollInterval(seconds=-2.0),
        SetOsdMetrics(metrics=("cpu_temp", "metrica_inexistente")),
        SetBackendEnabled(backend="desconhecido", enabled=True),
        SetOsdEnabled(enabled="sim"),  # type: ignore[arg-type]
        SetOpenRgbSettings(path=123, auto_launch=True),  # type: ignore[arg-type]
        SetUiSettings(start_minimized="no", enable_tray=False),  # type: ignore[arg-type]
        object(),
    ],
)
def test_orchestrator_apply_command_rejects_invalid_commands(bad_command: Any) -> None:
    orch = _make_orchestrator()
    before = orch.config
    assert orch.apply_command(bad_command) is False
    assert orch.config == before
    assert orch.state_store.get_config() == before


def test_orchestrator_apply_command_accepts_valid_commands_and_persists(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    orch = _make_orchestrator(config_path=cfg_file)

    assert orch.apply_command(SetRgbMode("static")) is True
    assert orch.config.rgb_mode == "static"

    assert orch.apply_command(SetRgbColor(10, 20, 30)) is True
    assert orch.config.rgb_static_color == (10, 20, 30)

    assert orch.apply_command(SetGradientRange(35.0, 80.0)) is True
    assert (orch.config.rgb_temp_min, orch.config.rgb_temp_max) == (35.0, 80.0)

    assert orch.apply_command(SetOsdEnabled(True)) is True
    assert orch.config.enable_osd is True

    assert orch.apply_command(SetOsdMetrics(("cpu_temp", "gpu_temp"))) is True
    assert get_enabled_osd_metrics(orch.config) == ("cpu_temp", "gpu_temp")

    assert orch.apply_command(SetPollInterval(2.5)) is True
    assert orch.config.sensor_interval_s == pytest.approx(2.5)
    assert orch.config.rgb_interval_s == pytest.approx(2.5)
    assert orch.config.osd_interval_s == pytest.approx(2.5)

    assert orch.apply_command(SetBackendEnabled("rgb", True)) is True
    assert orch.config.enable_rgb is True

    assert orch.apply_command(SetOpenRgbSettings(r"C:\OpenRGB\OpenRGB.exe", True)) is True
    assert orch.config.openrgb_path == r"C:\OpenRGB\OpenRGB.exe"
    assert orch.config.openrgb_auto_launch is True

    assert orch.apply_command(SetUiSettings(True, True, True)) is True
    assert orch.config.start_minimized is True
    assert orch.config.enable_tray is True
    assert orch.config.autostart_enabled is True

    assert orch.apply_command(SaveConfig()) is True
    assert cfg_file.is_file()
    reloaded = load_config(cfg_file, strict=True)
    assert reloaded.rgb_static_color == (10, 20, 30)
    assert reloaded.openrgb_auto_launch is True

    assert orch.apply_command(ResetConfig()) is True
    assert orch.config == HwPanelConfig()


# ---------------------------------------------------------------------------
# 8. Invariante arquitetural: painéis de UI nunca importam backends nem usam print()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel_path",
    [
        "ui/panels/rgb.py",
        "ui/panels/osd.py",
        "ui/panels/settings.py",
    ],
)
def test_ui_panels_never_import_backends_or_call_print(rel_path: str) -> None:
    source = (PROJECT_ROOT / rel_path).read_text(encoding="utf-8")
    tree = ast.parse(source, filename=rel_path)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("backends"), f"Import proibido: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith("backends"), f"Import proibido: {mod}"
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id != "print", f"Uso proibido de print() em {rel_path}"
