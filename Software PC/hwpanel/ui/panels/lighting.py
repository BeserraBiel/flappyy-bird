"""Painel de Iluminação RGB independente para Placa de vídeo (GPU) e Memória RAM."""

from __future__ import annotations

import logging
import tkinter as tk
from typing import Any

import customtkinter as ctk

from core.commands import (
    RefreshRgbDevices,
    SetRgbLink,
    SetRgbTargetColor,
    SetRgbTargetEffect,
    SetRgbTargetGradient,
    SetRgbTargetMode,
)
from core.models import BackendStatus
from core.state import StateStore
from ui.panel_base import Panel
from ui.panels.rgb import (
    Debouncer,
    compute_gradient_preview_colors,
    format_rgb_hex,
    validate_gradient_range,
    validate_rgb_hex,
)
from ui.theme import COLORS, FONTS, get_palette, status_color

logger = logging.getLogger("hwpanel.ui.lighting")

TARGET_MODE_LABELS: dict[str, str] = {
    "off": "Desligado",
    "static": "Cor fixa",
    "temp_gradient": "Gradiente",
    "device_effect": "Efeito",
}
LABEL_TO_TARGET_MODE: dict[str, str] = {v: k for k, v in TARGET_MODE_LABELS.items()}
TARGET_TITLES: dict[str, str] = {
    "gpu": "Placa de vídeo",
    "ram": "Memória RAM",
}


