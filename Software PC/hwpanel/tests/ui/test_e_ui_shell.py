"""Testes automatizados do Agente E: tema, buffer histórico, tray, casca GUI e painéis."""

from __future__ import annotations

import ast
import logging
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from core.models import BackendStatus, Snapshot
from core.state import StateStore
from ui.app_window import (
    ERROR_ALREADY_EXISTS,
    PANEL_REGISTRY,
    SW_RESTORE,
    ErrorPlaceholderPanel,
    SingleInstanceMutex,
    execute_panel_refresh,
    instantiate_panel,
    load_panel_class,
    run_gui,
)
from ui.panel_base import Panel
from ui.panels.dashboard import DashboardPanel
from ui.panels.status import ANTICHEAT_NOTICE_TEXT, StatusPanel, format_admin_status
from ui.theme import (
    PLACEHOLDER,
    MetricHistoryBuffer,
    format_gb,
    format_mhz,
    format_percent,
    format_temp,
    format_timestamp,
    format_watts,
    normalize_ratio,
    status_color,
    status_label,
)
from ui.tray import TrayController, create_tray_image

# ---------------------------------------------------------------------------
# 1. Helpers puros de formatação e tema (ui/theme.py)
# ---------------------------------------------------------------------------


def test_format_temp_none_and_invalid_values() -> None:
    assert format_temp(None) == PLACEHOLDER
    assert format_temp(float("nan")) == PLACEHOLDER
    assert format_temp(float("inf")) == PLACEHOLDER
    assert format_temp(float("-inf")) == PLACEHOLDER
    assert format_temp(True) == PLACEHOLDER  # type: ignore[arg-type]


def test_format_temp_valid_values() -> None:
    assert format_temp(62.34) == "62.3 °C"
    assert format_temp(0.0) == "0.0 °C"
    assert format_temp(75.0, decimals=0) == "75 °C"


def test_other_formatters_none_and_valid() -> None:
    assert format_percent(None) == PLACEHOLDER
    assert format_percent(float("nan")) == PLACEHOLDER
    assert format_percent(47.6) == "48%"
    assert format_percent(47.6, decimals=1) == "47.6%"

    assert format_watts(None) == PLACEHOLDER
    assert format_watts(65.25) == "65.2 W"

    assert format_mhz(None) == PLACEHOLDER
    assert format_mhz(2650.4) == "2650 MHz"

    assert format_gb(None) == PLACEHOLDER
    assert format_gb(12.34) == "12.3 GB"

    assert format_timestamp(None) == PLACEHOLDER
    assert format_timestamp(0.0) == PLACEHOLDER
    assert format_timestamp(-10.0) == PLACEHOLDER
    ts_str = format_timestamp(1700000000.0)
    assert len(ts_str) == 8 and ts_str.count(":") == 2


def test_normalize_ratio_and_status_helpers() -> None:
    assert normalize_ratio(None, 0.0, 100.0) == 0.0
    assert normalize_ratio(float("nan"), 0.0, 100.0) == 0.0
    assert normalize_ratio(-5.0, 0.0, 100.0) == 0.0
    assert normalize_ratio(50.0, 0.0, 100.0) == pytest.approx(0.5)
    assert normalize_ratio(150.0, 0.0, 100.0) == 1.0
    assert normalize_ratio(50.0, 100.0, 100.0) == 0.0

    for status in BackendStatus:
        assert status_color(status).startswith("#")
        assert len(status_label(status)) > 0
    assert status_color(None).startswith("#")
    assert status_label(None) == "Indisponível"


# ---------------------------------------------------------------------------
# 2. MetricHistoryBuffer circular (ui/theme.py)
# ---------------------------------------------------------------------------


def test_metric_history_buffer_circular_and_sanitization() -> None:
    with pytest.raises(ValueError):
        MetricHistoryBuffer(max_points=0)
    with pytest.raises(ValueError):
        MetricHistoryBuffer(max_points=True)  # type: ignore[arg-type]

    buf = MetricHistoryBuffer(max_points=3)
    assert buf.max_points == 3
    assert len(buf) == 0

    buf.append(1.0, 40.0, 50.0)
    buf.append(2.0, float("nan"), 55.0)
    buf.append(3.0, 45.0, float("inf"))
    buf.append(4.0, 48.0, 60.0)  # descarta ts=1.0

    assert len(buf) == 3
    pts = buf.points()
    assert [p.ts for p in pts] == [2.0, 3.0, 4.0]
    assert buf.cpu_series() == [None, 45.0, 48.0]
    assert buf.gpu_series() == [55.0, None, 60.0]

    buf.clear()
    assert len(buf) == 0


