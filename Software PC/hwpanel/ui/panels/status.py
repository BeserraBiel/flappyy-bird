"""Painel Status: saúde dos backends, privilégio Admin, avisos de config e anti-cheat."""

from __future__ import annotations

from typing import Any

import customtkinter as ctk

from core.models import BackendHealth
from core.state import StateStore
from ui.panel_base import Panel
from ui.theme import (
    COLORS,
    FONTS,
    PLACEHOLDER,
    format_timestamp,
    status_color,
    status_label,
)

BACKEND_DISPLAY: tuple[tuple[str, str, str], ...] = (
    ("sensors", "Sensores", "LibreHardwareMonitor (CPU / GPU / RAM)"),
    ("rgb", "RGB", "OpenRGB SDK (iluminação térmica)"),
    ("osd", "OSD", "RivaTuner Statistics Server (RTSS)"),
)

ANTICHEAT_NOTICE_TEXT = (
    "AVISO DE ANTI-CHEAT DE KERNEL: O driver Ring0 do LibreHardwareMonitor (sensores) "
    "e a injeção de OSD do RTSS podem ser bloqueados ou sinalizados por sistemas anti-cheat "
    "de kernel como Riot Vanguard, Easy Anti-Cheat (EAC), BattlEye e Ricochet. "
    "Teste e utilize o HwPanel com cautela — desative o OSD ou feche o HwPanel antes de "
    "iniciar jogos competitivos online protegidos por anti-cheat de kernel."
)


def format_admin_status(is_admin: bool | None) -> str:
    """Formata o texto padronizado de status de elevação Administrador."""
    if is_admin is True:
        return "Executando como Administrador: Sim"
    if is_admin is False:
        return "Executando como Administrador: Não"
    return f"Executando como Administrador: {PLACEHOLDER}"


