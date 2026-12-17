"""Testes de QA, resiliência e regressão da Fase 7 (Agente L)."""

from __future__ import annotations

import dataclasses
import importlib
import json
import logging
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

import app as hwpanel_app
from core.commands import (
    VALID_TEMP_UNITS,
    RgbOff,
    SaveProfile,
    SetProfile,
    SetTempUnit,
    ToggleOsd,
)
from core.config import (
    HwPanelConfig,
    default_compact,
    default_hotkeys,
    default_profiles,
    load_user_config,
    save_config,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]


# ---------------------------------------------------------------------------
# 1. Resiliência da configuração da Fase 7 (fallback silencioso com WARNING)
# ---------------------------------------------------------------------------


def test_phase7_invalid_theme_falls_back_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Tema inválido ('neon') cai para 'system' emitindo WARNING sem levantar exceção."""
    with caplog.at_level(logging.WARNING, logger="core.config"):
        cfg = HwPanelConfig.from_dict({"theme": "neon"})

    assert cfg.theme == "system"
    assert any("Tema inválido" in rec.message for rec in caplog.records)


def test_phase7_invalid_temp_unit_falls_back_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unidade de temperatura inválida ('K') cai para 'C' emitindo WARNING."""
    with caplog.at_level(logging.WARNING, logger="core.config"):
        cfg = HwPanelConfig.from_dict({"temp_unit": "K"})

    assert cfg.temp_unit == "C"
    assert any("Unidade inválida" in rec.message for rec in caplog.records)


def test_phase7_invalid_hotkeys_falls_back_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Hotkeys não-dicionário ('invalido') cai para default_hotkeys() com WARNING."""
    with caplog.at_level(logging.WARNING, logger="core.config"):
        cfg = HwPanelConfig.from_dict({"hotkeys": "invalido"})

    assert cfg.hotkeys == default_hotkeys()
    assert any("hotkeys inválido" in rec.message for rec in caplog.records)


def test_phase7_partial_invalid_hotkeys_preserves_valid_entries(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Entrada individual inválida em hotkeys é ignorada com WARNING sem perder as válidas."""
    with caplog.at_level(logging.WARNING, logger="core.config"):
        cfg = HwPanelConfig.from_dict({"hotkeys": {"toggle_osd": 123, "rgb_off": "Ctrl+Alt+R"}})

    assert cfg.hotkeys["toggle_osd"] == default_hotkeys()["toggle_osd"]
    assert cfg.hotkeys["rgb_off"] == "Ctrl+Alt+R"
    assert any("Entrada de hotkey inválida" in rec.message for rec in caplog.records)


def test_phase7_invalid_active_profile_and_empty_profiles_fall_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """active_profile='Inexistente' e profiles={} caem para os padrões com WARNING."""
    with caplog.at_level(logging.WARNING, logger="core.config"):
        cfg = HwPanelConfig.from_dict({"active_profile": "Inexistente", "profiles": {}})

    assert cfg.profiles == default_profiles()
    assert cfg.active_profile == "Desktop"
    assert any("profiles inválido" in rec.message for rec in caplog.records)
    assert any("active_profile inválido" in rec.message for rec in caplog.records)