def test_metric_history_buffer_append_snapshot_dedup() -> None:
    buf = MetricHistoryBuffer(max_points=10)
    snap1 = Snapshot(
        ts=100.0,
        cpu_temp=55.0,
        cpu_load=20.0,
        cpu_power=35.0,
        gpu_temp=60.0,
        gpu_hotspot=70.0,
        gpu_load=40.0,
        gpu_clock=2200.0,
        gpu_power=90.0,
        ram_used_gb=10.5,
    )
    snap2 = Snapshot(
        ts=101.0,
        cpu_temp=56.0,
        cpu_load=21.0,
        cpu_power=36.0,
        gpu_temp=61.0,
        gpu_hotspot=71.0,
        gpu_load=41.0,
        gpu_clock=2210.0,
        gpu_power=92.0,
        ram_used_gb=10.6,
    )

    assert buf.append_snapshot(None) is False
    assert buf.append_snapshot(snap1) is True
    assert buf.append_snapshot(snap1) is False  # duplicado ignorado
    assert buf.append_snapshot(snap2) is True
    assert len(buf) == 2
    assert buf.cpu_series() == [55.0, 56.0]


# ---------------------------------------------------------------------------
# 3. Painéis, registro dinâmico e fallback de erro (ui/app_window.py)
# ---------------------------------------------------------------------------


def test_panel_registry_contains_expected_entries() -> None:
    keys = [entry[0] for entry in PANEL_REGISTRY]
    assert keys == ["dashboard", "lighting", "osd", "status", "settings"]


def test_load_panel_class_valid_and_invalid() -> None:
    cls_dash, err_dash = load_panel_class("ui.panels.dashboard", "DashboardPanel")
    assert cls_dash is DashboardPanel
    assert err_dash is None

    cls_status, err_status = load_panel_class("ui.panels.status", "StatusPanel")
    assert cls_status is StatusPanel
    assert err_status is None

    cls_missing_mod, err_mod = load_panel_class("ui.panels.nao_existe_xyz", "FakePanel")
    assert cls_missing_mod is None
    assert err_mod is not None and "nao_existe_xyz" in err_mod

    cls_missing_attr, err_attr = load_panel_class("ui.panels.dashboard", "ClasseInexistente")
    assert cls_missing_attr is None
    assert err_attr is not None and "ClasseInexistente" in err_attr

    # Classe que existe mas não herda de Panel
    cls_wrong, err_wrong = load_panel_class("ui.theme", "MetricHistoryBuffer")
    assert cls_wrong is None
    assert err_wrong is not None and "subclasse" in err_wrong


def test_instantiate_panel_fallback_on_import_and_init_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = StateStore()
    created_placeholders: list[dict[str, Any]] = []

    class FakePlaceholder:
        def __init__(self, master: Any, st: StateStore, **kwargs: Any) -> None:
            created_placeholders.append({"master": master, "store": st, **kwargs})

    monkeypatch.setattr("ui.app_window.ErrorPlaceholderPanel", FakePlaceholder)

    # Caso 1: módulo inexistente -> retorna ErrorPlaceholderPanel
    res1 = instantiate_panel(
        master=None,
        store=store,
        panel_title="Inexistente",
        module_path="ui.panels.modulo_quebrado_xyz",
        class_name="BrokenPanel",
    )
    assert isinstance(res1, FakePlaceholder)
    assert created_placeholders[-1]["panel_title"] == "Inexistente"
    assert "modulo_quebrado_xyz" in created_placeholders[-1]["error_message"]

    # Caso 2: classe válida mas __init__ levanta exceção -> retorna ErrorPlaceholderPanel
    class CrashingPanel(Panel):
        def __init__(self, master: Any, st: StateStore, **kwargs: Any) -> None:
            raise RuntimeError("boom no init")

    monkeypatch.setattr(
        "ui.app_window.load_panel_class",
        lambda _m, _c: (CrashingPanel, None),
    )
    res2 = instantiate_panel(
        master=None,
        store=store,
        panel_title="Crashing",
        module_path="fake.mod",
        class_name="CrashingPanel",
    )
    assert isinstance(res2, FakePlaceholder)
    assert "boom no init" in created_placeholders[-1]["error_message"]


# ---------------------------------------------------------------------------
# 4. SingleInstanceMutex com mock Win32 (ui/app_window.py)
# ---------------------------------------------------------------------------


def test_single_instance_mutex_first_and_second_instance() -> None:
    # Primeira instância
    k32_first = MagicMock()
    k32_first.CreateMutexW.return_value = 0x1234
    k32_first.GetLastError.return_value = 0
    u32_first = MagicMock()

    mutex1 = SingleInstanceMutex("Local\\TestMutex", kernel32=k32_first, user32=u32_first)
    assert mutex1.acquire() is True
    assert mutex1.already_exists is False
    mutex1.release()
    k32_first.CloseHandle.assert_called_once_with(0x1234)

    # Segunda instância (ERROR_ALREADY_EXISTS = 183)
    k32_second = MagicMock()
    k32_second.CreateMutexW.return_value = 0x5678
    k32_second.GetLastError.return_value = ERROR_ALREADY_EXISTS
    u32_second = MagicMock()
    u32_second.FindWindowW.return_value = 0x9999

    mutex2 = SingleInstanceMutex("Local\\TestMutex", kernel32=k32_second, user32=u32_second)
    assert mutex2.acquire() is False
    assert mutex2.already_exists is True
    k32_second.CloseHandle.assert_called_once_with(0x5678)

    assert mutex2.bring_existing_to_front("HwPanel") is True
    u32_second.FindWindowW.assert_called_once_with(None, "HwPanel")
    u32_second.ShowWindow.assert_called_once_with(0x9999, SW_RESTORE)
    u32_second.SetForegroundWindow.assert_called_once_with(0x9999)


