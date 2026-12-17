"""Testes do Agente I: perfis, atalhos globais (RegisterHotKey) e system tray."""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any

import pytest

from core.commands import (
    RgbOff,
    SaveConfig,
    SaveProfile,
    SetGradientRange,
    SetOsdEnabled,
    SetOsdMetrics,
    SetProfile,
    SetRgbColor,
    SetRgbMode,
    ToggleOsd,
)
from core.config import HwPanelConfig
from core.hotkeys import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    MOD_WIN,
    WM_HOTKEY,
    HotkeyManager,
    parse_hotkey,
)
from core.models import BackendHealth, BackendStatus
from core.profiles import (
    get_profile,
    handle_experience_command,
    list_profiles,
    profile_to_commands,
    snapshot_to_profile,
    validate_profile,
)
from core.state import StateStore
from ui.tray import (
    HEALTH_COLORS,
    TrayController,
    compute_overall_health,
    create_tray_image,
)

# ---------------------------------------------------------------------------
# 1. Testes de parse_hotkey
# ---------------------------------------------------------------------------


class TestParseHotkey:
    """Valida o parser puro de combinações de atalho para Win32 RegisterHotKey."""

    @pytest.mark.parametrize(
        ("combo", "expected_mods", "expected_vk"),
        [
            ("Ctrl+Alt+O", MOD_CONTROL | MOD_ALT, ord("O")),
            ("ctrl+shift+f9", MOD_CONTROL | MOD_SHIFT, 0x78),
            ("Win+Alt+1", MOD_WIN | MOD_ALT, ord("1")),
            ("Shift+Space", MOD_SHIFT, 0x20),
            (" Ctrl + Alt + C ", MOD_CONTROL | MOD_ALT, ord("C")),
            ("Control+Alt+PageUp", MOD_CONTROL | MOD_ALT, 0x21),
            ("Super+Shift+Numpad5", MOD_WIN | MOD_SHIFT, 0x65),
        ],
    )
    def test_parse_valid_combos(self, combo: str, expected_mods: int, expected_vk: int) -> None:
        mods, vk = parse_hotkey(combo)
        assert mods == expected_mods
        assert vk == expected_vk

    @pytest.mark.parametrize(
        "combo",
        [
            "",
            "   ",
            "O",
            "F12",
            "Ctrl+Alt",
            "Ctrl+",
            "+O",
            "Ctrl++O",
            "Ctrl+Ctrl+O",
            "Ctrl+O+P",
            "Ctrl+TeclaInexistente",
        ],
    )
    def test_parse_invalid_combos_raise_value_error(self, combo: str) -> None:
        with pytest.raises(ValueError):
            parse_hotkey(combo)

    @pytest.mark.parametrize(
        "reserved",
        [
            "Alt+F4",
            "alt+f4",
            "Ctrl+Alt+Del",
            "Ctrl+Alt+Delete",
            "Win+L",
            "Ctrl+Shift+Esc",
            "Ctrl+Shift+Escape",
            "Alt+Tab",
        ],
    )
    def test_parse_reserved_combos_rejected(self, reserved: str) -> None:
        with pytest.raises(ValueError, match="reservada"):
            parse_hotkey(reserved)


# ---------------------------------------------------------------------------
# 2. Testes de core/profiles.py
# ---------------------------------------------------------------------------


