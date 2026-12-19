"""Janela de overlay compacto sem bordas com suporte a multi-monitor e click-through Win32.

Limitação conhecida: trata-se de uma janela Windows comum (``overrideredirect`` +
``-topmost``); ela NÃO aparece sobre jogos em tela cheia exclusiva (Exclusive Fullscreen).
Para monitoramento dentro de jogos em tela cheia exclusiva, utilize o OSD do RTSS.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import logging
import sys
import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import customtkinter as ctk

from core.models import Snapshot
from core.state import StateStore
from core.units import format_temp as format_temp_unit
from core.units import normalize_temp_unit
from ui.theme import (
    FONTS,
    format_gb,
    format_mhz,
    format_percent,
    format_watts,
    get_active_unit,
    get_palette,
)

logger = logging.getLogger(__name__)

# Constantes Win32 para click-through (janela transparente a cliques)
GWL_EXSTYLE: int = -20
WS_EX_LAYERED: int = 0x00080000
WS_EX_TRANSPARENT: int = 0x00000020
MONITORINFOF_PRIMARY: int = 0x00000001

DEFAULT_COMPACT_METRICS: tuple[str, ...] = ("cpu_temp", "gpu_temp", "gpu_load")
DEFAULT_COMPACT_WIDTH: int = 240
DEFAULT_COMPACT_HEIGHT: int = 132
DEFAULT_MARGIN_PX: int = 24
MIN_VISIBLE_OVERLAP_PX: int = 40
MIN_OPACITY: float = 0.2
MAX_OPACITY: float = 1.0

COMPACT_METRIC_LABELS: dict[str, str] = {
    "cpu_temp": "CPU",
    "cpu_load": "CPU Load",
    "cpu_power": "CPU Pwr",
    "gpu_temp": "GPU",
    "gpu_hotspot": "Hotspot",
    "gpu_load": "GPU Load",
    "gpu_clock": "GPU Clk",
    "gpu_power": "GPU Pwr",
    "ram_used_gb": "RAM",
}


@dataclass(frozen=True)
class MonitorRect:
    """Retângulo de área de um monitor em coordenadas virtuais do Windows."""

    left: int
    top: int
    right: int
    bottom: int
    is_primary: bool = False

    @property
    def width(self) -> int:
        """Largura do monitor em pixels."""
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        """Altura do monitor em pixels."""
        return max(0, self.bottom - self.top)


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.wintypes.DWORD),
    ]


def _default_fallback_monitors() -> list[MonitorRect]:
    """Retorna lista fallback segura quando a API Win32 de monitores não está disponível."""
    return [MonitorRect(left=0, top=0, right=1920, bottom=1080, is_primary=True)]


def enumerate_monitors(user32: Any | None = None) -> list[MonitorRect]:
    """Enumera os monitores conectados via Win32 ``EnumDisplayMonitors``.

    Em caso de falha ou execução fora do Windows, retorna um monitor fallback
    ``1920x1080`` marcado como principal.
    """
    if user32 is None:
        if sys.platform != "win32":
            return _default_fallback_monitors()
        try:
            user32 = ctypes.windll.user32
        except Exception as exc:
            logger.debug("Falha ao acessar user32 para enumerar monitores: %s", exc)
            return _default_fallback_monitors()

    monitors: list[MonitorRect] = []
    monitor_enum_proc = ctypes.WINFUNCTYPE(
        ctypes.c_int,
        ctypes.wintypes.HMONITOR,
        ctypes.wintypes.HDC,
        ctypes.POINTER(_RECT),
        ctypes.wintypes.LPARAM,
    )

    def _callback(
        hmonitor: int,
        _hdc: int,
        lprect: Any,
        _lparam: int,
    ) -> int:
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        is_primary = False
        rect = lprect.contents
        try:
            if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
                rect = info.rcWork
                is_primary = bool(info.dwFlags & MONITORINFOF_PRIMARY)
        except Exception:
            pass
        monitors.append(
            MonitorRect(
                left=int(rect.left),
                top=int(rect.top),
                right=int(rect.right),
                bottom=int(rect.bottom),
                is_primary=is_primary,
            )
        )
        return 1

    try:
        cb = monitor_enum_proc(_callback)
        user32.EnumDisplayMonitors(0, 0, cb, 0)
    except Exception as exc:
        logger.warning("EnumDisplayMonitors falhou (%s); usando monitor padrão.", exc)
        return _default_fallback_monitors()

    if not monitors:
        return _default_fallback_monitors()
    return monitors


def _intersection_size(
    x: int,
    y: int,
    width: int,
    height: int,
    mon: MonitorRect,
) -> tuple[int, int]:
    """Calcula largura e altura da interseção entre a janela e um ``MonitorRect``."""
    overlap_w = min(x + width, mon.right) - max(x, mon.left)
    overlap_h = min(y + height, mon.bottom) - max(y, mon.top)
    return max(0, overlap_w), max(0, overlap_h)


def validate_window_position(
    x: int | None,
    y: int | None,
    width: int,
    height: int,
    monitors: list[MonitorRect],
) -> tuple[int, int]:
    """Garante que a janela compacta apareça visível dentro de um monitor conectado.

    Se ``(x, y)`` for ``None`` ou estiver fora de todos os monitores ativos (por
    exemplo, quando um monitor secundário salvo foi desconectado), reposiciona a
    janela no monitor principal com margem segura.
    """
    w = max(1, int(width))
    h = max(1, int(height))

    if not monitors:
        fallback_x = DEFAULT_MARGIN_PX if x is None else max(0, int(x))
        fallback_y = DEFAULT_MARGIN_PX if y is None else max(0, int(y))
        return fallback_x, fallback_y

    primary = next((m for m in monitors if m.is_primary), monitors[0])

    if x is not None and y is not None:
        ix, iy = int(x), int(y)
        min_w = min(MIN_VISIBLE_OVERLAP_PX, w)
        min_h = min(MIN_VISIBLE_OVERLAP_PX, h)
        for mon in monitors:
            ov_w, ov_h = _intersection_size(ix, iy, w, h, mon)
            if ov_w >= min_w and ov_h >= min_h:
                return ix, iy

    # Fora de todos os monitores ou sem posição salva -> reposiciona no monitor principal
    max_x = max(primary.left, primary.right - w)
    max_y = max(primary.top, primary.bottom - h)
    safe_x = min(primary.left + DEFAULT_MARGIN_PX, max_x)
    safe_y = min(primary.top + DEFAULT_MARGIN_PX, max_y)
    return int(safe_x), int(safe_y)


def set_click_through(
    hwnd: int,
    enabled: bool,
    *,
    user32: Any | None = None,
) -> bool:
    """Ativa ou desativa o modo click-through de uma janela Win32 via ``ctypes``.

    Quando ``enabled=True``, aplica ``WS_EX_LAYERED | WS_EX_TRANSPARENT`` sobre o
    ``GWL_EXSTYLE`` atual. Quando ``enabled=False``, remove ``WS_EX_TRANSPARENT``
    preservando ``WS_EX_LAYERED`` para não afetar a opacidade (``-alpha``).
    """
    if isinstance(hwnd, bool) or not isinstance(hwnd, int) or hwnd <= 0:
        return False

    if user32 is None:
        if sys.platform != "win32":
            return False
        try:
            user32 = ctypes.windll.user32
        except Exception as exc:
            logger.debug("Falha ao acessar user32 para click-through: %s", exc)
            return False

    try:
        current_style = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
        if enabled:
            new_style = current_style | WS_EX_LAYERED | WS_EX_TRANSPARENT
        else:
            new_style = current_style & ~WS_EX_TRANSPARENT
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
        return True
    except Exception as exc:
        logger.warning("Falha ao alterar click-through (hwnd=%s): %s", hwnd, exc)
        return False


def clamp_opacity(opacity: float) -> float:
    """Limita a opacidade ao intervalo seguro ``[0.2, 1.0]``."""
    try:
        val = float(opacity)
    except (TypeError, ValueError):
        return 0.9
    return max(MIN_OPACITY, min(MAX_OPACITY, val))


def format_compact_metric(
    snapshot: Snapshot | None,
    metric_key: str,
    unit: str = "C",
) -> tuple[str, str]:
    """Formata uma métrica do ``Snapshot`` para exibição no overlay compacto.

    Retorna ``(rotulo, valor_formatado)`` respeitando a unidade ``°C``/``°F``.
    """
    label = COMPACT_METRIC_LABELS.get(metric_key, metric_key)
    resolved_unit = normalize_temp_unit(unit)

    if metric_key == "cpu_temp":
        val = snapshot.cpu_temp if snapshot else None
        return label, format_temp_unit(val, resolved_unit, decimals=1)
    if metric_key == "gpu_temp":
        val = snapshot.gpu_temp if snapshot else None
        return label, format_temp_unit(val, resolved_unit, decimals=1)
    if metric_key == "gpu_hotspot":
        val = snapshot.gpu_hotspot if snapshot else None
        return label, format_temp_unit(val, resolved_unit, decimals=1)
    if metric_key == "cpu_load":
        val = snapshot.cpu_load if snapshot else None
        return label, format_percent(val, decimals=0)
    if metric_key == "gpu_load":
        val = snapshot.gpu_load if snapshot else None
        return label, format_percent(val, decimals=0)
    if metric_key == "cpu_power":
        val = snapshot.cpu_power if snapshot else None
        return label, format_watts(val, decimals=1)
    if metric_key == "gpu_power":
        val = snapshot.gpu_power if snapshot else None
        return label, format_watts(val, decimals=1)
    if metric_key == "gpu_clock":
        val = snapshot.gpu_clock if snapshot else None
        return label, format_mhz(val, decimals=0)
    if metric_key == "ram_used_gb":
        val = snapshot.ram_used_gb if snapshot else None
        return label, format_gb(val, decimals=1)

    raw_val = getattr(snapshot, metric_key, None) if snapshot is not None else None
    return label, "—" if raw_val is None else str(raw_val)


def toggle_compact_mode(main_window: Any, compact_window: CompactOverlayWindow) -> bool:
    """Alterna de forma limpa entre a janela principal e o overlay compacto.

    Retorna ``True`` se o modo compacto passou a ficar visível, ``False`` se voltou
    para a janela principal.
    """
    if compact_window.is_visible:
        compact_window.hide_compact()
        if hasattr(main_window, "deiconify"):
            main_window.deiconify()
        if hasattr(main_window, "lift"):
            main_window.lift()
        return False

    if hasattr(main_window, "withdraw"):
        main_window.withdraw()
    compact_window.show_compact()
    return True


class CompactOverlayWindow(ctk.CTkToplevel):
    """Overlay compacto flutuante para segundo monitor ou janela sem bordas."""

    def __init__(
        self,
        master: Any,
        store: StateStore,
        *,
        on_restore_main: Callable[[], None] | None = None,
        on_position_changed: Callable[[int, int], None] | None = None,
        on_close_compact: Callable[[], None] | None = None,
        metrics: Sequence[str] | None = None,
        opacity: float = 0.9,
        always_on_top: bool = True,
        click_through: bool = False,
        initial_x: int | None = None,
        initial_y: int | None = None,
    ) -> None:
        super().__init__(master)
        self.store = store
        self._on_restore_main = on_restore_main
        self._on_position_changed = on_position_changed
        self._on_close_compact = on_close_compact

        self._metrics: tuple[str, ...] = tuple(metrics) if metrics else DEFAULT_COMPACT_METRICS
        self._opacity: float = clamp_opacity(opacity)
        self._always_on_top: bool = bool(always_on_top)
        self._click_through: bool = bool(click_through)
        self._is_visible: bool = True

        self._drag_offset_x: int = 0
        self._drag_offset_y: int = 0
        self._metric_rows: dict[str, tuple[ctk.CTkLabel, ctk.CTkLabel]] = {}

        self.overrideredirect(True)
        self.attributes("-topmost", self._always_on_top)
        self.attributes("-alpha", self._opacity)

        self._build_ui()
        self._apply_initial_position(initial_x, initial_y)
        self._bind_drag_events()
        self._build_context_menu()

        if self._click_through:
            self.after(20, lambda: self.set_click_through_enabled(True))

        self.refresh()

    @property
    def is_visible(self) -> bool:
        """Indica se o overlay compacto está visível no momento."""
        return self._is_visible

    @property
    def click_through_enabled(self) -> bool:
        """Indica se o modo click-through está ativo no overlay."""
        return self._click_through

    def _build_ui(self) -> None:
        palette = get_palette()
        self.configure(fg_color=palette["bg_root"])

        self._card = ctk.CTkFrame(
            self,
            fg_color=palette["bg_card"],
            border_width=1,
            border_color=palette["border"],
            corner_radius=10,
        )
        self._card.pack(fill="both", expand=True, padx=2, pady=2)
        self._card.grid_columnconfigure(0, weight=1)

        # Cabeçalho discreto
        self._header = ctk.CTkFrame(self._card, fg_color="transparent")
        self._header.grid(row=0, column=0, sticky="ew", padx=10, pady=(6, 2))
        self._header.grid_columnconfigure(0, weight=1)

        self._title_lbl = ctk.CTkLabel(
            self._header,
            text="HwPanel",
            font=ctk.CTkFont(*FONTS["small"]),
            text_color=palette["text_muted"],
        )
        self._title_lbl.grid(row=0, column=0, sticky="w")

        self._restore_btn = ctk.CTkButton(
            self._header,
            text="Expandir",
            width=64,
            height=20,
            font=ctk.CTkFont(*FONTS["small"]),
            fg_color=palette["bg_card_alt"],
            hover_color=palette["accent_hover"],
            text_color=palette["text_primary"],
            command=self._handle_restore_main,
        )
        self._restore_btn.grid(row=0, column=1, sticky="e")

        # Container de métricas
        self._metrics_frame = ctk.CTkFrame(self._card, fg_color="transparent")
        self._metrics_frame.grid(row=1, column=0, sticky="nsew", padx=10, pady=(2, 8))
        self._metrics_frame.grid_columnconfigure(1, weight=1)

        self._rebuild_metric_rows()

    def _rebuild_metric_rows(self) -> None:
        for child in self._metrics_frame.winfo_children():
            child.destroy()
        self._metric_rows.clear()

        palette = get_palette()
        for idx, metric_key in enumerate(self._metrics):
            label_text = COMPACT_METRIC_LABELS.get(metric_key, metric_key)
            name_lbl = ctk.CTkLabel(
                self._metrics_frame,
                text=label_text,
                font=ctk.CTkFont(*FONTS["compact_label"]),
                text_color=palette["text_secondary"],
            )
            name_lbl.grid(row=idx, column=0, sticky="w", padx=(0, 12), pady=2)

            val_lbl = ctk.CTkLabel(
                self._metrics_frame,
                text="—",
                font=ctk.CTkFont(*FONTS["compact_value"]),
                text_color=palette["text_primary"],
            )
            val_lbl.grid(row=idx, column=1, sticky="e", pady=2)

            for widget in (name_lbl, val_lbl):
                widget.bind("<ButtonPress-1>", self._on_drag_start)
                widget.bind("<B1-Motion>", self._on_drag_motion)
                widget.bind("<ButtonRelease-1>", self._on_drag_end)
                widget.bind("<Button-3>", self._show_context_menu)

            self._metric_rows[metric_key] = (name_lbl, val_lbl)

    def _apply_initial_position(self, initial_x: int | None, initial_y: int | None) -> None:
        self.update_idletasks()
        req_w = max(DEFAULT_COMPACT_WIDTH, self.winfo_reqwidth())
        req_h = max(DEFAULT_COMPACT_HEIGHT, self.winfo_reqheight())
        monitors = enumerate_monitors()
        safe_x, safe_y = validate_window_position(initial_x, initial_y, req_w, req_h, monitors)
        self.geometry(f"{req_w}x{req_h}+{safe_x}+{safe_y}")

    def _bind_drag_events(self) -> None:
        for widget in (self, self._card, self._header, self._title_lbl, self._metrics_frame):
            widget.bind("<ButtonPress-1>", self._on_drag_start)
            widget.bind("<B1-Motion>", self._on_drag_motion)
            widget.bind("<ButtonRelease-1>", self._on_drag_end)
            widget.bind("<Button-3>", self._show_context_menu)

    def _build_context_menu(self) -> None:
        self._menu = tk.Menu(self, tearoff=0)
        self._menu.add_command(label="Expandir janela principal", command=self._handle_restore_main)
        self._menu.add_command(
            label="Alternar sempre no topo",
            command=lambda: self.set_always_on_top(not self._always_on_top),
        )
        self._menu.add_command(
            label="Ativar click-through (desative pelo atalho/bandeja)",
            command=lambda: self.set_click_through_enabled(True),
        )
        self._menu.add_separator()
        self._menu.add_command(label="Fechar overlay compacto", command=self._handle_close)

    def _show_context_menu(self, event: Any) -> None:
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()

    def _on_drag_start(self, event: Any) -> None:
        if self._click_through:
            return
        self._drag_offset_x = int(event.x_root - self.winfo_x())
        self._drag_offset_y = int(event.y_root - self.winfo_y())

    def _on_drag_motion(self, event: Any) -> None:
        if self._click_through:
            return
        new_x = int(event.x_root - self._drag_offset_x)
        new_y = int(event.y_root - self._drag_offset_y)
        self.geometry(f"+{new_x}+{new_y}")

    def _on_drag_end(self, _event: Any) -> None:
        if self._click_through:
            return
        if self._on_position_changed is not None:
            try:
                self._on_position_changed(int(self.winfo_x()), int(self.winfo_y()))
            except Exception as exc:
                logger.warning("Callback on_position_changed falhou: %s", exc)

    def _handle_restore_main(self) -> None:
        if self._on_restore_main is not None:
            self._on_restore_main()
        else:
            self.hide_compact()

    def _handle_close(self) -> None:
        if self._on_close_compact is not None:
            self._on_close_compact()
        else:
            self.hide_compact()

    def _resolve_hwnd(self) -> int:
        """Obtém o HWND real da janela de topo no Windows."""
        self.update_idletasks()
        raw_id = int(self.winfo_id())
        if sys.platform == "win32":
            try:
                parent = int(ctypes.windll.user32.GetParent(raw_id))
                if parent > 0:
                    return parent
            except Exception:
                pass
        return raw_id

    def set_opacity(self, opacity: float) -> None:
        """Ajusta a opacidade do overlay (``0.2`` a ``1.0``)."""
        self._opacity = clamp_opacity(opacity)
        self.attributes("-alpha", self._opacity)

    def set_always_on_top(self, enabled: bool) -> None:
        """Habilita ou desabilita ``-topmost`` no overlay."""
        self._always_on_top = bool(enabled)
        self.attributes("-topmost", self._always_on_top)

    def set_click_through_enabled(self, enabled: bool) -> bool:
        """Ativa/desativa click-through via Win32.

        Deve ser chamado por atalho global (ex.: ``Ctrl+Alt+C``) ou item da bandeja
        para desligar o click-through com segurança quando a janela não recebe cliques.
        """
        desired = bool(enabled)
        hwnd = self._resolve_hwnd()
        ok = set_click_through(hwnd, desired)
        if ok:
            self._click_through = desired
        return ok

    def toggle_click_through(self) -> bool:
        """Alterna o estado atual de click-through e retorna o novo estado."""
        self.set_click_through_enabled(not self._click_through)
        return self._click_through

    def set_metrics(self, metrics: Sequence[str]) -> None:
        """Atualiza a lista de métricas exibidas no overlay."""
        new_metrics = tuple(metrics) if metrics else DEFAULT_COMPACT_METRICS
        if new_metrics != self._metrics:
            self._metrics = new_metrics
            self._rebuild_metric_rows()

    def get_position(self) -> tuple[int, int]:
        """Retorna a posição ``(x, y)`` atual do overlay em coordenadas de tela."""
        return int(self.winfo_x()), int(self.winfo_y())

    def show_compact(self) -> None:
        """Exibe o overlay validando sua posição nos monitores atuais."""
        self.deiconify()
        self.update_idletasks()
        monitors = enumerate_monitors()
        safe_x, safe_y = validate_window_position(
            self.winfo_x(),
            self.winfo_y(),
            max(DEFAULT_COMPACT_WIDTH, self.winfo_width()),
            max(DEFAULT_COMPACT_HEIGHT, self.winfo_height()),
            monitors,
        )
        self.geometry(f"+{safe_x}+{safe_y}")
        self.lift()
        self._is_visible = True

    def hide_compact(self) -> None:
        """Oculta o overlay sem destruir a instância (permite alternância rápida)."""
        self.withdraw()
        self._is_visible = False

    def apply_theme_colors(self) -> None:
        """Reaplica a paleta de cores ativa ao overlay compacto."""
        palette = get_palette()
        self.configure(fg_color=palette["bg_root"])
        self._card.configure(fg_color=palette["bg_card"], border_color=palette["border"])
        self._title_lbl.configure(text_color=palette["text_muted"])
        self._restore_btn.configure(
            fg_color=palette["bg_card_alt"],
            hover_color=palette["accent_hover"],
            text_color=palette["text_primary"],
        )
        for name_lbl, val_lbl in self._metric_rows.values():
            name_lbl.configure(text_color=palette["text_secondary"])
            val_lbl.configure(text_color=palette["text_primary"])

    def refresh(self) -> None:
        """Atualiza os valores exibidos a partir do ``StateStore`` (chamado pelo loop principal)."""
        snapshot = self.store.get_snapshot()
        cfg = self.store.get_config()

        unit = get_active_unit()
        if cfg is not None:
            unit = normalize_temp_unit(getattr(cfg, "temp_unit", unit))
            compact_cfg = getattr(cfg, "compact", None)
            if isinstance(compact_cfg, dict):
                cfg_metrics = compact_cfg.get("metrics")
                if isinstance(cfg_metrics, list | tuple) and cfg_metrics:
                    self.set_metrics(cfg_metrics)
                cfg_opacity = compact_cfg.get("opacity")
                if isinstance(cfg_opacity, int | float) and not isinstance(cfg_opacity, bool):
                    clamped = clamp_opacity(cfg_opacity)
                    if abs(clamped - self._opacity) > 1e-3:
                        self.set_opacity(clamped)
                cfg_top = compact_cfg.get("always_on_top")
                if isinstance(cfg_top, bool) and cfg_top != self._always_on_top:
                    self.set_always_on_top(cfg_top)

        for metric_key, (name_lbl, val_lbl) in self._metric_rows.items():
            label_text, formatted = format_compact_metric(snapshot, metric_key, unit=unit)
            name_lbl.configure(text=label_text)
            val_lbl.configure(text=formatted)


__all__ = [
    "COMPACT_METRIC_LABELS",
    "CompactOverlayWindow",
    "DEFAULT_COMPACT_HEIGHT",
    "DEFAULT_COMPACT_METRICS",
    "DEFAULT_COMPACT_WIDTH",
    "GWL_EXSTYLE",
    "MonitorRect",
    "WS_EX_LAYERED",
    "WS_EX_TRANSPARENT",
    "clamp_opacity",
    "enumerate_monitors",
    "format_compact_metric",
    "set_click_through",
    "toggle_compact_mode",
    "validate_window_position",
]
