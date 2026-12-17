"""Painel de configurações gerais, backends, OpenRGB, autostart e persistência."""

from __future__ import annotations

import logging
import math
import tkinter as tk
from collections.abc import Callable
from tkinter import filedialog
from typing import Any

import customtkinter as ctk

from core.commands import (
    ResetConfig,
    SaveConfig,
    SetBackendEnabled,
    SetLhmExtraHardware,
    SetOpenRgbSettings,
    SetPollInterval,
    SetUiSettings,
)
from core.paths import load_packaging_module
from core.state import StateStore
from ui.panel_base import Panel

logger = logging.getLogger(__name__)

MIN_POLL_INTERVAL_S = 0.1
MAX_POLL_INTERVAL_S = 60.0

SETTINGS_ANTICHEAT_NOTICE = (
    "Aviso anti-cheat: jogos com anti-cheat de kernel (Vanguard, EAC, BattlEye) "
    "podem conflitar com drivers Ring0 (LibreHardwareMonitor) ou overlays (RTSS). "
    "Desative os backends afetados ou feche o HwPanel ao jogar títulos incompatíveis."
)


def validate_poll_interval(raw: str) -> float:
    """Valida o intervalo de leitura em segundos (intervalo aceito: ``0.1..60.0``)."""
    if not isinstance(raw, str):
        raise ValueError("Informe o intervalo de leitura em segundos.")
    cleaned = raw.strip().replace(",", ".")
    if not cleaned:
        raise ValueError("Informe o intervalo de leitura em segundos (ex.: 1.0).")
    try:
        value = float(cleaned)
    except ValueError as exc:
        raise ValueError("Intervalo de leitura deve ser um número válido (ex.: 1.0).") from exc

    if not math.isfinite(value):
        raise ValueError("Intervalo de leitura deve ser um número finito.")
    if value <= 0.0:
        raise ValueError("Intervalo de leitura deve ser maior que zero.")
    if value < MIN_POLL_INTERVAL_S:
        raise ValueError(f"Intervalo mínimo permitido é {MIN_POLL_INTERVAL_S:.1f} s.")
    if value > MAX_POLL_INTERVAL_S:
        raise ValueError(f"Intervalo máximo permitido é {MAX_POLL_INTERVAL_S:.1f} s.")
    return value


def apply_autostart_preference(
    enabled: bool,
    loader: Callable[[str], Any] = load_packaging_module,
) -> tuple[bool, str]:
    """Tenta habilitar ou desabilitar a Tarefa Agendada elevada via ``packaging/autostart.py``."""
    try:
        autostart_mod = loader("autostart")
    except FileNotFoundError:
        msg = (
            "Preferência salva na fila; módulo de autostart (packaging/autostart.py) "
            "ainda não está disponível neste ambiente."
        )
        logger.info("%s", msg)
        return False, msg
    except Exception as exc:
        msg = f"Não foi possível carregar o módulo de autostart: {exc}"
        logger.warning("%s", msg)
        return False, msg

    fn_name = "enable_autostart" if enabled else "disable_autostart"
    action_fn = getattr(autostart_mod, fn_name, None)
    if not callable(action_fn):
        msg = f"Módulo de autostart não expõe '{fn_name}()'."
        logger.warning("%s", msg)
        return False, msg

    try:
        action_fn()
    except PermissionError as exc:
        msg = f"Privilégio de Administrador necessário para alterar autostart ({exc})."
        logger.warning("%s", msg)
        return False, msg
    except Exception as exc:
        msg = f"Falha ao {'ativar' if enabled else 'desativar'} autostart no Windows: {exc}"
        logger.warning("%s", msg)
        return False, msg

    if enabled:
        return True, "Autostart ativado no Agendador de Tarefas do Windows."
    return True, "Autostart removido do Agendador de Tarefas do Windows."