class StatusPanel(Panel):
    """Tela de diagnóstico operacional dos backends e avisos de segurança."""

    title: str = "Status"

    def __init__(self, master: Any, store: StateStore, **kwargs: Any) -> None:
        super().__init__(master, store, fg_color="transparent", **kwargs)
        self.grid_columnconfigure(0, weight=1)

        self._backend_widgets: dict[str, dict[str, ctk.CTkLabel]] = {}
        self._config_banner_visible = False

        self._build_header()
        self._build_admin_bar()
        self._build_config_warning_banner()
        self._build_backend_cards()
        self._build_anticheat_banner()

    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Status dos Serviços",
            font=FONTS["page_title"],
            text_color=COLORS["text_primary"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

    def _build_admin_bar(self) -> None:
        bar = ctk.CTkFrame(
            self,
            fg_color=COLORS["bg_card"],
            border_color=COLORS["border"],
            border_width=1,
            corner_radius=10,
        )
        bar.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 10))
        bar.grid_columnconfigure(0, weight=1)

        self._lbl_admin = ctk.CTkLabel(
            bar,
            text=format_admin_status(None),
            font=FONTS["body_bold"],
            text_color=COLORS["text_secondary"],
            anchor="w",
        )
        self._lbl_admin.grid(row=0, column=0, sticky="w", padx=14, pady=10)

        self._lbl_admin_hint = ctk.CTkLabel(
            bar,
            text="Privilégio elevado é necessário para leitura completa de sensores Ring0 (LHM).",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="e",
        )
        self._lbl_admin_hint.grid(row=0, column=1, sticky="e", padx=14, pady=10)

    def _build_config_warning_banner(self) -> None:
        self._config_banner = ctk.CTkFrame(
            self,
            fg_color=COLORS["banner_warn_bg"],
            border_color=COLORS["banner_warn_border"],
            border_width=1,
            corner_radius=10,
        )
        self._config_banner.grid_columnconfigure(0, weight=1)

        self._lbl_config_warning = ctk.CTkLabel(
            self._config_banner,
            text="",
            font=FONTS["body"],
            text_color=COLORS["banner_warn_text"],
            justify="left",
            wraplength=760,
            anchor="w",
        )
        self._lbl_config_warning.grid(row=0, column=0, sticky="ew", padx=14, pady=10)

    def _build_backend_cards(self) -> None:
        container = ctk.CTkFrame(self, fg_color="transparent")
        container.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 12))
        container.grid_columnconfigure(0, weight=1)

        for idx, (key, display_name, desc) in enumerate(BACKEND_DISPLAY):
            card = ctk.CTkFrame(
                container,
                fg_color=COLORS["bg_card"],
                border_color=COLORS["border"],
                border_width=1,
                corner_radius=12,
            )
            card.grid(row=idx, column=0, sticky="ew", pady=(0, 8))
            card.grid_columnconfigure(0, weight=1)

            top = ctk.CTkFrame(card, fg_color="transparent")
            top.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 4))
            top.grid_columnconfigure(0, weight=1)

            title_box = ctk.CTkFrame(top, fg_color="transparent")
            title_box.grid(row=0, column=0, sticky="w")

            ctk.CTkLabel(
                title_box,
                text=display_name,
                font=FONTS["card_title"],
                text_color=COLORS["text_primary"],
                anchor="w",
            ).pack(side="left")

            ctk.CTkLabel(
                title_box,
                text=f"  —  {desc}",
                font=FONTS["small"],
                text_color=COLORS["text_muted"],
                anchor="w",
            ).pack(side="left")

            badge = ctk.CTkLabel(
                top,
                text="Indisponível",
                font=FONTS["badge"],
                text_color="#0B1220",
                fg_color=COLORS["text_muted"],
                corner_radius=6,
                padx=10,
                pady=3,
            )
            badge.grid(row=0, column=1, sticky="e")

            lbl_msg = ctk.CTkLabel(
                card,
                text=f"Mensagem: {PLACEHOLDER}",
                font=FONTS["body"],
                text_color=COLORS["text_secondary"],
                anchor="w",
                justify="left",
                wraplength=760,
            )
            lbl_msg.grid(row=1, column=0, sticky="ew", padx=14, pady=(2, 4))

            meta = ctk.CTkFrame(card, fg_color="transparent")
            meta.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 10))
            meta.grid_columnconfigure(0, weight=1)

            lbl_last_ok = ctk.CTkLabel(
                meta,
                text=f"Último OK: {PLACEHOLDER}",
                font=FONTS["small"],
                text_color=COLORS["text_muted"],
                anchor="w",
            )
            lbl_last_ok.grid(row=0, column=0, sticky="w")

            lbl_reconnects = ctk.CTkLabel(
                meta,
                text="Reconexões: 0",
                font=FONTS["small"],
                text_color=COLORS["text_muted"],
                anchor="e",
            )
            lbl_reconnects.grid(row=0, column=1, sticky="e")

            self._backend_widgets[key] = {
                "badge": badge,
                "message": lbl_msg,
                "last_ok": lbl_last_ok,
                "reconnects": lbl_reconnects,
            }

    def _build_anticheat_banner(self) -> None:
        banner = ctk.CTkFrame(
            self,
            fg_color=COLORS["banner_danger_bg"],
            border_color=COLORS["banner_danger_border"],
            border_width=1,
            corner_radius=12,
        )
        banner.grid(row=4, column=0, sticky="ew", padx=16, pady=(4, 16))
        banner.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            banner,
            text="Atenção — Jogos com Anti-Cheat de Kernel",
            font=FONTS["card_title"],
            text_color=COLORS["banner_danger_text"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(10, 4))

        ctk.CTkLabel(
            banner,
            text=ANTICHEAT_NOTICE_TEXT,
            font=FONTS["body"],
            text_color=COLORS["banner_danger_text"],
            justify="left",
            wraplength=760,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))

    def refresh(self) -> None:
        """Atualiza status de Admin, aviso de config e saúde dos backends."""
        is_admin = self.store.get_is_admin()
        self._lbl_admin.configure(text=format_admin_status(is_admin))
        if is_admin is True:
            self._lbl_admin.configure(text_color="#22C55E")
        elif is_admin is False:
            self._lbl_admin.configure(text_color="#EAB308")
        else:
            self._lbl_admin.configure(text_color=COLORS["text_muted"])

        warning = self.store.get_config_warning()
        if warning:
            self._lbl_config_warning.configure(text=f"Aviso de configuração: {warning}")
            if not self._config_banner_visible:
                self._config_banner.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 10))
                self._config_banner_visible = True
        elif self._config_banner_visible:
            self._config_banner.grid_forget()
            self._config_banner_visible = False

        for key, _display_name, _desc in BACKEND_DISPLAY:
            widgets = self._backend_widgets[key]
            health: BackendHealth | None = self.store.get_health(key)
            reconnects = self.store.get_reconnect_count(key)

            if health is None:
                widgets["badge"].configure(
                    text=status_label(None),
                    fg_color=status_color(None),
                )
                widgets["message"].configure(text=f"Mensagem: {PLACEHOLDER}")
                widgets["last_ok"].configure(text=f"Último OK: {PLACEHOLDER}")
            else:
                widgets["badge"].configure(
                    text=status_label(health.status),
                    fg_color=status_color(health.status),
                )
                msg = health.message.strip() if health.message else PLACEHOLDER
                widgets["message"].configure(text=f"Mensagem: {msg}")
                widgets["last_ok"].configure(
                    text=f"Último OK: {format_timestamp(health.last_ok_ts)}"
                )

            widgets["reconnects"].configure(text=f"Reconexões: {reconnects}")