def test_phase7_invalid_compact_fields_fall_back_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Opacidade 99.0 e tipos inválidos em compact caem para defaults seguros com WARNING."""
    with caplog.at_level(logging.WARNING, logger="core.config"):
        cfg = HwPanelConfig.from_dict(
            {
                "compact": {
                    "opacity": 99.0,
                    "enabled": "sim",
                    "always_on_top": 1,
                    "click_through": "nao",
                    "x": "esquerda",
                    "y": True,
                    "metrics": 42,
                }
            }
        )

    assert cfg.compact == default_compact()
    assert cfg.compact["opacity"] == pytest.approx(0.9)
    warning_msgs = [rec.message for rec in caplog.records]
    assert any("compact.opacity inválido" in m for m in warning_msgs)
    assert any("compact.enabled inválido" in m for m in warning_msgs)
    assert any("compact.metrics inválido" in m for m in warning_msgs)


def test_phase7_all_invalid_fields_together_via_load_user_config(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Arquivo JSON com múltiplos valores inválidos da Fase 7 carrega com fallback seguro."""
    cfg_file = tmp_path / "config.json"
    payload: dict[str, Any] = {
        "theme": "neon",
        "temp_unit": "K",
        "tray_enabled": "sim",
        "first_run_done": "talvez",
        "hotkeys": "invalido",
        "active_profile": "Inexistente",
        "profiles": {},
        "compact": {"opacity": 99.0},
    }
    cfg_file.write_text(json.dumps(payload), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="core.config"):
        cfg, warning = load_user_config(cfg_file)

    assert warning is None
    assert cfg.theme == "system"
    assert cfg.temp_unit == "C"
    assert cfg.tray_enabled is True
    assert cfg.first_run_done is False
    assert cfg.hotkeys == default_hotkeys()
    assert cfg.profiles == default_profiles()
    assert cfg.active_profile == "Desktop"
    assert cfg.compact["opacity"] == pytest.approx(0.9)
    assert len(caplog.records) >= 6


def test_phase7_config_roundtrip_preserves_valid_values(tmp_path: Path) -> None:
    """Salvar e recarregar configuração válida da Fase 7 preserva todos os novos campos."""
    cfg_path = tmp_path / "config.json"
    original = HwPanelConfig(
        theme="dark",
        temp_unit="F",
        tray_enabled=True,
        first_run_done=True,
        hotkeys={
            "toggle_osd": "Ctrl+Alt+F9",
            "rgb_off": "Ctrl+Alt+F10",
            "toggle_compact": "Ctrl+Alt+F11",
        },
        active_profile="Jogo",
        compact={
            "enabled": True,
            "x": 120,
            "y": 80,
            "opacity": 0.75,
            "always_on_top": True,
            "click_through": True,
            "metrics": ["cpu_temp", "gpu_temp"],
        },
    )

    save_config(original, cfg_path)
    loaded, warning = load_user_config(cfg_path)

    assert warning is None
    assert loaded.theme == "dark"
    assert loaded.temp_unit == "F"
    assert loaded.first_run_done is True
    assert loaded.active_profile == "Jogo"
    assert loaded.hotkeys["toggle_osd"] == "Ctrl+Alt+F9"
    assert loaded.compact["opacity"] == pytest.approx(0.75)
    assert loaded.compact["click_through"] is True
    assert loaded.compact["x"] == 120
    assert loaded.compact["y"] == 80


# ---------------------------------------------------------------------------
# 2. Contrato de comandos da Fase 7 (core/commands.py)
# ---------------------------------------------------------------------------


def test_phase7_commands_contract_frozen_dataclasses() -> None:
    """Novos comandos da Fase 7 são dataclasses imutáveis com assinatura esperada."""
    cmds = [
        ToggleOsd(),
        SetProfile(name="Jogo"),
        SaveProfile(name="Silencioso"),
        RgbOff(),
        SetTempUnit(unit="F"),
    ]
    assert VALID_TEMP_UNITS == ("C", "F")
    for cmd in cmds:
        assert dataclasses.is_dataclass(cmd)
        with pytest.raises(dataclasses.FrozenInstanceError):
            if hasattr(cmd, "name"):
                cmd.name = "Outro"  # type: ignore[misc]
            elif hasattr(cmd, "unit"):
                cmd.unit = "C"  # type: ignore[misc]
            else:
                cmd.extra = 1  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# 3. Regressão: modo headless (--headless --use-fakes --duration 0.4)
# ---------------------------------------------------------------------------


