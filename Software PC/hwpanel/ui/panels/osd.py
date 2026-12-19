"""Painel de controle do OSD (RTSS), seleção de métricas e pré-visualização exata."""

from __future__ import annotations

import logging
import tkinter as tk
from typing import Any

import customtkinter as ctk

from core.commands import SetOsdEnabled, SetOsdMetrics
from core.models import BackendStatus
from core.osd_format import (
    OSD_METRIC_KEYS,
    format_osd_text_from_metrics,
    get_enabled_osd_metrics,
)
from core.state import StateStore
from ui.panel_base import Panel

logger = logging.getLogger(__name__)

OSD_METRIC_LABELS: dict[str, str] = {
    "cpu_temp": "CPU Temperatura (°C)",
    "cpu_load": "CPU Uso (%)",
    "cpu_power": "CPU Consumo (W)",
    "gpu_temp": "GPU Temperatura (°C)",
    "gpu_hotspot": "GPU Hotspot (°C)",
    "gpu_load": "GPU Uso (%)",
    "gpu_clock": "GPU Clock (MHz)",
    "gpu_power": "GPU Consumo (W)",
    "ram_used_gb": "RAM Usada (GB)",
}

ANTICHEAT_NOTICE = (
    "Aviso anti-cheat: jogos com anti-cheat de kernel (Vanguard, EAC, BattlEye) "
    "podem bloquear ou restringir overlays (RTSS) e drivers de telemetria. "
    "Desative o OSD ou feche o HwPanel caso algum jogo reporte incompatibilidade."
)