def test_run_gui_exits_early_on_second_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    orch = MagicMock()
    store = StateStore()

    fake_mutex = MagicMock()
    fake_mutex.acquire.return_value = False
    monkeypatch.setattr("ui.app_window.SingleInstanceMutex", lambda _name: fake_mutex)
    monkeypatch.setattr("ui.app_window.set_dpi_awareness", lambda: True)

    code = run_gui(orch, store)
    assert code == 0
    fake_mutex.bring_existing_to_front.assert_called_once_with("HwPanel")
    orch.start.assert_not_called()


# ---------------------------------------------------------------------------
# 5. Monitor de refresh >30 ms e isolamento de exceção (ui/app_window.py)
# ---------------------------------------------------------------------------


def test_execute_panel_refresh_fast_slow_and_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    test_logger = logging.getLogger("test.hwpanel.refresh")

    class DummyPanel:
        title = "Dashboard"

        def __init__(self, should_fail: bool = False) -> None:
            self.should_fail = should_fail
            self.calls = 0

        def refresh(self) -> None:
            self.calls += 1
            if self.should_fail:
                raise ValueError("erro simulado no refresh")

    # 1) Rápido (10 ms) -> sem WARNING
    times_fast = iter([10.000, 10.010])
    p_fast = DummyPanel()
    with caplog.at_level(logging.WARNING, logger=test_logger.name):
        elapsed = execute_panel_refresh(
            p_fast,
            warn_threshold_ms=30.0,
            clock=lambda: next(times_fast),
            log=test_logger,
        )
    assert elapsed == pytest.approx(10.0)
    assert p_fast.calls == 1
    assert not any(r.levelno == logging.WARNING for r in caplog.records)

    # 2) Lento (45 ms > 30 ms) -> gera WARNING
    caplog.clear()
    times_slow = iter([20.000, 20.045])
    p_slow = DummyPanel()
    with caplog.at_level(logging.WARNING, logger=test_logger.name):
        elapsed_slow = execute_panel_refresh(
            p_slow,
            warn_threshold_ms=30.0,
            clock=lambda: next(times_slow),
            log=test_logger,
        )
    assert elapsed_slow == pytest.approx(45.0)
    assert any(
        r.levelno == logging.WARNING and "Refresh lento" in r.getMessage() for r in caplog.records
    )

    # 3) Exceção em refresh() -> isolada, retorna None, não propaga
    caplog.clear()
    p_err = DummyPanel(should_fail=True)
    with caplog.at_level(logging.ERROR, logger=test_logger.name):
        res_err = execute_panel_refresh(p_err, log=test_logger)
    assert res_err is None
    assert any(r.levelno == logging.ERROR for r in caplog.records)


# ---------------------------------------------------------------------------
# 6. StatusPanel helpers, anti-cheat, tray e regra de arquitetura (sem backends)
# ---------------------------------------------------------------------------


def test_status_helpers_and_anticheat_notice() -> None:
    assert format_admin_status(True) == "Executando como Administrador: Sim"
    assert format_admin_status(False) == "Executando como Administrador: Não"
    assert format_admin_status(None) == f"Executando como Administrador: {PLACEHOLDER}"

    for ac in ("Vanguard", "EAC", "BattlEye", "Ricochet"):
        assert ac in ANTICHEAT_NOTICE_TEXT


def test_tray_image_and_silent_degradation(monkeypatch: pytest.MonkeyPatch) -> None:
    img = create_tray_image(64)
    assert img.size == (64, 64)
    assert img.mode == "RGBA"

    ctrl_disabled = TrayController(on_open=lambda: None, on_exit=lambda: None, enabled=False)
    assert ctrl_disabled.start() is False
    assert ctrl_disabled.is_running is False
    ctrl_disabled.stop()

    # Simula falha ao importar pystray -> degrada silenciosamente
    monkeypatch.setitem(sys.modules, "pystray", None)
    ctrl_fail = TrayController(on_open=lambda: None, on_exit=lambda: None, enabled=True)
    assert ctrl_fail.start() is False
    assert ctrl_fail.is_running is False


def test_ui_files_never_import_backends() -> None:
    ui_root = Path(__file__).resolve().parents[2] / "ui"
    owned_files = [
        ui_root / "theme.py",
        ui_root / "tray.py",
        ui_root / "app_window.py",
        ui_root / "panels" / "dashboard.py",
        ui_root / "panels" / "status.py",
    ]
    for path in owned_files:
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
    assert ErrorPlaceholderPanel.title == "Erro"