class TestProfiles:
    """Valida listagem, validação defensiva, conversão em comandos e handlers."""

    def test_list_and_get_profiles(self) -> None:
        cfg = HwPanelConfig()
        names = list_profiles(cfg)
        assert "Desktop" in names
        assert "Jogo" in names

        desktop = get_profile(cfg, "Desktop")
        assert desktop is not None
        assert desktop["rgb_mode"] == "static"
        # Modificar a cópia não altera o config original
        desktop["rgb_mode"] = "off"
        assert cfg.profiles["Desktop"]["rgb_mode"] == "static"

        assert get_profile(cfg, "Inexistente") is None
        assert get_profile(cfg, "") is None

    def test_validate_default_profiles(self) -> None:
        cfg = HwPanelConfig()
        for name, data in cfg.profiles.items():
            ok, reason = validate_profile(data)
            assert ok is True, f"Perfil padrão '{name}' deveria ser válido: {reason}"
            assert reason == ""

    @pytest.mark.parametrize(
        "bad_profile",
        [
            {},
            {"unknown_field": 123},
            {"rgb_mode": "rainbow"},
            {"rgb_color": [256, 0, 0]},
            {"rgb_color": [-1, 0, 0]},
            {"rgb_color": [True, 0, 0]},
            {"rgb_color": [0, 128]},
            {"gradient": [85, 40]},
            {"gradient": [50, 50]},
            {"gradient": [-5, 80]},
            {"gradient": [40, 130]},
            {"gradient": [True, 80]},
            {"osd_enabled": "sim"},
            {"osd_metrics": ["cpu_temp", "metrica_invalida"]},
            {"osd_metrics": "cpu_temp"},
        ],
    )
    def test_validate_invalid_profile_logs_warning_without_raising(
        self,
        bad_profile: dict[str, Any],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="hwpanel.core.profiles"):
            ok, reason = validate_profile(bad_profile)
        assert ok is False
        assert reason != ""
        assert any("Perfil rejeitado" in rec.message for rec in caplog.records)

    def test_validate_non_mapping_rejected(self) -> None:
        ok, reason = validate_profile("invalido")  # type: ignore[arg-type]
        assert ok is False
        assert "mapeamento" in reason

    def test_profile_to_commands_desktop_and_jogo(self) -> None:
        cfg = HwPanelConfig()

        cmds_desktop = profile_to_commands(cfg.profiles["Desktop"])
        assert SetOsdEnabled(enabled=False) in cmds_desktop
        assert SetOsdMetrics(metrics=()) in cmds_desktop
        assert any(getattr(c, "target", None) == "gpu" for c in cmds_desktop)
        assert any(getattr(c, "target", None) == "ram" for c in cmds_desktop)

        cmds_jogo = profile_to_commands(cfg.profiles["Jogo"])
        assert SetOsdEnabled(enabled=True) in cmds_jogo
        assert SetOsdMetrics(metrics=("cpu_temp", "gpu_temp", "gpu_load")) in cmds_jogo
        assert any(getattr(c, "mode", None) == "temp_gradient" for c in cmds_jogo)

        # Perfil inválido retorna lista vazia sem exceção
        assert profile_to_commands({"rgb_mode": "invalido"}) == []

    def test_snapshot_to_profile_roundtrip_valid(self) -> None:
        cfg = HwPanelConfig(
            rgb_mode="static",
            rgb_static_color=(12, 34, 56),
            rgb_temp_min=35.0,
            rgb_temp_max=80.0,
            enable_osd=True,
            osd_show_cpu_temp=True,
            osd_show_cpu_load=False,
            osd_show_gpu_temp=True,
            osd_show_gpu_hotspot=False,
            osd_show_gpu_load=False,
            osd_show_ram=False,
        )
        snap = snapshot_to_profile(cfg)
        ok, reason = validate_profile(snap)
        assert ok is True, reason
        assert snap["rgb_mode"] == "static"
        assert snap["rgb_color"] == [12, 34, 56]
        assert snap["gradient"] == [35.0, 80.0]
        assert snap["osd_enabled"] is True
        assert snap["osd_metrics"] == ["cpu_temp", "gpu_temp"]

    def test_handle_experience_commands(self) -> None:
        cfg = HwPanelConfig(enable_osd=True, rgb_mode="temp_gradient")
        emitted: list[Any] = []

        # ToggleOsd
        ok, new_cfg = handle_experience_command(ToggleOsd(), cfg, emitted.append)
        assert ok is True
        assert new_cfg is not None
        assert new_cfg.enable_osd is False
        assert emitted == [SetOsdEnabled(enabled=False)]

        # RgbOff
        emitted.clear()
        ok, new_cfg2 = handle_experience_command(RgbOff(), cfg, emitted.append)
        assert ok is True
        assert new_cfg2 is not None
        assert new_cfg2.rgb_mode == "off"
        assert emitted == [SetRgbMode(mode="off")]

        # SetProfile válido
        emitted.clear()
        ok, new_cfg3 = handle_experience_command(SetProfile(name="Jogo"), cfg, emitted.append)
        assert ok is True
        assert new_cfg3 is not None
        assert new_cfg3.active_profile == "Jogo"
        assert any(getattr(c, "mode", None) == "temp_gradient" for c in emitted)
        assert any(getattr(c, "t_min", None) == 40.0 and getattr(c, "t_max", None) == 85.0 for c in emitted)
        assert SetOsdEnabled(enabled=True) in emitted

        # SetProfile inexistente
        emitted.clear()
        ok, new_cfg4 = handle_experience_command(SetProfile(name="NaoExiste"), cfg, emitted.append)
        assert ok is False
        assert new_cfg4 is None
        assert emitted == []

        # SaveProfile válido
        emitted.clear()
        ok, new_cfg5 = handle_experience_command(SaveProfile(name="Trabalho"), cfg, emitted.append)
        assert ok is True
        assert new_cfg5 is not None
        assert new_cfg5.active_profile == "Trabalho"
        assert "Trabalho" in new_cfg5.profiles
        assert emitted == [SaveConfig()]

        # SaveProfile vazio
        emitted.clear()
        ok, new_cfg6 = handle_experience_command(SaveProfile(name="   "), cfg, emitted.append)
        assert ok is False
        assert new_cfg6 is None
        assert emitted == []

        # Comando não tratado
        ok, new_cfg7 = handle_experience_command(SaveConfig(), cfg, emitted.append)
        assert ok is False
        assert new_cfg7 is None