class _RgbTargetCard(ctk.CTkFrame):
    """Cartão independente de controle RGB para um alvo (``'gpu'`` ou ``'ram'``)."""

    def __init__(self, master: Any, store: StateStore, target: str) -> None:
        super().__init__(
            master,
            fg_color=COLORS["bg_card"],
            border_color=COLORS["border"],
            border_width=1,
            corner_radius=12,
        )
        self.store = store
        self.target = target
        self._syncing = False
        self._locked_by_link = False
        self._last_cfg_key: tuple[Any, ...] | None = None
        self._available_modes: list[str] = []
        self._color_debouncer = Debouncer(min_interval_ms=150.0)

        self._mode_var = ctk.StringVar(value=TARGET_MODE_LABELS["static"])
        self._r_var = ctk.IntVar(value=0 if target == "gpu" else 255)
        self._g_var = ctk.IntVar(value=120 if target == "gpu" else 0)
        self._b_var = ctk.IntVar(value=255 if target == "gpu" else 80)
        self._effect_var = ctk.StringVar(value="Nenhum modo nativo")

        self.grid_columnconfigure(0, weight=1)
        self._build_ui()

    def _build_ui(self) -> None:
        # Cabeçalho: título + badge status
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 4))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text=TARGET_TITLES.get(self.target, self.target.upper()),
            font=FONTS["section_title"],
            text_color=COLORS["text_primary"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self._status_badge = ctk.CTkLabel(
            header,
            text="Aguardando",
            font=FONTS["small"],
            text_color="#FFFFFF",
            fg_color=COLORS["status_starting"],
            corner_radius=6,
            padx=8,
            pady=2,
        )
        self._status_badge.grid(row=0, column=1, sticky="e")

        self._device_label = ctk.CTkLabel(
            self,
            text="Detectando dispositivo no OpenRGB...",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        )
        self._device_label.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 8))

        # Banner de dispositivo ausente
        self._missing_banner = ctk.CTkFrame(
            self,
            fg_color=COLORS["bg_card_alt"],
            border_color=COLORS["border"],
            border_width=1,
            corner_radius=8,
        )
        self._missing_banner.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 8))
        self._missing_banner.grid_columnconfigure(0, weight=1)
        missing_msg = (
            "A RAM não foi detectada pelo OpenRGB. Abra o OpenRGB como Administrador, "
            "feche outros softwares de RGB e use Rescan Devices"
            if self.target == "ram"
            else "Dispositivo não encontrado no OpenRGB. Abra o OpenRGB como Administrador e use Rescan Devices."
        )
        ctk.CTkLabel(
            self._missing_banner,
            text=missing_msg,
            font=FONTS["small"],
            text_color=COLORS["status_disconnected"],
            anchor="w",
            justify="left",
            wraplength=330,
        ).grid(row=0, column=0, sticky="w", padx=10, pady=6)
        ctk.CTkButton(
            self._missing_banner,
            text="Verificar novamente",
            width=130,
            height=26,
            command=self._on_retry_detect,
        ).grid(row=0, column=1, padx=8, pady=6)
        self._missing_banner.grid_remove()

        # Banner de espelhamento (quando Sincronizar está ativo na RAM)
        self._sync_banner = ctk.CTkLabel(
            self,
            text="Sincronizado com a Placa de vídeo — espelhando modo e cor da GPU.",
            font=FONTS["small"],
            text_color=COLORS["accent"],
            anchor="w",
            wraplength=420,
            justify="left",
        )
        self._sync_banner.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 8))
        self._sync_banner.grid_remove()

        # Seletor de modo
        self._mode_seg = ctk.CTkSegmentedButton(
            self,
            values=list(TARGET_MODE_LABELS.values()),
            variable=self._mode_var,
            command=self._on_mode_changed,
        )
        self._mode_seg.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 10))

        # Seção Cor Fixa
        self._static_frame = ctk.CTkFrame(self, fg_color=COLORS["bg_card_alt"], corner_radius=8)
        self._static_frame.grid(row=5, column=0, sticky="ew", padx=14, pady=(0, 10))
        self._static_frame.grid_columnconfigure(1, weight=1)

        top_col = ctk.CTkFrame(self._static_frame, fg_color="transparent")
        top_col.grid(row=0, column=0, columnspan=3, sticky="ew", padx=10, pady=(8, 4))

        self._swatch = ctk.CTkFrame(
            top_col,
            width=36,
            height=26,
            corner_radius=6,
            fg_color=format_rgb_hex(self._r_var.get(), self._g_var.get(), self._b_var.get()),
        )
        self._swatch.grid(row=0, column=0, padx=(0, 8))

        self._hex_entry = ctk.CTkEntry(top_col, width=96, placeholder_text="#0078FF")
        self._hex_entry.insert(
            0,
            format_rgb_hex(self._r_var.get(), self._g_var.get(), self._b_var.get()),
        )
        self._hex_entry.grid(row=0, column=1, padx=(0, 6))
        self._hex_entry.bind("<Return>", lambda _e: self._on_apply_hex())

        self._hex_btn = ctk.CTkButton(
            top_col,
            text="Aplicar Hex",
            width=92,
            height=26,
            command=self._on_apply_hex,
        )
        self._hex_btn.grid(row=0, column=2)

        self._r_slider = self._add_slider(self._static_frame, 1, "R", self._r_var)
        self._g_slider = self._add_slider(self._static_frame, 2, "G", self._g_var)
        self._b_slider = self._add_slider(self._static_frame, 3, "B", self._b_var)

        self._color_feedback = ctk.CTkLabel(
            self._static_frame,
            text="",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        )
        self._color_feedback.grid(row=4, column=0, columnspan=3, sticky="w", padx=10, pady=(0, 6))

        # Seção Gradiente Térmico
        self._grad_frame = ctk.CTkFrame(self, fg_color=COLORS["bg_card_alt"], corner_radius=8)
        self._grad_frame.grid(row=6, column=0, sticky="ew", padx=14, pady=(0, 10))
        self._grad_frame.grid_columnconfigure(0, weight=1)

        grad_inputs = ctk.CTkFrame(self._grad_frame, fg_color="transparent")
        grad_inputs.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 4))

        ctk.CTkLabel(grad_inputs, text="Mín (°C):", font=FONTS["small"]).grid(
            row=0, column=0, padx=(0, 4)
        )
        self._tmin_entry = ctk.CTkEntry(grad_inputs, width=58)
        self._tmin_entry.insert(0, "40" if self.target == "gpu" else "30")
        self._tmin_entry.grid(row=0, column=1, padx=(0, 8))

        ctk.CTkLabel(grad_inputs, text="Máx (°C):", font=FONTS["small"]).grid(
            row=0, column=2, padx=(0, 4)
        )
        self._tmax_entry = ctk.CTkEntry(grad_inputs, width=58)
        self._tmax_entry.insert(0, "85" if self.target == "gpu" else "70")
        self._tmax_entry.grid(row=0, column=3, padx=(0, 8))

        self._grad_btn = ctk.CTkButton(
            grad_inputs,
            text="Aplicar faixa",
            width=100,
            height=26,
            command=self._on_apply_gradient,
        )
        self._grad_btn.grid(row=0, column=4)

        self._grad_canvas = tk.Canvas(
            self._grad_frame,
            height=18,
            bg=COLORS["chart_bg"],
            highlightthickness=0,
            bd=0,
        )
        self._grad_canvas.grid(row=1, column=0, sticky="ew", padx=10, pady=(2, 4))
        self._grad_canvas.bind("<Configure>", lambda _e: self._draw_gradient())

        self._grad_feedback = ctk.CTkLabel(
            self._grad_frame,
            text="Azul (frio) → Vermelho (quente)",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        )
        self._grad_feedback.grid(row=2, column=0, sticky="w", padx=10, pady=(0, 6))

        # Seção Efeito nativo do dispositivo
        self._effect_frame = ctk.CTkFrame(self, fg_color=COLORS["bg_card_alt"], corner_radius=8)
        self._effect_frame.grid(row=7, column=0, sticky="ew", padx=14, pady=(0, 10))
        self._effect_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self._effect_frame,
            text="Modo nativo (reportado pelo OpenRGB):",
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=10, pady=(8, 4))

        eff_row = ctk.CTkFrame(self._effect_frame, fg_color="transparent")
        eff_row.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 8))
        eff_row.grid_columnconfigure(0, weight=1)

        self._effect_menu = ctk.CTkOptionMenu(
            eff_row,
            values=["Nenhum modo nativo"],
            variable=self._effect_var,
            command=self._on_effect_selected,
        )
        self._effect_menu.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        # Rodapé do cartão: botão Desligar este
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=8, column=0, sticky="ew", padx=14, pady=(0, 12))
        footer.grid_columnconfigure(0, weight=1)

        self._applied_label = ctk.CTkLabel(
            footer,
            text="Cor aplicada: —",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        )
        self._applied_label.grid(row=0, column=0, sticky="w")

        self._off_btn = ctk.CTkButton(
            footer,
            text="Desligar este",
            width=115,
            height=28,
            fg_color="#4B5563",
            hover_color="#374151",
            command=self._on_turn_off_target,
        )
        self._off_btn.grid(row=0, column=1, sticky="e")
        self._update_mode_sections("static")

    def _update_mode_sections(self, mode: str) -> None:
        """Exibe apenas a seção de controles correspondente ao modo selecionado."""
        if mode == "static":
            self._static_frame.grid()
        else:
            self._static_frame.grid_remove()

        if mode == "temp_gradient":
            self._grad_frame.grid()
            self._draw_gradient()
        else:
            self._grad_frame.grid_remove()

        if mode == "device_effect":
            self._effect_frame.grid()
        else:
            self._effect_frame.grid_remove()

    def _add_slider(
        self,
        parent: ctk.CTkFrame,
        row: int,
        label: str,
        var: ctk.IntVar,
    ) -> ctk.CTkSlider:
        ctk.CTkLabel(parent, text=label, width=20, font=FONTS["small"]).grid(
            row=row, column=0, padx=(10, 4), pady=2
        )
        slider = ctk.CTkSlider(
            parent,
            from_=0,
            to=255,
            number_of_steps=255,
            variable=var,
            command=lambda _v: self._on_slider_moved(),
        )
        slider.grid(row=row, column=1, sticky="ew", padx=4, pady=2)
        val_lbl = ctk.CTkLabel(parent, textvariable=var, width=32, font=FONTS["small"])
        val_lbl.grid(row=row, column=2, padx=(4, 10), pady=2)
        return slider

    def _draw_gradient(self) -> None:
        canvas = self._grad_canvas
        width = canvas.winfo_width()
        height = canvas.winfo_height()
        if width < 20 or height < 4:
            return
        palette = get_palette()
        canvas.configure(bg=palette["chart_bg"])
        canvas.delete("all")
        colors = compute_gradient_preview_colors(24)
        step_w = width / len(colors)
        for idx, hex_col in enumerate(colors):
            canvas.create_rectangle(
                idx * step_w,
                0,
                (idx + 1) * step_w + 1,
                height,
                fill=hex_col,
                outline="",
            )

    def _set_controls_state(self, disabled: bool) -> None:
        state = "disabled" if disabled else "normal"
        for widget in (
            self._mode_seg,
            self._hex_entry,
            self._hex_btn,
            self._r_slider,
            self._g_slider,
            self._b_slider,
            self._tmin_entry,
            self._tmax_entry,
            self._grad_btn,
            self._effect_menu,
            self._off_btn,
        ):
            try:
                widget.configure(state=state)
            except Exception:
                pass

    def _on_retry_detect(self) -> None:
        self.store.enqueue_command(RefreshRgbDevices())

    def _on_mode_changed(self, label: str) -> None:
        mode = LABEL_TO_TARGET_MODE.get(label)
        if mode is not None:
            self._update_mode_sections(mode)
        if self._syncing or self._locked_by_link:
            return
        if mode is not None:
            self.store.enqueue_command(SetRgbTargetMode(target=self.target, mode=mode))

    def _on_slider_moved(self) -> None:
        if self._syncing or self._locked_by_link:
            return
        r, g, b = int(self._r_var.get()), int(self._g_var.get()), int(self._b_var.get())
        hex_str = format_rgb_hex(r, g, b)
        self._swatch.configure(fg_color=hex_str)
        self._hex_entry.delete(0, "end")
        self._hex_entry.insert(0, hex_str)
        if self._color_debouncer.should_emit():
            self.store.enqueue_command(SetRgbTargetColor(target=self.target, r=r, g=g, b=b))

    def _on_apply_hex(self) -> None:
        if self._syncing or self._locked_by_link:
            return
        try:
            r, g, b = validate_rgb_hex(self._hex_entry.get())
        except ValueError as exc:
            self._color_feedback.configure(text=str(exc), text_color=COLORS["status_error"])
            return
        self._syncing = True
        try:
            self._r_var.set(r)
            self._g_var.set(g)
            self._b_var.set(b)
            self._swatch.configure(fg_color=format_rgb_hex(r, g, b))
        finally:
            self._syncing = False
        self._color_feedback.configure(
            text=f"Cor {format_rgb_hex(r, g, b)} enviada.",
            text_color=COLORS["status_ok"],
        )
        self.store.enqueue_command(SetRgbTargetColor(target=self.target, r=r, g=g, b=b))

    def _on_apply_gradient(self) -> None:
        if self._syncing or self._locked_by_link:
            return
        try:
            t_min, t_max = validate_gradient_range(
                self._tmin_entry.get(),
                self._tmax_entry.get(),
            )
        except ValueError as exc:
            self._grad_feedback.configure(text=str(exc), text_color=COLORS["status_error"])
            return
        self._grad_feedback.configure(
            text=f"Faixa aplicada: {t_min:g} °C → {t_max:g} °C",
            text_color=COLORS["status_ok"],
        )
        self.store.enqueue_command(
            SetRgbTargetGradient(target=self.target, t_min=t_min, t_max=t_max)
        )

    def _on_effect_selected(self, effect_name: str) -> None:
        if self._syncing or self._locked_by_link:
            return
        if effect_name and effect_name in self._available_modes:
            self.store.enqueue_command(SetRgbTargetEffect(target=self.target, effect=effect_name))

    def _on_turn_off_target(self) -> None:
        if self._locked_by_link:
            return
        self.store.enqueue_command(SetRgbTargetMode(target=self.target, mode="off"))

    def refresh_card(self, target_cfg: dict[str, Any], *, locked_by_link: bool) -> None:
        """Sincroniza dispositivo detectado, status e config ativa sem loops de feedback."""
        palette = get_palette()
        self.configure(fg_color=palette["bg_card"], border_color=palette["border"])

        grouped = self.store.get_rgb_devices_by_target()
        devices = grouped.get(self.target, [])
        target_health_map = self.store.get_rgb_target_health()
        global_rgb_health = self.store.get_health("rgb")
        t_health = target_health_map.get(self.target, global_rgb_health)

        if devices:
            names = ", ".join(str(d.get("name", "Desconhecido")) for d in devices)
            self._device_label.configure(text=names, text_color=palette["text_secondary"])
            self._missing_banner.grid_remove()
            modes_seen: list[str] = []
            for d in devices:
                for m in d.get("modes", ()):
                    m_str = str(m)
                    if m_str not in modes_seen:
                        modes_seen.append(m_str)
            if modes_seen and modes_seen != self._available_modes:
                self._available_modes = modes_seen
                self._effect_menu.configure(values=modes_seen)
        else:
            self._device_label.configure(
                text="Nenhum dispositivo detectado",
                text_color=palette["text_muted"],
            )
            self._missing_banner.grid()

        if t_health is not None:
            status_text = (
                "OK"
                if t_health.status == BackendStatus.OK
                else "Ausente" if t_health.status == BackendStatus.DISCONNECTED else "Erro"
            )
            self._status_badge.configure(
                text=status_text,
                fg_color=status_color(t_health.status),
            )

        if locked_by_link != self._locked_by_link:
            self._locked_by_link = locked_by_link
            self._set_controls_state(locked_by_link)
            if locked_by_link:
                self._sync_banner.grid()
            else:
                self._sync_banner.grid_remove()

        applied = self.store.get_rgb_target_colors().get(self.target)
        if applied is not None:
            self._applied_label.configure(
                text=f"Cor aplicada: {format_rgb_hex(*applied)} ({applied[0]}, {applied[1]}, {applied[2]})"
            )
        else:
            self._applied_label.configure(text="Cor aplicada: —")

        mode = str(target_cfg.get("mode", "static"))
        color = tuple(int(c) for c in target_cfg.get("color", [0, 120, 255]))
        grad = tuple(float(v) for v in target_cfg.get("gradient", [40.0, 85.0]))
        effect = target_cfg.get("effect")
        cfg_key = (mode, color, grad, effect)
        if cfg_key == self._last_cfg_key:
            return

        self._syncing = True
        try:
            label = TARGET_MODE_LABELS.get(mode, TARGET_MODE_LABELS["static"])
            self._mode_var.set(label)
            self._r_var.set(color[0])
            self._g_var.set(color[1])
            self._b_var.set(color[2])
            hex_str = format_rgb_hex(*color)
            self._swatch.configure(fg_color=hex_str)
            self._hex_entry.delete(0, "end")
            self._hex_entry.insert(0, hex_str)
            self._tmin_entry.delete(0, "end")
            self._tmin_entry.insert(0, f"{grad[0]:g}")
            self._tmax_entry.delete(0, "end")
            self._tmax_entry.insert(0, f"{grad[1]:g}")
            if isinstance(effect, str) and effect in self._available_modes:
                self._effect_var.set(effect)
            self._update_mode_sections(mode)
            self._last_cfg_key = cfg_key
        finally:
            self._syncing = False


