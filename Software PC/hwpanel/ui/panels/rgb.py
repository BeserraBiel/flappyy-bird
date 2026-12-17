"""Painel de controle RGB (modos, cor fixa, gradiente térmico e dispositivos)."""

from __future__ import annotations

import logging
import math
import time
import tkinter as tk
from collections.abc import Callable
from typing import Any

import customtkinter as ctk

from core.commands import SetGradientRange, SetRgbColor, SetRgbMode
from core.models import BackendStatus
from core.state import StateStore
from ui.panel_base import Panel

logger = logging.getLogger(__name__)

_MODE_LABEL_TO_KEY: dict[str, str] = {
    "Desligado": "off",
    "Cor fixa": "static",
    "Gradiente por temperatura": "temp_gradient",
}
_MODE_KEY_TO_LABEL: dict[str, str] = {v: k for k, v in _MODE_LABEL_TO_KEY.items()}

GRADIENT_MIN_TEMP_C = 0.0
GRADIENT_MAX_TEMP_C = 120.0


class Debouncer:
    """Controla a cadência máxima de envio de comandos contínuos (ex.: sliders RGB)."""

    def __init__(
        self,
        min_interval_ms: float = 150.0,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(min_interval_ms, bool) or not math.isfinite(min_interval_ms):
            raise ValueError("min_interval_ms deve ser um número finito >= 0.")
        if min_interval_ms < 0.0:
            raise ValueError("min_interval_ms não pode ser negativo.")
        self._min_interval_s = float(min_interval_ms) / 1000.0
        self._clock_fn = clock_fn
        self._last_dispatch_s: float | None = None

    @property
    def min_interval_ms(self) -> float:
        """Intervalo mínimo entre disparos em milissegundos."""
        return self._min_interval_s * 1000.0

    def remaining_ms(self) -> float:
        """Tempo restante em ms até o próximo disparo permitido (0.0 se liberado)."""
        if self._last_dispatch_s is None:
            return 0.0
        elapsed = self._clock_fn() - self._last_dispatch_s
        remaining = self._min_interval_s - elapsed
        return max(0.0, remaining * 1000.0)

    def should_dispatch(self) -> bool:
        """Retorna ``True`` e registra o instante se o intervalo mínimo foi respeitado."""
        now = self._clock_fn()
        if (
            self._last_dispatch_s is None
            or (now - self._last_dispatch_s) + 1e-9 >= self._min_interval_s
        ):
            self._last_dispatch_s = now
            return True
        return False

    def call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> bool:
        """Executa ``fn(*args, **kwargs)`` somente se o intervalo mínimo foi atingido."""
        if not self.should_dispatch():
            return False
        fn(*args, **kwargs)
        return True

    def reset(self) -> None:
        """Limpa o registro de último disparo, liberando o próximo imediatamente."""
        self._last_dispatch_s = None


def format_rgb_hex(r: int, g: int, b: int) -> str:
    """Formata canais ``(r, g, b)`` no formato hexadecimal ``#RRGGBB``."""
    cr = max(0, min(255, int(r)))
    cg = max(0, min(255, int(g)))
    cb = max(0, min(255, int(b)))
    return f"#{cr:02X}{cg:02X}{cb:02X}"


def validate_rgb_hex(hex_str: str) -> tuple[int, int, int]:
    """Valida cor hexadecimal ``#RRGGBB`` ou ``RRGGBB`` e retorna ``(r, g, b)``."""
    if not isinstance(hex_str, str):
        raise ValueError("Informe uma cor hexadecimal no formato #RRGGBB.")
    cleaned = hex_str.strip()
    if cleaned.startswith("#"):
        cleaned = cleaned[1:]
    if len(cleaned) != 6:
        raise ValueError("Cor hexadecimal inválida. Use 6 dígitos no formato #RRGGBB.")
    try:
        r = int(cleaned[0:2], 16)
        g = int(cleaned[2:4], 16)
        b = int(cleaned[4:6], 16)
    except ValueError as exc:
        raise ValueError("Cor hexadecimal contém caracteres inválidos (use 0-9 e A-F).") from exc
    return (r, g, b)


def validate_gradient_range(t_min_raw: str, t_max_raw: str) -> tuple[float, float]:
    """Valida limites térmicos ``(t_min, t_max)`` em °C para o gradiente RGB."""
    if not isinstance(t_min_raw, str) or not isinstance(t_max_raw, str):
        raise ValueError("Informe as temperaturas mínima e máxima em °C.")
    s_min = t_min_raw.strip().replace(",", ".")
    s_max = t_max_raw.strip().replace(",", ".")
    if not s_min or not s_max:
        raise ValueError("Preencha as temperaturas mínima e máxima antes de aplicar.")

    try:
        t_min = float(s_min)
        t_max = float(s_max)
    except ValueError as exc:
        raise ValueError("As temperaturas devem ser números válidos (ex.: 40 e 85).") from exc

    if not (math.isfinite(t_min) and math.isfinite(t_max)):
        raise ValueError("As temperaturas devem ser números finitos.")

    if t_min < GRADIENT_MIN_TEMP_C or t_max > GRADIENT_MAX_TEMP_C or t_min > GRADIENT_MAX_TEMP_C:
        raise ValueError(
            f"As temperaturas devem estar entre {GRADIENT_MIN_TEMP_C:.0f} °C "
            f"e {GRADIENT_MAX_TEMP_C:.0f} °C."
        )
    if t_max < GRADIENT_MIN_TEMP_C:
        raise ValueError(
            f"As temperaturas devem estar entre {GRADIENT_MIN_TEMP_C:.0f} °C "
            f"e {GRADIENT_MAX_TEMP_C:.0f} °C."
        )
    if t_min >= t_max:
        raise ValueError("A temperatura mínima deve ser estritamente menor que a máxima.")

    return (t_min, t_max)


def compute_gradient_preview_colors(steps: int = 24) -> list[str]:
    """Gera paleta linear azul (frio) → vermelho (quente) em ``#RRGGBB``."""
    if isinstance(steps, bool) or not isinstance(steps, int) or steps < 2:
        raise ValueError("steps deve ser um inteiro >= 2.")
    colors: list[str] = []
    denom = float(steps - 1)
    for idx in range(steps):
        ratio = idx / denom
        r = round(255.0 * ratio)
        b = round(255.0 * (1.0 - ratio))
        colors.append(format_rgb_hex(r, 0, b))
    return colors


class RgbPanel(Panel):
    """Tela de controle de iluminação RGB via comandos para o ``StateStore``."""

    title: str = "RGB"

    def __init__(self, master: Any, store: StateStore, **kwargs: Any) -> None:
        super().__init__(master, store, **kwargs)
        self._syncing = False
        self._last_config_key: tuple[Any, ...] | None = None
        self._last_applied_color: tuple[int, int, int] | None = None
        self._last_sent_color: tuple[int, int, int] | None = None
        self._last_devices_signature: tuple[str, ...] | None = None
        self._color_debouncer = Debouncer(min_interval_ms=150.0)

        self._r_val = 0
        self._g_val = 128
        self._b_val = 255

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
            text="Controle RGB",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).grid(row=0, column=0, sticky="w")

        self._health_badge = ctk.CTkLabel(
            header,
            text="Status: aguardando...",
            corner_radius=6,
            padx=10,
            pady=4,
            fg_color="#3A3F4B",
            text_color="#FFFFFF",
        )
        self._health_badge.grid(row=0, column=1, sticky="e")

        # Card 1: Modo operacional
        mode_card = ctk.CTkFrame(scroll)
        mode_card.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        mode_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            mode_card,
            text="Modo de operação",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))

        self._mode_selector = ctk.CTkSegmentedButton(
            mode_card,
            values=list(_MODE_LABEL_TO_KEY.keys()),
            command=self._on_mode_changed,
        )
        self._mode_selector.set("Gradiente por temperatura")
        self._mode_selector.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 12))

        # Card 2: Cor fixa
        color_card = ctk.CTkFrame(scroll)
        color_card.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        color_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            color_card,
            text="Cor fixa (RGB)",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=12, pady=(10, 8))

        self._color_swatch = ctk.CTkFrame(
            color_card,
            width=64,
            height=64,
            corner_radius=8,
            fg_color=format_rgb_hex(self._r_val, self._g_val, self._b_val),
            border_width=2,
            border_color="#555B66",
        )
        self._color_swatch.grid(row=1, column=0, rowspan=3, padx=(12, 14), pady=4, sticky="n")
        self._color_swatch.grid_propagate(False)

        self._r_label, self._r_slider = self._create_channel_row(
            color_card, row=1, label="R", initial=self._r_val, progress_color="#E04F5F"
        )
        self._g_label, self._g_slider = self._create_channel_row(
            color_card, row=2, label="G", initial=self._g_val, progress_color="#3FB950"
        )
        self._b_label, self._b_slider = self._create_channel_row(
            color_card, row=3, label="B", initial=self._b_val, progress_color="#3B82F6"
        )

        hex_row = ctk.CTkFrame(color_card, fg_color="transparent")
        hex_row.grid(row=4, column=0, columnspan=3, sticky="ew", padx=12, pady=(8, 4))
        hex_row.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(hex_row, text="Hex:").grid(row=0, column=0, padx=(0, 8))
        self._hex_entry = ctk.CTkEntry(hex_row, width=120, placeholder_text="#0080FF")
        self._hex_entry.insert(0, format_rgb_hex(self._r_val, self._g_val, self._b_val))
        self._hex_entry.grid(row=0, column=1, sticky="w")
        self._hex_entry.bind("<Return>", lambda _evt: self._on_apply_hex())

        ctk.CTkButton(
            hex_row,
            text="Aplicar Hex",
            width=110,
            command=self._on_apply_hex,
        ).grid(row=0, column=2, padx=(8, 0))

        self._hex_feedback = ctk.CTkLabel(color_card, text="", text_color="#9AA4B2")
        self._hex_feedback.grid(row=5, column=0, columnspan=3, sticky="w", padx=12, pady=(0, 10))

        # Card 3: Gradiente térmico
        grad_card = ctk.CTkFrame(scroll)
        grad_card.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        grad_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            grad_card,
            text="Gradiente por temperatura (°C)",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))

        range_row = ctk.CTkFrame(grad_card, fg_color="transparent")
        range_row.grid(row=1, column=0, sticky="ew", padx=12, pady=4)

        ctk.CTkLabel(range_row, text="Mín (°C):").grid(row=0, column=0, padx=(0, 6))
        self._tmin_entry = ctk.CTkEntry(range_row, width=80)
        self._tmin_entry.insert(0, "40.0")
        self._tmin_entry.grid(row=0, column=1, padx=(0, 14))

        ctk.CTkLabel(range_row, text="Máx (°C):").grid(row=0, column=2, padx=(0, 6))
        self._tmax_entry = ctk.CTkEntry(range_row, width=80)
        self._tmax_entry.insert(0, "85.0")
        self._tmax_entry.grid(row=0, column=3, padx=(0, 14))

        ctk.CTkButton(
            range_row,
            text="Aplicar faixa",
            width=120,
            command=self._on_apply_gradient_range,
        ).grid(row=0, column=4)

        self._gradient_feedback = ctk.CTkLabel(grad_card, text="", text_color="#9AA4B2")
        self._gradient_feedback.grid(row=2, column=0, sticky="w", padx=12, pady=(2, 6))

        self._gradient_canvas = tk.Canvas(
            grad_card,
            height=24,
            highlightthickness=1,
            highlightbackground="#444C56",
            bg="#1E222A",
        )
        self._gradient_canvas.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 4))
        self._gradient_canvas.bind("<Configure>", lambda _evt: self._draw_gradient_preview())

        axis_row = ctk.CTkFrame(grad_card, fg_color="transparent")
        axis_row.grid(row=4, column=0, sticky="ew", padx=12, pady=(0, 10))
        axis_row.grid_columnconfigure(0, weight=1)
        axis_row.grid_columnconfigure(1, weight=1)

        self._grad_min_label = ctk.CTkLabel(axis_row, text="40.0 °C (Frio)")
        self._grad_min_label.grid(row=0, column=0, sticky="w")
        self._grad_max_label = ctk.CTkLabel(axis_row, text="85.0 °C (Quente)")
        self._grad_max_label.grid(row=0, column=1, sticky="e")

        # Card 4: Estado atual e dispositivos detectados
        info_card = ctk.CTkFrame(scroll)
        info_card.grid(row=4, column=0, sticky="ew", pady=(0, 6))
        info_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            info_card,
            text="Cor ativa e dispositivos detectados",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=12, pady=(10, 6))

        self._applied_swatch = ctk.CTkFrame(
            info_card,
            width=28,
            height=28,
            corner_radius=6,
            fg_color="#22272E",
            border_width=1,
            border_color="#555B66",
        )
        self._applied_swatch.grid(row=1, column=0, padx=(12, 8), pady=(0, 8), sticky="w")
        self._applied_swatch.grid_propagate(False)

        self._applied_color_label = ctk.CTkLabel(
            info_card,
            text="Cor aplicada: indefinida / desligada",
        )
        self._applied_color_label.grid(row=1, column=1, sticky="w", padx=(0, 12), pady=(0, 8))

        self._devices_box = ctk.CTkTextbox(info_card, height=96, activate_scrollbars=True)
        self._devices_box.grid(row=2, column=0, columnspan=2, sticky="ew", padx=12, pady=(0, 12))
        self._devices_box.insert("1.0", "Nenhum dispositivo RGB detectado.")
        self._devices_box.configure(state="disabled")

    def _create_channel_row(
        self,
        parent: Any,
        *,
        row: int,
        label: str,
        initial: int,
        progress_color: str,
    ) -> tuple[ctk.CTkLabel, ctk.CTkSlider]:
        val_label = ctk.CTkLabel(parent, text=f"{label}: {initial:3d}", width=64, anchor="w")
        val_label.grid(row=row, column=2, padx=(8, 12), pady=3, sticky="e")

        slider = ctk.CTkSlider(
            parent,
            from_=0,
            to=255,
            number_of_steps=255,
            progress_color=progress_color,
            command=lambda _v: self._on_slider_moved(),
        )
        slider.set(initial)
        slider.grid(row=row, column=1, sticky="ew", pady=3)
        slider.bind("<ButtonRelease-1>", lambda _evt: self._on_slider_released())
        return val_label, slider

    def _draw_gradient_preview(self) -> None:
        width = max(int(self._gradient_canvas.winfo_width()), 240)
        height = max(int(self._gradient_canvas.winfo_height()), 24)
        self._gradient_canvas.delete("all")
        colors = compute_gradient_preview_colors(steps=48)
        step_w = width / len(colors)
        for idx, color_hex in enumerate(colors):
            x0 = int(idx * step_w)
            x1 = int((idx + 1) * step_w) + 1
            self._gradient_canvas.create_rectangle(x0, 0, x1, height, fill=color_hex, outline="")

    def _update_color_preview_widgets(self, r: int, g: int, b: int) -> None:
        self._r_val, self._g_val, self._b_val = r, g, b
        hex_str = format_rgb_hex(r, g, b)
        self._r_label.configure(text=f"R: {r:3d}")
        self._g_label.configure(text=f"G: {g:3d}")
        self._b_label.configure(text=f"B: {b:3d}")
        self._color_swatch.configure(fg_color=hex_str)
        self._hex_entry.delete(0, "end")
        self._hex_entry.insert(0, hex_str)

    def _on_mode_changed(self, selected_label: str) -> None:
        if self._syncing:
            return
        mode = _MODE_LABEL_TO_KEY.get(selected_label)
        if mode is None:
            return
        self.store.enqueue_command(SetRgbMode(mode=mode))

    def _on_slider_moved(self) -> None:
        if self._syncing:
            return
        r = int(round(self._r_slider.get()))
        g = int(round(self._g_slider.get()))
        b = int(round(self._b_slider.get()))
        self._update_color_preview_widgets(r, g, b)
        self._hex_feedback.configure(text="", text_color="#9AA4B2")
        color = (r, g, b)
        if self._color_debouncer.should_dispatch():
            self._last_sent_color = color
            self.store.enqueue_command(SetRgbColor(r=r, g=g, b=b))

    def _on_slider_released(self) -> None:
        if self._syncing:
            return
        color = (self._r_val, self._g_val, self._b_val)
        if color != self._last_sent_color:
            self._last_sent_color = color
            self._color_debouncer.reset()
            self._color_debouncer.should_dispatch()
            self.store.enqueue_command(SetRgbColor(r=color[0], g=color[1], b=color[2]))

    def _on_apply_hex(self) -> None:
        if self._syncing:
            return
        try:
            r, g, b = validate_rgb_hex(self._hex_entry.get())
        except ValueError as exc:
            self._hex_feedback.configure(text=str(exc), text_color="#F87171")
            return

        self._syncing = True
        try:
            self._r_slider.set(r)
            self._g_slider.set(g)
            self._b_slider.set(b)
            self._update_color_preview_widgets(r, g, b)
        finally:
            self._syncing = False

        self._last_sent_color = (r, g, b)
        self._color_debouncer.reset()
        self.store.enqueue_command(SetRgbColor(r=r, g=g, b=b))
        self._hex_feedback.configure(
            text=f"Cor {format_rgb_hex(r, g, b)} enviada.",
            text_color="#4ADE80",
        )

    def _on_apply_gradient_range(self) -> None:
        if self._syncing:
            return
        try:
            t_min, t_max = validate_gradient_range(
                self._tmin_entry.get(),
                self._tmax_entry.get(),
            )
        except ValueError as exc:
            self._gradient_feedback.configure(text=str(exc), text_color="#F87171")
            return

        self._grad_min_label.configure(text=f"{t_min:.1f} °C (Frio)")
        self._grad_max_label.configure(text=f"{t_max:.1f} °C (Quente)")
        self.store.enqueue_command(SetGradientRange(t_min=t_min, t_max=t_max))
        self._gradient_feedback.configure(
            text=f"Faixa aplicada: {t_min:.1f} °C → {t_max:.1f} °C.",
            text_color="#4ADE80",
        )

    def _refresh_health_badge(self) -> None:
        health = self.store.get_health("rgb")
        if health is None:
            self._health_badge.configure(text="Status: desconhecido", fg_color="#3A3F4B")
            return
        status_colors = {
            BackendStatus.OK: "#1F6F43",
            BackendStatus.STARTING: "#9A6700",
            BackendStatus.DISCONNECTED: "#8A4B08",
            BackendStatus.ERROR: "#B91C1C",
        }
        msg = f" — {health.message}" if health.message else ""
        self._health_badge.configure(
            text=f"RGB: {health.status.value.upper()}{msg}",
            fg_color=status_colors.get(health.status, "#3A3F4B"),
        )

    def _refresh_config_widgets(self) -> None:
        cfg = self.store.get_config()
        if cfg is None:
            return
        config_key = (
            cfg.rgb_mode,
            tuple(cfg.rgb_static_color),
            float(cfg.rgb_temp_min),
            float(cfg.rgb_temp_max),
        )
        if config_key == self._last_config_key:
            return

        self._syncing = True
        try:
            mode_label = _MODE_KEY_TO_LABEL.get(cfg.rgb_mode, "Gradiente por temperatura")
            self._mode_selector.set(mode_label)

            r, g, b = cfg.rgb_static_color
            self._r_slider.set(r)
            self._g_slider.set(g)
            self._b_slider.set(b)
            self._update_color_preview_widgets(r, g, b)
            self._last_sent_color = (r, g, b)

            self._tmin_entry.delete(0, "end")
            self._tmin_entry.insert(0, f"{cfg.rgb_temp_min:.1f}")
            self._tmax_entry.delete(0, "end")
            self._tmax_entry.insert(0, f"{cfg.rgb_temp_max:.1f}")
            self._grad_min_label.configure(text=f"{cfg.rgb_temp_min:.1f} °C (Frio)")
            self._grad_max_label.configure(text=f"{cfg.rgb_temp_max:.1f} °C (Quente)")
            self._last_config_key = config_key
        finally:
            self._syncing = False

    def _refresh_applied_color_and_devices(self) -> None:
        applied = self.store.get_rgb_color()
        if applied != self._last_applied_color:
            self._last_applied_color = applied
            if applied is None:
                self._applied_swatch.configure(fg_color="#22272E")
                self._applied_color_label.configure(text="Cor aplicada: indefinida / desligada")
            else:
                r, g, b = applied
                hex_str = format_rgb_hex(r, g, b)
                self._applied_swatch.configure(fg_color=hex_str)
                self._applied_color_label.configure(
                    text=f"Cor aplicada: {hex_str}  (R={r}, G={g}, B={b})"
                )

        devices = self.store.get_rgb_devices()
        lines: list[str] = []
        for idx, dev in enumerate(devices, start=1):
            name = str(dev.get("name", f"Dispositivo {idx}"))
            dev_type = dev.get("type")
            leds = dev.get("leds")
            extra_parts: list[str] = []
            if dev_type:
                extra_parts.append(str(dev_type))
            if leds is not None:
                extra_parts.append(f"{leds} LEDs")
            suffix = f" ({', '.join(extra_parts)})" if extra_parts else ""
            lines.append(f"{idx}. {name}{suffix}")

        signature = tuple(lines)
        if signature != self._last_devices_signature:
            self._last_devices_signature = signature
            text = "\n".join(lines) if lines else "Nenhum dispositivo RGB detectado."
            self._devices_box.configure(state="normal")
            self._devices_box.delete("1.0", "end")
            self._devices_box.insert("1.0", text)
            self._devices_box.configure(state="disabled")

    def refresh(self) -> None:
        """Atualiza status, config, cor aplicada e lista de dispositivos a partir do StateStore."""
        self._refresh_health_badge()
        self._refresh_config_widgets()
        self._refresh_applied_color_and_devices()


__all__ = [
    "Debouncer",
    "GRADIENT_MAX_TEMP_C",
    "GRADIENT_MIN_TEMP_C",
    "RgbPanel",
    "compute_gradient_preview_colors",
    "format_rgb_hex",
    "validate_gradient_range",
    "validate_rgb_hex",
]