# ---------------------------------------------------------------------------
# 3. Testes de ui/tray.py
# ---------------------------------------------------------------------------


class TestTray:
    """Valida ícone de health, menu de comandos via StateStore e shutdown limpo."""

    def test_compute_overall_health_levels(self) -> None:
        assert compute_overall_health(None) == "warn"
        assert compute_overall_health({}) == "warn"

        all_ok = {
            "sensors": BackendHealth(BackendStatus.OK),
            "rgb": BackendHealth(BackendStatus.OK),
            "osd": BackendHealth(BackendStatus.OK),
        }
        assert compute_overall_health(all_ok) == "ok"

        degraded = {
            "sensors": BackendHealth(BackendStatus.OK),
            "rgb": BackendHealth(BackendStatus.DISCONNECTED),
            "osd": BackendHealth(BackendStatus.OK),
        }
        assert compute_overall_health(degraded) == "warn"

        with_error = {
            "sensors": BackendHealth(BackendStatus.OK),
            "rgb": BackendHealth(BackendStatus.DISCONNECTED),
            "osd": BackendHealth(BackendStatus.ERROR, "falha"),
        }
        assert compute_overall_health(with_error) == "error"

    def test_create_tray_image_distinct_health_colors(self) -> None:
        img_ok = create_tray_image(64, health="ok")
        img_warn = create_tray_image(64, health="warn")
        img_err = create_tray_image(64, health="error")

        for img, expected_color in (
            (img_ok, HEALTH_COLORS["ok"]),
            (img_warn, HEALTH_COLORS["warn"]),
            (img_err, HEALTH_COLORS["error"]),
        ):
            assert img.size == (64, 64)
            assert img.mode == "RGBA"
            # O pixel central do indicador circular no canto superior direito tem a cor de health
            pad = max(4, 64 // 10)
            dot_r = max(4, 64 // 7)
            dot_cx = 64 - pad - dot_r + 1
            dot_cy = pad + dot_r - 1
            assert img.getpixel((dot_cx, dot_cy)) == expected_color

        assert img_ok.tobytes() != img_warn.tobytes()
        assert img_warn.tobytes() != img_err.tobytes()

    def test_tray_controller_legacy_signature_and_disabled(self) -> None:
        ctrl = TrayController(on_open=lambda: None, on_exit=lambda: None, enabled=False)
        assert ctrl.enabled is False
        assert ctrl.start() is False
        assert ctrl.is_running is False
        ctrl.stop()  # idempotente

    def test_tray_controller_menu_actions_enqueue_commands(self) -> None:
        store = StateStore()
        store.set_config(HwPanelConfig(enable_osd=True, active_profile="Desktop"))
        compact_calls: list[bool] = []
        notifs: list[tuple[str, str]] = []

        ctrl = TrayController(
            on_open=lambda: None,
            on_exit=lambda: None,
            enabled=False,
            title="HwPanel",
            store=store,
            on_toggle_compact=lambda: compact_calls.append(True),
            notify_on_osd_toggle=True,
        )

        # Mock de ícone ativo apenas para validar notify() e stop()
        class _FakeIcon:
            def __init__(self) -> None:
                self.visible = True
                self.stopped = False
                self.icon: Any = None
                self.menu_updated = False

            def notify(self, message: str, title: str) -> None:
                notifs.append((title, message))

            def update_menu(self) -> None:
                self.menu_updated = True

            def stop(self) -> None:
                self.stopped = True

        fake_icon = _FakeIcon()
        ctrl._icon = fake_icon
        ctrl._running = True

        assert ctrl._is_osd_enabled() is True
        assert ctrl._is_profile_active("Desktop")() is True
        assert ctrl._is_profile_active("Jogo")() is False

        ctrl._handle_toggle_osd()
        ctrl._handle_select_profile("Jogo")()
        ctrl._handle_rgb_off()
        ctrl._handle_toggle_compact()

        cmds = [
            store.command_queue.get_nowait(),
            store.command_queue.get_nowait(),
            store.command_queue.get_nowait(),
        ]
        assert cmds == [ToggleOsd(), SetProfile(name="Jogo"), RgbOff()]
        assert compact_calls == [True]
        assert notifs == [("HwPanel", "OSD desativado")]

        # Atualização de health altera o ícone
        store.set_health("sensors", BackendHealth(BackendStatus.ERROR, "falha"))
        level = ctrl.refresh()
        assert level == "error"
        assert ctrl.current_health == "error"
        assert fake_icon.icon is not None
        assert fake_icon.menu_updated is True

        # Stop limpa visibilidade e encerra sem ícone fantasma
        ctrl.stop()
        assert fake_icon.visible is False
        assert fake_icon.stopped is True
        assert ctrl.is_running is False
        ctrl.stop()  # idempotente


# ---------------------------------------------------------------------------
# 4. Testes de core/hotkeys.py (HotkeyManager com Win32 API mockada)
# ---------------------------------------------------------------------------


class _FakeWin32HotkeyApi:
    """Mock determinístico da Win32 API de hotkeys para testar sem OS hooks."""

    def __init__(self, *, conflict_combos: set[tuple[int, int]] | None = None) -> None:
        self.conflict_combos: set[tuple[int, int]] = set(conflict_combos or set())
        self.registered: dict[int, tuple[int, int]] = {}
        self.unregistered: list[int] = []
        self.quit_calls: list[int] = []
        self._msg_queue: queue.Queue[tuple[int, int, int] | None] = queue.Queue()
        self._lock = threading.Lock()

    def ensure_message_queue(self) -> None:
        return None

    def get_current_thread_id(self) -> int:
        return threading.get_ident()

    def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        with self._lock:
            if (modifiers, vk) in self.conflict_combos:
                return False
            self.registered[hotkey_id] = (modifiers, vk)
            return True

    def unregister_hotkey(self, hotkey_id: int) -> bool:
        with self._lock:
            self.registered.pop(hotkey_id, None)
            self.unregistered.append(hotkey_id)
            return True

    def get_message(self) -> tuple[int, int, int] | None:
        return self._msg_queue.get()

    def post_quit(self, thread_id: int) -> bool:
        self.quit_calls.append(thread_id)
        self._msg_queue.put(None)
        return True

    def emit_hotkey(self, hotkey_id: int) -> None:
        self._msg_queue.put((WM_HOTKEY, hotkey_id, 0))


class TestHotkeyManager:
    """Valida registro, disparo, conflito, reload e desregistro limpo no stop()."""

    def test_register_dispatch_and_clean_stop(self) -> None:
        api = _FakeWin32HotkeyApi()
        mgr = HotkeyManager(win32_api=api)

        triggered = threading.Event()
        calls: list[str] = []

        def _on_osd() -> None:
            calls.append("toggle_osd")
            triggered.set()

        conflicts = mgr.register_all(
            {"toggle_osd": "Ctrl+Alt+O", "rgb_off": ""},
            {"toggle_osd": _on_osd, "rgb_off": lambda: None},
        )
        assert conflicts == {}
        assert mgr.is_running is True
        assert mgr.registered_actions == {"toggle_osd": "Ctrl+Alt+O"}
        assert len(api.registered) == 1

        hk_id = next(iter(api.registered.keys()))
        api.emit_hotkey(hk_id)
        assert triggered.wait(timeout=2.0) is True
        assert calls == ["toggle_osd"]

        mgr.stop()
        assert mgr.is_running is False
        assert api.registered == {}
        assert hk_id in api.unregistered
        assert len(api.quit_calls) == 1

        # stop() idempotente
        mgr.stop()
        assert len(api.quit_calls) == 1

    def test_conflicts_external_internal_and_invalid_without_raising(self) -> None:
        busy_combo = parse_hotkey("Ctrl+Alt+O")
        api = _FakeWin32HotkeyApi(conflict_combos={busy_combo})
        mgr = HotkeyManager(win32_api=api)

        conflicts = mgr.register_all(
            {
                "toggle_osd": "Ctrl+Alt+O",  # conflito externo (Win32 retorna False)
                "toggle_compact": "Ctrl+Alt+C",  # válido
                "dup_action": "Ctrl+Alt+C",  # conflito interno
                "bad_combo": "Alt+F4",  # reservado
            },
            {
                "toggle_osd": lambda: None,
                "toggle_compact": lambda: None,
                "dup_action": lambda: None,
                "bad_combo": lambda: None,
            },
        )

        assert "toggle_osd" in conflicts
        assert "dup_action" in conflicts
        assert "bad_combo" in conflicts
        assert "toggle_compact" not in conflicts
        assert mgr.registered_actions == {"toggle_compact": "Ctrl+Alt+C"}

        mgr.stop()
        assert api.registered == {}

    def test_reload_unregisters_old_and_registers_new(self) -> None:
        api = _FakeWin32HotkeyApi()
        mgr = HotkeyManager(win32_api=api)

        conflicts1 = mgr.register_all(
            {"toggle_osd": "Ctrl+Alt+O"},
            {"toggle_osd": lambda: None},
        )
        assert conflicts1 == {}
        old_ids = list(api.registered.keys())
        assert len(old_ids) == 1

        conflicts2 = mgr.reload(
            {"toggle_osd": "Ctrl+Shift+O", "toggle_compact": "Ctrl+Alt+C"},
            {"toggle_osd": lambda: None, "toggle_compact": lambda: None},
        )
        assert conflicts2 == {}
        assert old_ids[0] in api.unregistered
        assert mgr.registered_actions == {
            "toggle_osd": "Ctrl+Shift+O",
            "toggle_compact": "Ctrl+Alt+C",
        }
        assert len(api.registered) == 2

        mgr.stop()
        # Aguarda brevemente apenas por segurança e confirma desregistro total
        deadline = time.monotonic() + 1.0
        while api.registered and time.monotonic() < deadline:
            time.sleep(0.01)
        assert api.registered == {}
