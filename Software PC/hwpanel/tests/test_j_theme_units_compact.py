"""Testes automatizados do Agente J: unidades, tema claro/escuro e overlay compacto."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from core.commands import SetTempUnit
from core.models import BackendStatus, Snapshot
from core.state import StateStore
from core.units import (
    PLACEHOLDER,
    c_to_f,
    convert_threshold,
    f_to_c,
    format_temp,
    normalize_temp_unit,
)
from ui.compact_window import (
    GWL_EXSTYLE,
    WS_EX_LAYERED,
    WS_EX_TRANSPARENT,
    MonitorRect,
    clamp_opacity,
    format_compact_metric,
    set_click_through,
    validate_window_position,
)
from ui.prefs_widgets import (
    dispatch_unit_change,
    theme_label_to_mode,
    theme_mode_to_label,
    unit_code_to_label,
    unit_label_to_code,
)
from ui.theme import (
    COLORS,
    PALETTES,
    STATUS_COLORS,
    apply_theme,
    apply_unit,
    get_active_unit,
    get_palette,
    status_color,
)
from ui.theme import format_temp as theme_format_temp

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


# ---------------------------------------------------------------------------
# 1. Conversão e formatação de unidades (core/units.py)
# ---------------------------------------------------------------------------


def test_c_to_f_and_f_to_c() -> None:
    assert c_to_f(30.0) == pytest.approx(86.0)
    assert c_to_f(0.0) == pytest.approx(32.0)
    assert c_to_f(100.0) == pytest.approx(212.0)
    assert f_to_c(86.0) == pytest.approx(30.0)
    assert f_to_c(32.0) == pytest.approx(0.0)


def test_format_temp_none_invalid_and_units() -> None:
    assert format_temp(None) == PLACEHOLDER
    assert format_temp(float("nan")) == PLACEHOLDER
    assert format_temp(float("inf")) == PLACEHOLDER
    assert format_temp(float("-inf")) == PLACEHOLDER
    assert format_temp(True) == PLACEHOLDER  # type: ignore[arg-type]

    assert format_temp(30.0, "C") == "30.0 °C"
    assert format_temp(30.0, "F") == "86.0 °F"
    assert format_temp(30.0, "f", decimals=0) == "86 °F"
    assert format_temp(30.0, "C", decimals=0, ascii_only=True) == "30C"
    assert format_temp(30.0, "F", decimals=0, ascii_only=True) == "86F"
    assert format_temp(55.5, "C", decimals=1, ascii_only=True) == "55.5C"


def test_convert_threshold_and_normalize_unit() -> None:
    assert normalize_temp_unit("c") == "C"
    assert normalize_temp_unit("°F") == "F"
    assert normalize_temp_unit("invalid") == "C"
    assert normalize_temp_unit(None) == "C"

    assert convert_threshold(40.0, "C") == pytest.approx(40.0)
    assert convert_threshold(40.0, "F") == pytest.approx(104.0)
    assert convert_threshold(85.0, "F") == pytest.approx(185.0)


# ---------------------------------------------------------------------------
# 2. Paleta unificada dark/light e helpers de tema (ui/theme.py)
# ---------------------------------------------------------------------------


def test_palettes_have_identical_keys_and_valid_hex_colors() -> None:
    assert set(PALETTES["dark"].keys()) == set(PALETTES["light"].keys())
    for variant in ("dark", "light"):
        for key, value in PALETTES[variant].items():
            assert HEX_COLOR_RE.match(value), f"Cor inválida em PALETTES[{variant!r}][{key!r}]"


def test_apply_theme_updates_colors_in_place_and_resolves_system(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_colors_id = id(COLORS)
    try:
        resolved_light = apply_theme("light")
        assert resolved_light == "light"
        assert id(COLORS) == original_colors_id
        assert COLORS["bg_root"] == PALETTES["light"]["bg_root"]
        assert STATUS_COLORS[BackendStatus.OK] == PALETTES["light"]["status_ok"]
        assert status_color(BackendStatus.OK) == PALETTES["light"]["status_ok"]

        monkeypatch.setattr("ui.theme._detect_system_theme", lambda: "light")
        assert get_palette("system")["bg_root"] == PALETTES["light"]["bg_root"]

        monkeypatch.setattr("ui.theme._detect_system_theme", lambda: "dark")
        assert get_palette("system")["bg_root"] == PALETTES["dark"]["bg_root"]
    finally:
        # Restaura dark mode padrão para não afetar outros testes
        apply_theme("dark")


def test_apply_unit_and_theme_format_temp() -> None:
    try:
        assert apply_unit("F") == "F"
        assert get_active_unit() == "F"
        assert theme_format_temp(30.0) == "86.0 °F"
        assert theme_format_temp(30.0, "C") == "30.0 °C"
        assert theme_format_temp(None) == PLACEHOLDER
    finally:
        apply_unit("C")
        assert get_active_unit() == "C"


# ---------------------------------------------------------------------------
# 3. Helpers de preferências (ui/prefs_widgets.py)
# ---------------------------------------------------------------------------


def test_prefs_widgets_label_mappings_and_command_dispatch() -> None:
    assert theme_label_to_mode("Sistema") == "system"
    assert theme_label_to_mode("Claro") == "light"
    assert theme_label_to_mode("Escuro") == "dark"
    assert theme_mode_to_label("system") == "Sistema"
    assert theme_mode_to_label("light") == "Claro"
    assert theme_mode_to_label("dark") == "Escuro"

    assert unit_label_to_code("°C") == "C"
    assert unit_label_to_code("°F") == "F"
    assert unit_code_to_label("C") == "°C"
    assert unit_code_to_label("F") == "°F"

    store = StateStore()
    try:
        applied = dispatch_unit_change(store, "F")
        assert applied == "F"
        cmd = store.command_queue.get_nowait()
        assert cmd == SetTempUnit(unit="F")
    finally:
        apply_unit("C")


# ---------------------------------------------------------------------------
# 4. Overlay compacto: multi-monitor, click-through e métricas (ui/compact_window.py)
# ---------------------------------------------------------------------------


def test_validate_window_position_multi_monitor_and_disconnected_secondary() -> None:
    primary = MonitorRect(left=0, top=0, right=1920, bottom=1080, is_primary=True)
    secondary_right = MonitorRect(left=1920, top=0, right=3840, bottom=1080, is_primary=False)
    secondary_left = MonitorRect(left=-1920, top=0, right=0, bottom=1080, is_primary=False)

    # 1) Posição válida dentro do monitor principal -> preservada
    assert validate_window_position(100, 80, 240, 132, [primary]) == (100, 80)

    # 2) Posição válida no segundo monitor conectado -> preservada
    assert validate_window_position(2100, 120, 240, 132, [primary, secondary_right]) == (2100, 120)

    # 3) Segundo monitor desconectado (só resta o principal) -> reposiciona no principal!
    repositioned = validate_window_position(2100, 120, 240, 132, [primary])
    assert primary.left <= repositioned[0] <= primary.right - 240
    assert primary.top <= repositioned[1] <= primary.bottom - 132

    # 4) Monitor à esquerda conectado -> posição negativa preservada
    assert validate_window_position(-500, 100, 240, 132, [primary, secondary_left]) == (-500, 100)

    # 5) Monitor à esquerda desconectado -> reposiciona no principal
    repositioned_left = validate_window_position(-500, 100, 240, 132, [primary])
    assert primary.left <= repositioned_left[0] <= primary.right - 240
    assert primary.top <= repositioned_left[1] <= primary.bottom - 132

    # 6) Sem posição salva (None, None) -> posiciona com margem no monitor principal
    default_pos = validate_window_position(None, None, 240, 132, [primary])
    assert default_pos == (24, 24)

    # 7) Lista de monitores vazia -> fallback seguro
    assert validate_window_position(None, None, 240, 132, []) == (24, 24)


def test_set_click_through_with_win32_mock() -> None:
    mock_u32 = MagicMock()
    base_style = 0x00000100
    mock_u32.GetWindowLongW.return_value = base_style

    # Ativar click-through -> aplica WS_EX_LAYERED | WS_EX_TRANSPARENT
    assert set_click_through(12345, True, user32=mock_u32) is True
    mock_u32.GetWindowLongW.assert_called_with(12345, GWL_EXSTYLE)
    expected_on = base_style | WS_EX_LAYERED | WS_EX_TRANSPARENT
    mock_u32.SetWindowLongW.assert_called_with(12345, GWL_EXSTYLE, expected_on)

    # Desativar click-through -> remove WS_EX_TRANSPARENT mas preserva WS_EX_LAYERED
    mock_u32.GetWindowLongW.return_value = expected_on
    assert set_click_through(12345, False, user32=mock_u32) is True
    expected_off = expected_on & ~WS_EX_TRANSPARENT
    assert (expected_off & WS_EX_LAYERED) == WS_EX_LAYERED
    assert (expected_off & WS_EX_TRANSPARENT) == 0
    mock_u32.SetWindowLongW.assert_called_with(12345, GWL_EXSTYLE, expected_off)

    # HWND inválido -> retorna False sem chamar API
    assert set_click_through(0, True, user32=mock_u32) is False
    assert set_click_through(-1, True, user32=mock_u32) is False


def test_format_compact_metric_and_clamp_opacity() -> None:
    snap = Snapshot(
        ts=100.0,
        cpu_temp=50.0,
        cpu_load=33.4,
        cpu_power=65.2,
        gpu_temp=65.0,
        gpu_hotspot=78.0,
        gpu_load=91.7,
        gpu_clock=2500.0,
        gpu_power=140.5,
        ram_used_gb=14.2,
    )

    assert format_compact_metric(snap, "cpu_temp", "C") == ("CPU", "50.0 °C")
    assert format_compact_metric(snap, "cpu_temp", "F") == ("CPU", "122.0 °F")
    assert format_compact_metric(snap, "gpu_temp", "F") == ("GPU", "149.0 °F")
    assert format_compact_metric(snap, "gpu_load", "F") == ("GPU Load", "92%")
    assert format_compact_metric(snap, "ram_used_gb", "C") == ("RAM", "14.2 GB")
    assert format_compact_metric(None, "cpu_temp", "C") == ("CPU", PLACEHOLDER)

    assert clamp_opacity(0.05) == pytest.approx(0.2)
    assert clamp_opacity(1.5) == pytest.approx(1.0)
    assert clamp_opacity(0.85) == pytest.approx(0.85)


# ---------------------------------------------------------------------------
# 5. Regra de arquitetura: arquivos UI do Agente J nunca importam backends
# ---------------------------------------------------------------------------


def test_agent_j_ui_files_never_import_backends() -> None:
    project_root = Path(__file__).resolve().parents[1]
    owned_ui = [
        project_root / "ui" / "theme.py",
        project_root / "ui" / "prefs_widgets.py",
        project_root / "ui" / "compact_window.py",
    ]
    for path in owned_ui:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(
                        "backends"
                    ), f"{path.name} não pode importar {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("backends"), f"{path.name} não pode importar de {mod}"
