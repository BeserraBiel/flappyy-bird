"""Aba Início (Overview): grade responsiva de cartões com sparklines + histórico CPU × GPU."""

from __future__ import annotations

import tkinter as tk
from collections import deque
from typing import Any

import customtkinter as ctk

from core.alerts import ALERT_LEVEL_CRITICAL, ALERT_LEVEL_WARN
from core.models import BackendStatus, OverviewExtras, Snapshot
from core.state import StateStore
from ui.panel_base import Panel
from ui.theme import (
    COLORS,
    FONTS,
    PLACEHOLDER,
    MetricHistoryBuffer,
    format_gb,
    format_mhz,
    format_percent,
    format_temp,
    format_timestamp,
    format_watts,
    get_palette,
    normalize_ratio,
)

CHART_TEMP_MIN = 20.0
CHART_TEMP_MAX = 100.0
CHART_GRID_LEVELS: tuple[int, ...] = (20, 40, 60, 80, 100)


class _SparklineCard(ctk.CTkFrame):
    """Cartão compacto estilo PC Hardware Monitor com valor grande, sparkline e clique -> Hardware."""

    def __init__(
        self,
        master: Any,
        *,
        card_key: str,
        icon: str,
        title: str,
        metric_caption: str,
        line_color: str,
        focus_query: str,
        on_click: Any,
        has_bar: bool = False,
    ) -> None:
        super().__init__(
            master,
            fg_color=COLORS["bg_card"],
            border_color=COLORS["border"],
            border_width=1,
            corner_radius=12,
            cursor="hand2",
        )
        self.card_key = card_key
        self.line_color = line_color
        self.focus_query = focus_query
        self._on_click = on_click
        self._samples: deque[float] = deque(maxlen=240)
        self._visible = True

        self.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 2))
        top.grid_columnconfigure(0, weight=1)

        self._title_lbl = ctk.CTkLabel(
            top,
            text=f"{icon}  {title}",
            font=FONTS["body_bold"],
            text_color=COLORS["text_primary"],
            anchor="w",
        )
        self._title_lbl.grid(row=0, column=0, sticky="w")

        self._alert_badge = ctk.CTkLabel(
            top,
            text="",
            font=FONTS["small"],
            text_color="#FFFFFF",
            fg_color=COLORS["status_error"],
            corner_radius=6,
            padx=6,
            pady=1,
        )
        self._alert_badge.grid(row=0, column=1, sticky="e")
        self._alert_badge.grid_remove()

        self._big_val = ctk.CTkLabel(
            self,
            text=PLACEHOLDER,
            font=ctk.CTkFont(family="Segoe UI", size=26, weight="bold"),
            text_color=line_color,
            anchor="w",
        )
        self._big_val.grid(row=1, column=0, sticky="w", padx=12, pady=(0, 0))

        self._caption_lbl = ctk.CTkLabel(
            self,
            text=metric_caption,
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        )
        self._caption_lbl.grid(row=2, column=0, sticky="w", padx=12, pady=(0, 4))

        self._bar: ctk.CTkProgressBar | None = None
        if has_bar:
            self._bar = ctk.CTkProgressBar(
                self,
                height=6,
                corner_radius=3,
                fg_color=COLORS["progress_track"],
                progress_color=line_color,
            )
            self._bar.set(0.0)
            self._bar.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 4))

        self._spark = tk.Canvas(
            self,
            height=36,
            bg=COLORS["chart_bg"],
            highlightthickness=0,
            bd=0,
        )
        self._spark.grid(row=4, column=0, sticky="ew", padx=12, pady=(2, 4))
        self._spark.bind("<Configure>", lambda _e: self._draw_sparkline())

        self._secondary_lbl = ctk.CTkLabel(
            self,
            text=PLACEHOLDER,
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            justify="left",
            anchor="w",
        )
        self._secondary_lbl.grid(row=5, column=0, sticky="ew", padx=12, pady=(0, 10))

        for w in (
            self,
            top,
            self._title_lbl,
            self._big_val,
            self._caption_lbl,
            self._spark,
            self._secondary_lbl,
        ):
            w.bind("<Button-1>", lambda _e: self._on_click(self.focus_query))

    def set_title(self, icon: str, title: str) -> None:
        self._title_lbl.configure(text=f"{icon}  {title}")

    def update_card(
        self,
        *,
        big_text: str,
        secondary_text: str,
        sample_val: float | None,
        bar_ratio: float | None = None,
        alert_level: str = "normal",
    ) -> None:
        palette = get_palette()
        if alert_level == ALERT_LEVEL_CRITICAL:
            b_col = palette["status_error"]
            b_w = 2
            self._alert_badge.configure(text="CRÍTICO", fg_color=palette["status_error"])
            self._alert_badge.grid()
        elif alert_level == ALERT_LEVEL_WARN:
            b_col = palette["status_disconnected"]
            b_w = 2
            self._alert_badge.configure(text="AVISO", fg_color=palette["status_disconnected"])
            self._alert_badge.grid()
        else:
            b_col = palette["border"]
            b_w = 1
            self._alert_badge.grid_remove()

        self.configure(fg_color=palette["bg_card"], border_color=b_col, border_width=b_w)
        self._title_lbl.configure(text_color=palette["text_primary"])
        self._caption_lbl.configure(text_color=palette["text_muted"])
        self._secondary_lbl.configure(text=secondary_text, text_color=palette["text_secondary"])
        self._big_val.configure(text=big_text)

        if self._bar is not None and bar_ratio is not None:
            self._bar.set(bar_ratio)

        if sample_val is not None:
            self._samples.append(float(sample_val))
        self._draw_sparkline()

    def _draw_sparkline(self) -> None:
        palette = get_palette()
        c = self._spark
        c.configure(bg=palette["chart_bg"])
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 20 or h < 10:
            return
        c.delete("all")
        pts = list(self._samples)
        if len(pts) < 2:
            c.create_line(2, h - 4, w - 2, h - 4, fill=palette["chart_grid"], width=1)
            return
        lo = min(pts)
        hi = max(pts)
        span = max(5.0, hi - lo)
        base = lo - span * 0.1
        top_v = hi + span * 0.1
        denom = max(1.0, top_v - base)
        coords: list[float] = []
        n = len(pts)
        for i, v in enumerate(pts):
            x = 2.0 + (i / (n - 1)) * (w - 4.0)
            ratio = max(0.0, min(1.0, (v - base) / denom))
            y = 3.0 + (h - 6.0) * (1.0 - ratio)
            coords.extend((x, y))
        c.create_line(*coords, fill=self.line_color, width=2, smooth=True)