class LightingPanel(Panel):
    """Aba Iluminação com cartões independentes (GPU e RAM) e sincronização opcional."""

    title: str = "Iluminação"

    def __init__(self, master: Any, store: StateStore, **kwargs: Any) -> None:
        super().__init__(master, store, fg_color="transparent", **kwargs)
        self._syncing = False
        self._link_var = ctk.BooleanVar(value=False)
        self._stacked = False

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Cabeçalho com interruptor Sincronizar GPU e RAM
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Iluminação",
            font=FONTS["page_title"],
            text_color=COLORS["text_primary"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self._link_switch = ctk.CTkSwitch(
            header,
            text="Sincronizar GPU e RAM",
            variable=self._link_var,
            onvalue=True,
            offvalue=False,
            command=self._on_link_toggled,
        )
        self._link_switch.grid(row=0, column=1, sticky="e")

        # Área rolável com os dois cartões
        self._scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self._scroll.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self._scroll.grid_columnconfigure(0, weight=1)
        self._scroll.grid_columnconfigure(1, weight=1)

        self.gpu_card = _RgbTargetCard(self._scroll, self.store, target="gpu")
        self.ram_card = _RgbTargetCard(self._scroll, self.store, target="ram")
        self._layout_cards(stacked=False)
        self.bind("<Configure>", self._on_resize)

    def _layout_cards(self, *, stacked: bool) -> None:
        self._stacked = stacked
        self.gpu_card.grid_forget()
        self.ram_card.grid_forget()
        if stacked:
            self._scroll.grid_columnconfigure(0, weight=1)
            self._scroll.grid_columnconfigure(1, weight=0)
            self.gpu_card.grid(row=0, column=0, sticky="ew", padx=4, pady=(0, 10))
            self.ram_card.grid(row=1, column=0, sticky="ew", padx=4, pady=(0, 10))
        else:
            self._scroll.grid_columnconfigure(0, weight=1)
            self._scroll.grid_columnconfigure(1, weight=1)
            self.gpu_card.grid(row=0, column=0, sticky="nsew", padx=(4, 6), pady=(0, 10))
            self.ram_card.grid(row=0, column=1, sticky="nsew", padx=(6, 4), pady=(0, 10))

    def _on_resize(self, event: Any) -> None:
        want_stacked = int(getattr(event, "width", 900)) < 760
        if want_stacked != self._stacked:
            self._layout_cards(stacked=want_stacked)

    def _on_link_toggled(self) -> None:
        if self._syncing:
            return
        self.store.enqueue_command(SetRgbLink(linked=bool(self._link_var.get())))

    def refresh(self) -> None:
        """Sincroniza interruptor de vínculo e cartões GPU/RAM a partir do StateStore."""
        cfg = self.store.get_config()
        rgb_cfg = getattr(cfg, "rgb", None)
        if not isinstance(rgb_cfg, dict):
            rgb_cfg = {
                "linked": False,
                "gpu": {"mode": "static", "color": [0, 120, 255], "gradient": [40.0, 85.0]},
                "ram": {"mode": "static", "color": [255, 0, 80], "gradient": [30.0, 70.0]},
            }

        linked = bool(rgb_cfg.get("linked", False))
        if bool(self._link_var.get()) != linked:
            self._syncing = True
            try:
                self._link_var.set(linked)
            finally:
                self._syncing = False

        gpu_cfg = dict(rgb_cfg.get("gpu", {}))
        ram_cfg = gpu_cfg if linked else dict(rgb_cfg.get("ram", {}))
        self.gpu_card.refresh_card(gpu_cfg, locked_by_link=False)
        self.ram_card.refresh_card(ram_cfg, locked_by_link=linked)


__all__ = ["LightingPanel"]