def test_headless_fakes_subprocess_exits_cleanly() -> None:
    """app.py --headless --use-fakes --duration 0.4 retorna 0 sem Traceback nem travamento."""
    proc = subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "app.py"),
            "--headless",
            "--use-fakes",
            "--duration",
            "0.4",
        ],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )

    assert (
        proc.returncode == 0
    ), f"app.py retornou {proc.returncode}.\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "Traceback (most recent call last)" not in proc.stdout
    assert "Traceback (most recent call last)" not in proc.stderr


def test_headless_fakes_in_process_leaves_no_dangling_threads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Execução headless com fakes encerra com código 0 sem deixar threads presas."""
    monkeypatch.setattr(hwpanel_app, "get_logs_dir", lambda: tmp_path / "logs")
    before_threads = {t.ident for t in threading.enumerate() if t.is_alive()}

    exit_code = hwpanel_app.main(
        ["--headless", "--use-fakes", "--duration", "0.4", "--log-level", "WARNING"]
    )

    after_threads = {
        t.name
        for t in threading.enumerate()
        if t.is_alive() and t.ident not in before_threads and not t.daemon
    }
    assert exit_code == 0
    assert after_threads == set(), f"Threads não-daemon presas após encerramento: {after_threads}"


# ---------------------------------------------------------------------------
# 4. Hooks de integração pós-Sync 1/2 (skip limpo até os módulos existirem)
# ---------------------------------------------------------------------------


def _import_optional(module_name: str) -> Any:
    """Importa módulo opcional da Fase 7 ou faz pytest.skip limpo antes do Sync 1/2."""
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError:
        pytest.skip(f"Módulo '{module_name}' ainda não integrado (aguardando Sync 1/2).")


def test_post_sync_units_conversion_contract() -> None:
    """Valida core.units (conversão °C -> °F e tratamento de None) quando integrado."""
    units = _import_optional("core.units")

    if hasattr(units, "c_to_f"):
        assert units.c_to_f(0.0) == pytest.approx(32.0)
        assert units.c_to_f(100.0) == pytest.approx(212.0)
    if hasattr(units, "format_temp"):
        formatted_c = units.format_temp(50.0, "C")
        formatted_f = units.format_temp(50.0, "F")
        assert "50" in formatted_c
        assert "122" in formatted_f
        formatted_none = units.format_temp(None, "C")
        assert isinstance(formatted_none, str) and formatted_none.strip() != ""
        assert "None" not in formatted_none


def test_post_sync_profiles_module_resilience() -> None:
    """Valida core.profiles (listagem e proteção contra perfil inexistente) quando integrado."""
    profiles_mod = _import_optional("core.profiles")
    cfg = HwPanelConfig()

    if hasattr(profiles_mod, "apply_profile"):
        # Perfil válido não deve falhar; perfil inexistente deve ser rejeitado de forma limpa
        result_ok = profiles_mod.apply_profile(cfg, "Jogo")
        assert result_ok is not None
        try:
            result_bad = profiles_mod.apply_profile(cfg, "PerfilQueNaoExiste")
            assert result_bad is None or result_bad == cfg or result_bad is False
        except (KeyError, ValueError):
            pass


def test_post_sync_hotkeys_parser_resilience() -> None:
    """Valida core.hotkeys (parsing de atalhos válidos e inválidos) quando integrado."""
    hotkeys_mod = _import_optional("core.hotkeys")

    if hasattr(hotkeys_mod, "parse_hotkey"):
        parsed = hotkeys_mod.parse_hotkey("Ctrl+Alt+O")
        assert parsed is not None
        try:
            invalid = hotkeys_mod.parse_hotkey("TeclaInvalida+++???")
            assert invalid is None or invalid is False
        except ValueError:
            pass


def test_post_sync_prereqs_module_does_not_crash() -> None:
    """Valida core.prereqs (verificação defensiva de pré-requisitos) quando integrado."""
    prereqs_mod = _import_optional("core.prereqs")

    for fn_name in ("check_all", "run_prereq_checks", "detect_rgb_conflicts"):
        fn = getattr(prereqs_mod, fn_name, None)
        if callable(fn):
            result = fn()
            assert result is not None
            break