class OsdPanel(Panel):
    """Tela de configuração do OSD RTSS com pré-visualização idêntica ao worker."""

    title: str = "OSD"

    def __init__(self, master: Any, store: StateStore, **kwargs: Any) -> None:
        super().__init__(master, store, **kwargs)
        self._syncing = False
        self._last_osd_config_key: tuple[Any, ...] | None = None
        self._enabled_var = tk.BooleanVar(value=True)
        self._metric_vars: dict[str, tk.BooleanVar] = {
            key: tk.BooleanVar(value=True) for key in OSD_METRIC_KEYS
        }

        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        scroll.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        scroll.grid_columnconfigure(0, weight=1)

        # Cabeçalho
        header = ctk.CTkFrame(scroll, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Overlay em Tela (OSD / RTSS)",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).grid(row=0, column=0, sticky="w")

        self._health_badge = ctk.CTkLabel(
            header,
            text="OSD: aguardando...",
            corner_radius=6,
            padx=10,
            pady=4,
            fg_color="#3A3F4B",
            text_color="#FFFFFF",
        )
        self._health_badge.grid(row=0, column=1, sticky="e")

        # Banner dinâmico quando RTSS não está OK
        self._rtss_banner = ctk.CTkFrame(
            scroll,
            fg_color="#5C2D0C",
            border_width=1,
            border_color="#D97706",
            corner_radius=8,
        )
        self._rtss_banner.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        self._rtss_banner.grid_columnconfigure(0, weight=1)

        self._rtss_banner_label = ctk.CTkLabel(
            self._rtss_banner,
            text=(
                "RTSS não detectado ou fechado. Inicie o RivaTuner Statistics Server "
                "para exibir o overlay em jogos."
            ),
            text_color="#FEF3C7",
            justify="left",
            wraplength=640,
        )
        self._rtss_banner_label.grid(row=0, column=0, sticky="w", padx=12, pady=8)

        # Card 1: Liga/Desliga
        toggle_card = ctk.CTkFrame(scroll)
        toggle_card.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        toggle_card.grid_columnconfigure(0, weight=1)

        self._osd_switch = ctk.CTkSwitch(
            toggle_card,
            text="Ativar exibição do OSD no RTSS",
            variable=self._enabled_var,
            onvalue=True,
            offvalue=False,
            command=self._on_toggle_osd,
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self._osd_switch.grid(row=0, column=0, sticky="w", padx=12, pady=12)

        # Card 2: Métricas exibidas
        metrics_card = ctk.CTkFrame(scroll)
        metrics_card.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        for col in range(3):
            metrics_card.grid_columnconfigure(col, weight=1)

        ctk.CTkLabel(
            metrics_card,
            text="Métricas exibidas no OSD",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=12, pady=(10, 8))

        for idx, key in enumerate(OSD_METRIC_KEYS):
            row = 1 + (idx // 3)
            col = idx % 3
            cb = ctk.CTkCheckBox(
                metrics_card,
                text=OSD_METRIC_LABELS.get(key, key),
                variable=self._metric_vars[key],
                onvalue=True,
                offvalue=False,
                command=self._on_metrics_changed,
            )
            cb.grid(row=row, column=col, sticky="w", padx=12, pady=6)

        ctk.CTkFrame(metrics_card, height=4, fg_color="transparent").grid(
            row=1 + ((len(OSD_METRIC_KEYS) + 2) // 3),
            column=0,
            columnspan=3,
        )

        # Card 3: Pré-visualização exata do texto RTSS
        preview_card = ctk.CTkFrame(scroll)
        preview_card.grid(row=4, column=0, sticky="ew", pady=(0, 10))
        preview_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            preview_card,
            text="Pré-visualização exata (texto enviado ao RTSS)",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))

        preview_box = ctk.CTkFrame(
            preview_card,
            fg_color="#11161C",
            border_width=1,
            border_color="#30363D",
            corner_radius=6,
        )
        preview_box.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 12))
        preview_box.grid_columnconfigure(0, weight=1)

        self._preview_label = ctk.CTkLabel(
            preview_box,
            text="Aguardando telemetria...",
            font=ctk.CTkFont(family="Consolas", size=14, weight="bold"),
            text_color="#E5F2FF",
            justify="left",
            wraplength=640,
        )
        self._preview_label.grid(row=0, column=0, sticky="w", padx=12, pady=10)

        # Card 4: Lembrete curto de anti-cheat
        ac_card = ctk.CTkFrame(
            scroll,
            fg_color="#1F2937",
            border_width=1,
            border_color="#4B5563",
            corner_radius=8,
        )
        ac_card.grid(row=5, column=0, sticky="ew", pady=(0, 6))
        ac_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            ac_card,
            text=ANTICHEAT_NOTICE,
            text_color="#D1D5DB",
            font=ctk.CTkFont(size=12),
            justify="left",
            wraplength=640,
        ).grid(row=0, column=0, sticky="w", padx=12, pady=8)

    def get_selected_metrics(self) -> tuple[str, ...]:
        """Retorna a tupla ordenada de chaves de métricas marcadas na interface."""
        return tuple(key for key in OSD_METRIC_KEYS if bool(self._metric_vars[key].get()))

    def _on_toggle_osd(self) -> None:
        if self._syncing:
            return
        self.store.enqueue_command(SetOsdEnabled(enabled=bool(self._enabled_var.get())))

    def _on_metrics_changed(self) -> None:
        if self._syncing:
            return
        selected = self.get_selected_metrics()
        self.store.enqueue_command(SetOsdMetrics(metrics=selected))
        self._refresh_preview()

    def _refresh_health_and_banner(self) -> None:
        health = self.store.get_health("osd")
        if health is None:
            self._health_badge.configure(text="OSD: aguardando", fg_color="#3A3F4B")
            self._rtss_banner_label.configure(
                text=(
                    "RTSS não detectado ou ainda inicializando. Certifique-se de que o "
                    "RivaTuner Statistics Server esteja em execução."
                )
            )
            self._rtss_banner.grid()
            return

        status_colors = {
            BackendStatus.OK: "#1F6F43",
            BackendStatus.STARTING: "#9A6700",
            BackendStatus.DISCONNECTED: "#8A4B08",
            BackendStatus.ERROR: "#B91C1C",
        }
        self._health_badge.configure(
            text=f"OSD: {health.status.value.upper()}",
            fg_color=status_colors.get(health.status, "#3A3F4B"),
        )

        if health.status == BackendStatus.OK:
            self._rtss_banner.grid_remove()
        else:
            detail = f" ({health.message})" if health.message else ""
            self._rtss_banner_label.configure(
                text=(
                    f"RTSS indisponível — status {health.status.value.upper()}{detail}. "
                    "Abra o RivaTuner Statistics Server para exibir o overlay."
                )
            )
            self._rtss_banner.grid()

    def _refresh_config_widgets(self) -> None:
        cfg = self.store.get_config()
        if cfg is None:
            return
        enabled_metrics = get_enabled_osd_metrics(cfg)
        config_key = (bool(cfg.enable_osd), enabled_metrics)
        if config_key == self._last_osd_config_key:
            return

        self._syncing = True
        try:
            self._enabled_var.set(bool(cfg.enable_osd))
            enabled_set = set(enabled_metrics)
            for key in OSD_METRIC_KEYS:
                self._metric_vars[key].set(key in enabled_set)
            self._last_osd_config_key = config_key
        finally:
            self._syncing = False

    def _refresh_preview(self) -> None:
        cfg = self.store.get_config()
        separator = str(getattr(cfg, "osd_separator", " | ")) if cfg is not None else " | "
        snapshot = self.store.get_snapshot()
        selected = self.get_selected_metrics()
        formatted = format_osd_text_from_metrics(snapshot, selected, separator=separator)
        self._preview_label.configure(
            text=formatted if formatted else "(Nenhuma métrica selecionada para o OSD)"
        )

    def refresh(self) -> None:
        """Sincroniza saúde do RTSS, métricas selecionadas e pré-visualização do OSD."""
        self._refresh_health_and_banner()
        self._refresh_config_widgets()
        self._refresh_preview()


__all__ = [
    "ANTICHEAT_NOTICE",
    "OSD_METRIC_LABELS",
    "OsdPanel",
]