class SettingsPanel(Panel):
    """Tela de configurações gerais do HwPanel."""

    title: str = "Configurações"

    def __init__(self, master: Any, store: StateStore, **kwargs: Any) -> None:
        super().__init__(master, store, **kwargs)
        self._syncing = False
        self._last_settings_key: tuple[Any, ...] | None = None

        self._sensors_enabled_var = tk.BooleanVar(value=True)
        self._rgb_enabled_var = tk.BooleanVar(value=True)
        self._osd_enabled_var = tk.BooleanVar(value=True)
        self._lhm_storage_var = tk.BooleanVar(value=False)
        self._lhm_network_var = tk.BooleanVar(value=False)
        self._openrgb_auto_var = tk.BooleanVar(value=False)
        self._start_min_var = tk.BooleanVar(value=False)
        self._tray_var = tk.BooleanVar(value=False)
        self._autostart_var = tk.BooleanVar(value=False)

        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        scroll.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        scroll.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            scroll,
            text="Configurações",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).grid(row=0, column=0, sticky="w", pady=(0, 8))

        # Banner de aviso de config (ex.: JSON corrompido no boot)
        self._config_warning_banner = ctk.CTkFrame(
            scroll,
            fg_color="#5C2D0C",
            border_width=1,
            border_color="#D97706",
            corner_radius=8,
        )
        self._config_warning_banner.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        self._config_warning_banner.grid_columnconfigure(0, weight=1)
        self._config_warning_label = ctk.CTkLabel(
            self._config_warning_banner,
            text="",
            text_color="#FEF3C7",
            justify="left",
            wraplength=640,
        )
        self._config_warning_label.grid(row=0, column=0, sticky="w", padx=12, pady=8)
        self._config_warning_banner.grid_remove()

        # Card 1: Intervalo de leitura
        poll_card = ctk.CTkFrame(scroll)
        poll_card.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        poll_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            poll_card,
            text="Intervalo de leitura dos workers",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))

        poll_row = ctk.CTkFrame(poll_card, fg_color="transparent")
        poll_row.grid(row=1, column=0, sticky="ew", padx=12, pady=4)

        ctk.CTkLabel(poll_row, text="Intervalo (segundos, 0.1 a 60.0):").grid(
            row=0, column=0, padx=(0, 8)
        )
        self._poll_entry = ctk.CTkEntry(poll_row, width=90)
        self._poll_entry.insert(0, "1.0")
        self._poll_entry.grid(row=0, column=1, padx=(0, 10))
        self._poll_entry.bind("<Return>", lambda _evt: self._on_apply_poll_interval())

        ctk.CTkButton(
            poll_row,
            text="Aplicar intervalo",
            width=130,
            command=self._on_apply_poll_interval,
        ).grid(row=0, column=2)

        self._poll_feedback = ctk.CTkLabel(poll_card, text="", text_color="#9AA4B2")
        self._poll_feedback.grid(row=2, column=0, sticky="w", padx=12, pady=(2, 10))

        # Card 2: Backends habilitados
        backends_card = ctk.CTkFrame(scroll)
        backends_card.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        backends_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            backends_card,
            text="Backends habilitados",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))

        ctk.CTkSwitch(
            backends_card,
            text="Sensores (LibreHardwareMonitor)",
            variable=self._sensors_enabled_var,
            onvalue=True,
            offvalue=False,
            command=lambda: self._on_backend_toggle("sensors", self._sensors_enabled_var),
        ).grid(row=1, column=0, sticky="w", padx=12, pady=4)

        ctk.CTkSwitch(
            backends_card,
            text="RGB (OpenRGB SDK)",
            variable=self._rgb_enabled_var,
            onvalue=True,
            offvalue=False,
            command=lambda: self._on_backend_toggle("rgb", self._rgb_enabled_var),
        ).grid(row=2, column=0, sticky="w", padx=12, pady=4)

        ctk.CTkSwitch(
            backends_card,
            text="OSD (RivaTuner Statistics Server)",
            variable=self._osd_enabled_var,
            onvalue=True,
            offvalue=False,
            command=lambda: self._on_backend_toggle("osd", self._osd_enabled_var),
        ).grid(row=3, column=0, sticky="w", padx=12, pady=4)

        ctk.CTkSwitch(
            backends_card,
            text="Sensores extras: Armazenamento (aumenta uso de leitura e pode adicionar latência)",
            variable=self._lhm_storage_var,
            onvalue=True,
            offvalue=False,
            command=self._on_extra_hw_toggle,
        ).grid(row=4, column=0, sticky="w", padx=12, pady=4)

        ctk.CTkSwitch(
            backends_card,
            text="Sensores extras: Rede (download/upload)",
            variable=self._lhm_network_var,
            onvalue=True,
            offvalue=False,
            command=self._on_extra_hw_toggle,
        ).grid(row=5, column=0, sticky="w", padx=12, pady=(4, 12))

        # Card 3: OpenRGB
        openrgb_card = ctk.CTkFrame(scroll)
        openrgb_card.grid(row=4, column=0, sticky="ew", pady=(0, 10))
        openrgb_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            openrgb_card,
            text="Integração com OpenRGB",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))

        path_row = ctk.CTkFrame(openrgb_card, fg_color="transparent")
        path_row.grid(row=1, column=0, sticky="ew", padx=12, pady=4)
        path_row.grid_columnconfigure(0, weight=1)

        self._openrgb_path_entry = ctk.CTkEntry(
            path_row,
            placeholder_text=r"C:\Program Files\OpenRGB\OpenRGB.exe",
        )
        self._openrgb_path_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        ctk.CTkButton(
            path_row,
            text="Procurar...",
            width=100,
            command=self._on_browse_openrgb,
        ).grid(row=0, column=1, padx=(0, 8))

        ctk.CTkButton(
            path_row,
            text="Aplicar",
            width=90,
            command=self._on_openrgb_changed,
        ).grid(row=0, column=2)

        ctk.CTkSwitch(
            openrgb_card,
            text="Iniciar o OpenRGB junto com o HwPanel",
            variable=self._openrgb_auto_var,
            onvalue=True,
            offvalue=False,
            command=self._on_openrgb_changed,
        ).grid(row=2, column=0, sticky="w", padx=12, pady=(6, 12))

        # Card 4: Preferências da UI e Windows
        ui_card = ctk.CTkFrame(scroll)
        ui_card.grid(row=5, column=0, sticky="ew", pady=(0, 10))
        ui_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            ui_card,
            text="Interface e inicialização do Windows",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))

        ctk.CTkSwitch(
            ui_card,
            text="Iniciar minimizado",
            variable=self._start_min_var,
            onvalue=True,
            offvalue=False,
            command=self._on_ui_settings_changed,
        ).grid(row=1, column=0, sticky="w", padx=12, pady=4)

        ctk.CTkSwitch(
            ui_card,
            text="Minimizar para bandeja (tray)",
            variable=self._tray_var,
            onvalue=True,
            offvalue=False,
            command=self._on_ui_settings_changed,
        ).grid(row=2, column=0, sticky="w", padx=12, pady=4)

        ctk.CTkSwitch(
            ui_card,
            text="Iniciar com o Windows (Tarefa Agendada elevada)",
            variable=self._autostart_var,
            onvalue=True,
            offvalue=False,
            command=self._on_autostart_toggled,
        ).grid(row=3, column=0, sticky="w", padx=12, pady=(4, 6))

        self._autostart_feedback = ctk.CTkLabel(
            ui_card,
            text="",
            text_color="#9AA4B2",
            justify="left",
            wraplength=640,
        )
        self._autostart_feedback.grid(row=4, column=0, sticky="w", padx=12, pady=(0, 8))

        self._prefs_section: Any | None = None
        try:
            from ui.prefs_widgets import PreferencesSection

            self._prefs_section = PreferencesSection(ui_card, self.store)
            self._prefs_section.grid(row=5, column=0, sticky="ew", padx=12, pady=(0, 10))
        except Exception as exc:
            logger.debug("PreferencesSection indisponível: %s", exc)

        # Card 5: Ações de persistência
        actions_card = ctk.CTkFrame(scroll)
        actions_card.grid(row=6, column=0, sticky="ew", pady=(0, 10))
        actions_card.grid_columnconfigure(0, weight=1)

        btn_row = ctk.CTkFrame(actions_card, fg_color="transparent")
        btn_row.grid(row=0, column=0, sticky="w", padx=12, pady=(12, 6))

        ctk.CTkButton(
            btn_row,
            text="Salvar",
            width=120,
            command=self._on_save_config,
        ).grid(row=0, column=0, padx=(0, 10))

        ctk.CTkButton(
            btn_row,
            text="Restaurar padrões",
            width=150,
            fg_color="#4B5563",
            hover_color="#374151",
            command=self._on_reset_config,
        ).grid(row=0, column=1, padx=(0, 10))

        ctk.CTkButton(
            btn_row,
            text="Verificar requisitos",
            width=160,
            fg_color="#2563EB",
            hover_color="#1D4ED8",
            command=self._on_open_wizard,
        ).grid(row=0, column=2)

        self._action_feedback = ctk.CTkLabel(actions_card, text="", text_color="#9AA4B2")
        self._action_feedback.grid(row=1, column=0, sticky="w", padx=12, pady=(0, 10))

        # Aviso anti-cheat
        ac_card = ctk.CTkFrame(
            scroll,
            fg_color="#1F2937",
            border_width=1,
            border_color="#4B5563",
            corner_radius=8,
        )
        ac_card.grid(row=7, column=0, sticky="ew", pady=(0, 6))
        ac_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            ac_card,
            text=SETTINGS_ANTICHEAT_NOTICE,
            text_color="#D1D5DB",
            font=ctk.CTkFont(size=12),
            justify="left",
            wraplength=640,
        ).grid(row=0, column=0, sticky="w", padx=12, pady=8)

    def _on_apply_poll_interval(self) -> None:
        if self._syncing:
            return
        try:
            seconds = validate_poll_interval(self._poll_entry.get())
        except ValueError as exc:
            self._poll_feedback.configure(text=str(exc), text_color="#F87171")
            return

        self.store.enqueue_command(SetPollInterval(seconds=seconds))
        self._poll_feedback.configure(
            text=f"Intervalo de leitura atualizado para {seconds:.2f} s.",
            text_color="#4ADE80",
        )

    def _on_extra_hw_toggle(self) -> None:
        if self._syncing:
            return
        self.store.enqueue_command(
            SetLhmExtraHardware(
                enable_storage=bool(self._lhm_storage_var.get()),
                enable_network=bool(self._lhm_network_var.get()),
            )
        )

    def _on_backend_toggle(self, backend: str, var: tk.BooleanVar) -> None:
        if self._syncing:
            return
        self.store.enqueue_command(SetBackendEnabled(backend=backend, enabled=bool(var.get())))

    def _on_browse_openrgb(self) -> None:
        selected = filedialog.askopenfilename(
            title="Selecionar OpenRGB.exe",
            filetypes=[("Executáveis", "*.exe"), ("Todos os arquivos", "*.*")],
        )
        if not selected:
            return
        self._openrgb_path_entry.delete(0, "end")
        self._openrgb_path_entry.insert(0, selected)
        self._on_openrgb_changed()

    def _on_openrgb_changed(self) -> None:
        if self._syncing:
            return
        path = self._openrgb_path_entry.get().strip()
        auto_launch = bool(self._openrgb_auto_var.get())
        self.store.enqueue_command(SetOpenRgbSettings(path=path, auto_launch=auto_launch))
        self._action_feedback.configure(
            text="Configurações do OpenRGB enviadas.",
            text_color="#4ADE80",
        )

    def _emit_ui_settings(self) -> None:
        self.store.enqueue_command(
            SetUiSettings(
                start_minimized=bool(self._start_min_var.get()),
                enable_tray=bool(self._tray_var.get()),
                autostart_enabled=bool(self._autostart_var.get()),
            )
        )

    def _on_ui_settings_changed(self) -> None:
        if self._syncing:
            return
        self._emit_ui_settings()

    def _on_autostart_toggled(self) -> None:
        if self._syncing:
            return
        desired = bool(self._autostart_var.get())
        self._emit_ui_settings()
        ok, msg = apply_autostart_preference(desired)
        self._autostart_feedback.configure(
            text=msg,
            text_color="#4ADE80" if ok else "#FBBF24",
        )

    def _on_save_config(self) -> None:
        if self._syncing:
            return
        self.store.enqueue_command(SaveConfig())
        self._action_feedback.configure(
            text=r"Configuração enviada para salvamento em %APPDATA%\HwPanel\config.json.",
            text_color="#4ADE80",
        )

    def _on_open_wizard(self) -> None:
        try:
            from ui.wizard import FirstRunWizard

            FirstRunWizard(self.winfo_toplevel(), self.store)
        except Exception as exc:
            logger.warning("Não foi possível abrir o assistente de requisitos: %s", exc)
            self._action_feedback.configure(
                text=f"Assistente indisponível: {exc}",
                text_color="#F87171",
            )

    def _on_reset_config(self) -> None:
        if self._syncing:
            return
        self.store.enqueue_command(ResetConfig())
        self._action_feedback.configure(
            text="Restauração para os padrões de fábrica solicitada.",
            text_color="#FBBF24",
        )

    def _refresh_config_warning(self) -> None:
        warning = self.store.get_config_warning()
        if warning:
            self._config_warning_label.configure(text=warning)
            self._config_warning_banner.grid()
        else:
            self._config_warning_banner.grid_remove()

    def _refresh_config_widgets(self) -> None:
        cfg = self.store.get_config()
        if cfg is None:
            return
        settings_key = (
            float(cfg.sensor_interval_s),
            bool(cfg.enable_sensors),
            bool(cfg.enable_rgb),
            bool(cfg.enable_osd),
            str(cfg.openrgb_path),
            bool(cfg.openrgb_auto_launch),
            bool(cfg.start_minimized),
            bool(cfg.enable_tray),
            bool(cfg.autostart_enabled),
            bool(getattr(cfg, "lhm_enable_storage", False)),
            bool(getattr(cfg, "lhm_enable_network", False)),
        )
        if settings_key == self._last_settings_key:
            return

        self._syncing = True
        try:
            self._poll_entry.delete(0, "end")
            self._poll_entry.insert(0, f"{cfg.sensor_interval_s:g}")

            self._sensors_enabled_var.set(bool(cfg.enable_sensors))
            self._rgb_enabled_var.set(bool(cfg.enable_rgb))
            self._osd_enabled_var.set(bool(cfg.enable_osd))

            self._openrgb_path_entry.delete(0, "end")
            self._openrgb_path_entry.insert(0, str(cfg.openrgb_path))
            self._openrgb_auto_var.set(bool(cfg.openrgb_auto_launch))

            self._start_min_var.set(bool(cfg.start_minimized))
            self._tray_var.set(bool(cfg.enable_tray))
            self._autostart_var.set(bool(cfg.autostart_enabled))
            self._lhm_storage_var.set(bool(getattr(cfg, "lhm_enable_storage", False)))
            self._lhm_network_var.set(bool(getattr(cfg, "lhm_enable_network", False)))

            self._last_settings_key = settings_key
        finally:
            self._syncing = False

    def refresh(self) -> None:
        """Sincroniza avisos e configurações ativas a partir do StateStore."""
        self._refresh_config_warning()
        self._refresh_config_widgets()
        if self._prefs_section is not None:
            try:
                self._prefs_section.refresh()
            except Exception as exc:
                logger.debug("Erro ao atualizar PreferencesSection: %s", exc)


__all__ = [
    "MAX_POLL_INTERVAL_S",
    "MIN_POLL_INTERVAL_S",
    "SETTINGS_ANTICHEAT_NOTICE",
    "SettingsPanel",
    "apply_autostart_preference",
    "validate_poll_interval",
]