class DashboardPanel(Panel):
    """Página inicial Overview: aviso de saúde de sensores, grade responsiva com sparklines e gráfico."""

    title: str = "Início"

    def __init__(self, master: Any, store: StateStore, **kwargs: Any) -> None:
        super().__init__(master, store, fg_color="transparent", **kwargs)
        self.history = MetricHistoryBuffer(max_points=300)
        self._cols = 3

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Banner discreto de aviso quando health dos sensores != OK
        self._sensor_warn_banner = ctk.CTkFrame(
            self,
            fg_color="#5C2D0C",
            border_color="#D97706",
            border_width=1,
            corner_radius=8,
        )
        self._sensor_warn_banner.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 0))
        self._sensor_warn_banner.grid_columnconfigure(0, weight=1)
        self._sensor_warn_lbl = ctk.CTkLabel(
            self._sensor_warn_banner,
            text="",
            font=FONTS["small"],
            text_color="#FEF3C7",
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self._sensor_warn_lbl.grid(row=0, column=0, sticky="w", padx=12, pady=6)
        self._sensor_warn_banner.grid_remove()

        self._scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self._scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=6)
        self._scroll.grid_columnconfigure(0, weight=1)

        self._build_sub_header()
        self._build_cards()
        self._build_history_chart()
        self.bind("<Configure>", self._on_resize)

    def _build_sub_header(self) -> None:
        bar = ctk.CTkFrame(self._scroll, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=6, pady=(2, 6))
        bar.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            bar,
            text="Visão Geral do Sistema (clique em um cartão para abrir seus sensores)",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self._lbl_rgb_indicator = ctk.CTkLabel(
            bar,
            text="RGB: —",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="e",
        )
        self._lbl_rgb_indicator.grid(row=0, column=1, padx=(0, 12))

        self._lbl_updated = ctk.CTkLabel(
            bar,
            text=f"Última leitura: {PLACEHOLDER}",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="e",
        )
        self._lbl_updated.grid(row=0, column=2, sticky="e")

    def _build_cards(self) -> None:
        self._grid_frame = ctk.CTkFrame(self._scroll, fg_color="transparent")
        self._grid_frame.grid(row=1, column=0, sticky="ew")

        self._card_cpu = _SparklineCard(
            self._grid_frame,
            card_key="cpu",
            icon="⚙",
            title="CPU • Ryzen 7 5700G",
            metric_caption="Carga Total da CPU",
            line_color=COLORS["chart_cpu"],
            focus_query="Ryzen",
            on_click=self._jump_to_hardware,
            has_bar=True,
        )
        self._card_gpu = _SparklineCard(
            self._grid_frame,
            card_key="gpu",
            icon="🎮",
            title="GPU • Radeon RX 7600",
            metric_caption="Temperatura GPU Core",
            line_color=COLORS["chart_gpu"],
            focus_query="RX 7600",
            on_click=self._jump_to_hardware,
            has_bar=True,
        )
        self._card_igpu = _SparklineCard(
            self._grid_frame,
            card_key="igpu",
            icon="🖥",
            title="iGPU • Radeon Vega",
            metric_caption="Carga GPU Integrada",
            line_color="#34D399",
            focus_query="Radeon",
            on_click=self._jump_to_hardware,
            has_bar=True,
        )
        self._card_ram = _SparklineCard(
            self._grid_frame,
            card_key="ram",
            icon="🧠",
            title="Memória RAM",
            metric_caption="Uso de Memória Física",
            line_color="#A78BFA",
            focus_query="Memory",
            on_click=self._jump_to_hardware,
            has_bar=True,
        )
        self._card_storage = _SparklineCard(
            self._grid_frame,
            card_key="storage",
            icon="💾",
            title="Armazenamento",
            metric_caption="Unidade Mais Cheia",
            line_color="#FBBF24",
            focus_query="Storage",
            on_click=self._jump_to_hardware,
            has_bar=True,
        )
        self._card_net = _SparklineCard(
            self._grid_frame,
            card_key="net",
            icon="🌐",
            title="Rede",
            metric_caption="Download Atual",
            line_color="#38BDF8",
            focus_query="Network",
            on_click=self._jump_to_hardware,
            has_bar=False,
        )
        self._card_battery = _SparklineCard(
            self._grid_frame,
            card_key="battery",
            icon="🔋",
            title="Bateria",
            metric_caption="Nível de Carga",
            line_color="#4ADE80",
            focus_query="Battery",
            on_click=self._jump_to_hardware,
            has_bar=True,
        )

        self._active_cards: list[_SparklineCard] = [
            self._card_cpu,
            self._card_gpu,
            self._card_ram,
        ]
        self._relayout_grid()

    def _jump_to_hardware(self, query: str) -> None:
        self.store.request_hardware_focus(query)
        top = self.winfo_toplevel()
        if hasattr(top, "select_panel"):
            top.select_panel("hardware")

    def _on_resize(self, event: Any) -> None:
        w = int(getattr(event, "width", 960))
        cols = 2 if w < 740 else (3 if w < 1120 else 4)
        if cols != self._cols:
            self._cols = cols
            self._relayout_grid()

    def _relayout_grid(self) -> None:
        for child in self._grid_frame.winfo_children():
            child.grid_forget()
        for c in range(4):
            self._grid_frame.grid_columnconfigure(c, weight=1 if c < self._cols else 0)
        for idx, card in enumerate(self._active_cards):
            r = idx // self._cols
            c = idx % self._cols
            card.grid(row=r, column=c, sticky="nsew", padx=5, pady=5)

    def _build_history_chart(self) -> None:
        chart_card = ctk.CTkFrame(
            self._scroll,
            fg_color=COLORS["bg_card"],
            border_color=COLORS["border"],
            border_width=1,
            corner_radius=12,
        )
        chart_card.grid(row=2, column=0, sticky="ew", padx=5, pady=(8, 12))
        chart_card.grid_columnconfigure(0, weight=1)
        self._chart_card = chart_card

        top_bar = ctk.CTkFrame(chart_card, fg_color="transparent")
        top_bar.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 4))
        top_bar.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            top_bar,
            text="Histórico Térmico CPU × GPU (últimos 2–5 min)",
            font=FONTS["section_title"],
            text_color=COLORS["text_primary"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        legend = ctk.CTkFrame(top_bar, fg_color="transparent")
        legend.grid(row=0, column=1, sticky="e")
        ctk.CTkLabel(
            legend, text="● CPU Temp", font=FONTS["small"], text_color=COLORS["chart_cpu"]
        ).pack(side="left", padx=(0, 12))
        ctk.CTkLabel(
            legend, text="● GPU Temp", font=FONTS["small"], text_color=COLORS["chart_gpu"]
        ).pack(side="left")

        self._canvas = tk.Canvas(
            chart_card,
            bg=COLORS["chart_bg"],
            highlightthickness=0,
            bd=0,
            height=190,
        )
        self._canvas.grid(row=1, column=0, sticky="ew", padx=14, pady=(4, 14))
        self._canvas.bind("<Configure>", lambda _event: self._redraw_chart())

    def _card_alert_map(self) -> dict[str, str]:
        levels: dict[str, str] = {}
        for a in self.store.get_active_alerts():
            cur = levels.get(a.card, "normal")
            if a.level == ALERT_LEVEL_CRITICAL or cur != ALERT_LEVEL_CRITICAL:
                levels[a.card] = a.level
        return levels

    def refresh(self) -> None:
        """Atualiza banner de saúde, cartões com sparklines e gráfico histórico."""
        s_health = self.store.get_health("sensors")
        if s_health is not None and s_health.status != BackendStatus.OK:
            msg = s_health.message or f"status={s_health.status.value}"
            self._sensor_warn_lbl.configure(
                text=f"Aviso de Sensores ({s_health.status.value.upper()}): {msg} (consulte a aba Status)."
            )
            self._sensor_warn_banner.grid()
        else:
            self._sensor_warn_banner.grid_remove()

        rgb_health = self.store.get_health("rgb")
        self._lbl_rgb_indicator.configure(
            text=f"RGB: {rgb_health.status.value.upper()}" if rgb_health else "RGB: —"
        )

        cfg = self.store.get_config()
        unit = str(getattr(cfg, "temp_unit", "C"))
        enable_storage = bool(getattr(cfg, "lhm_enable_storage", False))
        enable_network = bool(getattr(cfg, "lhm_enable_network", False))

        snap: Snapshot | None = self.store.get_snapshot()
        extras: OverviewExtras = self.store.get_overview_extras() or OverviewExtras()
        alert_map = self._card_alert_map()

        # Determina quais cartões dinâmicos aparecem
        wanted: list[_SparklineCard] = [self._card_cpu, self._card_gpu]
        if extras.igpu_name is not None:
            self._card_igpu.set_title("🖥", f"iGPU • {extras.igpu_name}")
            wanted.append(self._card_igpu)
        wanted.append(self._card_ram)
        if enable_storage or extras.storage_used_pct is not None or extras.storage_temp_c is not None:
            wanted.append(self._card_storage)
        if enable_network or extras.net_down_mbps is not None:
            wanted.append(self._card_net)
        if extras.battery_pct is not None:
            wanted.append(self._card_battery)

        if wanted != self._active_cards:
            self._active_cards = wanted
            self._relayout_grid()

        if snap is not None:
            self._lbl_updated.configure(text=f"Última leitura: {format_timestamp(snap.ts)}")
        else:
            self._lbl_updated.configure(text=f"Última leitura: {PLACEHOLDER}")

        # 1. CPU
        cpu_load = snap.cpu_load if snap else None
        cpu_sec = (
            f"Temp: {format_temp(snap.cpu_temp if snap else None, unit=unit)}  •  "
            f"Potência: {format_watts(snap.cpu_power if snap else None)}\n"
            f"Clock: {format_mhz(extras.cpu_clock_mhz)}"
        )
        self._card_cpu.update_card(
            big_text=format_percent(cpu_load),
            secondary_text=cpu_sec,
            sample_val=cpu_load,
            bar_ratio=normalize_ratio(cpu_load, 0.0, 100.0),
            alert_level=alert_map.get("cpu", "normal"),
        )

        # 2. GPU RX 7600
        gpu_temp = snap.gpu_temp if snap else None
        vram_str = (
            f"{extras.gpu_vram_used_gb:.1f}/{extras.gpu_vram_total_gb:.0f} GB"
            if (extras.gpu_vram_used_gb is not None and extras.gpu_vram_total_gb)
            else (format_gb(extras.gpu_vram_used_gb) if extras.gpu_vram_used_gb is not None else PLACEHOLDER)
        )
        gpu_sec = (
            f"Carga: {format_percent(snap.gpu_load if snap else None)}  •  VRAM: {vram_str}\n"
            f"Hotspot: {format_temp(snap.gpu_hotspot if snap else None, unit=unit)}  •  "
            f"{format_watts(snap.gpu_power if snap else None)}  •  {format_mhz(snap.gpu_clock if snap else None)}"
        )
        self._card_gpu.update_card(
            big_text=format_temp(gpu_temp, unit=unit),
            secondary_text=gpu_sec,
            sample_val=gpu_temp,
            bar_ratio=normalize_ratio(gpu_temp, 0.0, 100.0),
            alert_level=alert_map.get("gpu", "normal"),
        )

        # 3. Vega iGPU (se ativa)
        if self._card_igpu in wanted:
            igpu_sec = (
                f"Temp: {format_temp(extras.igpu_temp, unit=unit)}  •  "
                f"VRAM: {format_gb(extras.igpu_vram_used_gb)}"
            )
            self._card_igpu.update_card(
                big_text=format_percent(extras.igpu_load),
                secondary_text=igpu_sec,
                sample_val=extras.igpu_load,
                bar_ratio=normalize_ratio(extras.igpu_load, 0.0, 100.0),
            )

        # 4. RAM
        ram_used = snap.ram_used_gb if snap else None
        ram_total = extras.ram_total_gb or (32.0 if ram_used is not None else None)
        ram_pct = extras.ram_load_pct
        if ram_pct is None and ram_used is not None and ram_total:
            ram_pct = (ram_used / ram_total) * 100.0
        ram_sec = (
            f"Usado: {ram_used:.1f} / {ram_total:.1f} GB"
            if (ram_used is not None and ram_total is not None)
            else f"Usado: {format_gb(ram_used)}"
        )
        self._card_ram.update_card(
            big_text=format_percent(ram_pct),
            secondary_text=ram_sec,
            sample_val=ram_pct,
            bar_ratio=normalize_ratio(ram_pct, 0.0, 100.0),
            alert_level=alert_map.get("ram", "normal"),
        )

        # 5. Storage
        if self._card_storage in wanted:
            st_name = extras.storage_name or "Disco Principal"
            st_sec = f"{st_name}\nTemp: {format_temp(extras.storage_temp_c, unit=unit)}"
            self._card_storage.update_card(
                big_text=format_percent(extras.storage_used_pct),
                secondary_text=st_sec,
                sample_val=extras.storage_used_pct,
                bar_ratio=normalize_ratio(extras.storage_used_pct, 0.0, 100.0),
                alert_level=alert_map.get("storage", "normal"),
            )

        # 6. Network
        if self._card_net in wanted:
            down_str = f"{extras.net_down_mbps:.1f} Mbps" if extras.net_down_mbps is not None else PLACEHOLDER
            up_str = f"{extras.net_up_mbps:.1f} Mbps" if extras.net_up_mbps is not None else PLACEHOLDER
            self._card_net.update_card(
                big_text=down_str,
                secondary_text=f"Upload: {up_str}\n{extras.net_name or 'Interface ativa'}",
                sample_val=extras.net_down_mbps,
            )

        # 7. Battery
        if self._card_battery in wanted:
            self._card_battery.update_card(
                big_text=format_percent(extras.battery_pct),
                secondary_text="Bateria do sistema",
                sample_val=extras.battery_pct,
                bar_ratio=normalize_ratio(extras.battery_pct, 0.0, 100.0),
            )

        if snap is not None:
            self.history.append_snapshot(snap, deduplicate=True)
        self._redraw_chart()

    def _redraw_chart(self) -> None:
        palette = get_palette()
        self._chart_card.configure(fg_color=palette["bg_card"], border_color=palette["border"])
        canvas = self._canvas
        canvas.configure(bg=palette["chart_bg"])
        width = canvas.winfo_width()
        height = canvas.winfo_height()
        if width < 40 or height < 40:
            return
        canvas.delete("all")

        cfg = self.store.get_config()
        unit = str(getattr(cfg, "temp_unit", "C"))

        pad_left, pad_right, pad_top, pad_bottom = 44, 14, 12, 20
        plot_w = max(1, width - pad_left - pad_right)
        plot_h = max(1, height - pad_top - pad_bottom)

        for level in CHART_GRID_LEVELS:
            ratio = (level - CHART_TEMP_MIN) / (CHART_TEMP_MAX - CHART_TEMP_MIN)
            y = pad_top + plot_h * (1.0 - ratio)
            canvas.create_line(
                pad_left, y, pad_left + plot_w, y, fill=palette["chart_grid"], width=1
            )
            axis_val = round(level * 9.0 / 5.0 + 32.0) if unit == "F" else level
            canvas.create_text(
                pad_left - 6,
                y,
                text=f"{axis_val}°",
                fill=palette["chart_axis"],
                font=("Segoe UI", 9),
                anchor="e",
            )

        points = self.history.points()
        if len(points) < 2:
            canvas.create_text(
                pad_left + plot_w / 2,
                pad_top + plot_h / 2,
                text="Aguardando leituras para traçar histórico...",
                fill=palette["text_muted"],
                font=("Segoe UI", 11),
            )
            return

        self._draw_series(
            canvas, [pt.cpu_temp for pt in points], palette["chart_cpu"], pad_left, pad_top, plot_w, plot_h
        )
        self._draw_series(
            canvas, [pt.gpu_temp for pt in points], palette["chart_gpu"], pad_left, pad_top, plot_w, plot_h
        )

    def _draw_series(
        self,
        canvas: tk.Canvas,
        values: list[float | None],
        color: str,
        pad_left: int,
        pad_top: int,
        plot_w: int,
        plot_h: int,
    ) -> None:
        total = len(values)
        if total < 2:
            return
        segment: list[float] = []
        for idx, val in enumerate(values):
            if val is None:
                if len(segment) >= 4:
                    canvas.create_line(*segment, fill=color, width=2, smooth=True)
                segment = []
                continue
            clamped = max(CHART_TEMP_MIN, min(CHART_TEMP_MAX, val))
            ratio = (clamped - CHART_TEMP_MIN) / (CHART_TEMP_MAX - CHART_TEMP_MIN)
            x = pad_left + (idx / (total - 1)) * plot_w
            y = pad_top + plot_h * (1.0 - ratio)
            segment.extend((x, y))
        if len(segment) >= 4:
            canvas.create_line(*segment, fill=color, width=2, smooth=True)


__all__ = ["DashboardPanel"]
