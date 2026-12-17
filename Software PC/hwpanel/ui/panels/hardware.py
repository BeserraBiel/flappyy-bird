"""Aba Hardware: árvore virtualizada de alta performance (< 30 ms com 800+ sensores)."""

from __future__ import annotations

import logging
import tkinter as tk
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import customtkinter as ctk

from core.commands import ResetMinMax, SaveConfig, SetHiddenHardwareIds
from core.hardware_tree import count_tree_sensors, filter_hardware_tree, primary_node_summary
from core.models import HardwareNode, SensorItem
from core.state import StateStore
from core.units import c_to_f
from ui.panel_base import Panel
from ui.theme import COLORS, FONTS, get_palette

logger = logging.getLogger("hwpanel.ui.hardware")

KIND_CHIPS: tuple[tuple[str, str], ...] = (
    ("all", "Todos"),
    ("temperature", "Temperaturas"),
    ("load", "Carga"),
    ("power", "Potências"),
    ("voltage", "Tensões"),
    ("clock", "Clocks"),
    ("fan", "Ventoinhas"),
)

ROW_HEIGHT = 28


@dataclass(frozen=True)
class FlatTreeRow:
    """Linha plana pré-formatada para renderização virtualizada no Canvas."""

    item_id: str
    is_group: bool
    depth: int
    expanded: bool
    hidden: bool
    title: str
    subtitle: str
    val_str: str
    min_str: str
    max_str: str
    unit_str: str


def _fmt_sensor_num(val: float | None, kind: str, temp_unit: str) -> str:
    if val is None:
        return "—"
    v = c_to_f(val) if (kind == "temperature" and temp_unit == "F") else val
    if kind in ("clock", "fan"):
        return f"{v:.0f}"
    if kind == "voltage":
        return f"{v:.3f}"
    return f"{v:.1f}"


def flatten_visible_rows(
    nodes: Sequence[HardwareNode],
    expanded_ids: set[str],
    *,
    temp_unit: str = "C",
    hidden_ids: set[str] | frozenset[str] = frozenset(),
) -> list[FlatTreeRow]:
    """ Lineariza apenas os grupos visíveis e sensores de grupos expandidos."""
    rows: list[FlatTreeRow] = []
    t_unit_display = "°F" if temp_unit == "F" else "°C"

    def _visit_node(node: HardwareNode, depth: int) -> None:
        is_exp = node.id in expanded_ids
        total_s = count_tree_sensors(node)
        summary = primary_node_summary(node, temp_unit=temp_unit)
        rows.append(
            FlatTreeRow(
                item_id=node.id,
                is_group=True,
                depth=depth,
                expanded=is_exp,
                hidden=(node.id in hidden_ids),
                title=node.name,
                subtitle=f"{node.hw_type} • {total_s} sensor(es)",
                val_str=summary,
                min_str="",
                max_str="",
                unit_str="",
            )
        )
        if not is_exp:
            return
        for s in node.sensors:
            rows.append(_make_sensor_row(s, depth + 1, temp_unit, t_unit_display, hidden_ids))
        for child in node.children:
            _visit_node(child, depth + 1)

    for top in nodes:
        _visit_node(top, 0)
    return rows


def _make_sensor_row(
    s: SensorItem,
    depth: int,
    temp_unit: str,
    t_unit_display: str,
    hidden_ids: set[str] | frozenset[str],
) -> FlatTreeRow:
    u_str = t_unit_display if s.kind == "temperature" else s.unit
    return FlatTreeRow(
        item_id=s.id,
        is_group=False,
        depth=depth,
        expanded=False,
        hidden=(s.id in hidden_ids),
        title=s.name,
        subtitle=s.kind,
        val_str=_fmt_sensor_num(s.value, s.kind, temp_unit),
        min_str=_fmt_sensor_num(s.min, s.kind, temp_unit),
        max_str=_fmt_sensor_num(s.max, s.kind, temp_unit),
        unit_str=u_str,
    )


def collect_all_group_ids(nodes: Sequence[HardwareNode]) -> set[str]:
    """Coleta recursivamente todos os IDs de nós de dispositivo/sub-dispositivo."""
    ids: set[str] = set()
    for n in nodes:
        ids.add(n.id)
        ids.update(collect_all_group_ids(n.children))
    return ids


class HardwarePanel(Panel):
    """Aba Hardware com busca, filtros por tipo, ocultar/exibir e lista virtualizada."""

    title: str = "Hardware"

    def __init__(self, master: Any, store: StateStore, **kwargs: Any) -> None:
        super().__init__(master, store, fg_color="transparent", **kwargs)
        self._kind_filter = "all"
        self._show_hidden = False
        self._expanded_ids: set[str] = set()
        self._auto_expanded_once = False
        self._rows: list[FlatTreeRow] = []
        self._chip_buttons: dict[str, ctk.CTkButton] = {}

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        self._build_toolbar()
        self._build_chips_and_actions()
        self._build_table_header()
        self._build_virtual_canvas()

    def _build_toolbar(self) -> None:
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
        bar.grid_columnconfigure(0, weight=1)

        self._search_var = tk.StringVar(value="")
        self._search_entry = ctk.CTkEntry(
            bar,
            textvariable=self._search_var,
            placeholder_text="Buscar dispositivo ou sensor (ex.: RX 7600, Tctl, Vega, Clock)...",
            height=34,
        )
        self._search_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._search_var.trace_add("write", lambda *_: self._rebuild_rows_and_paint())

        ctk.CTkButton(
            bar,
            text="Limpar",
            width=72,
            height=34,
            fg_color="#4B5563",
            hover_color="#374151",
            command=lambda: self._search_var.set(""),
        ).grid(row=0, column=1)

    def _build_chips_and_actions(self) -> None:
        wrap = ctk.CTkFrame(self, fg_color="transparent")
        wrap.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 6))
        wrap.grid_columnconfigure(0, weight=1)

        chips_row = ctk.CTkFrame(wrap, fg_color="transparent")
        chips_row.grid(row=0, column=0, sticky="w", pady=(0, 6))

        for idx, (k_key, k_label) in enumerate(KIND_CHIPS):
            btn = ctk.CTkButton(
                chips_row,
                text=k_label,
                width=92,
                height=26,
                corner_radius=13,
                font=FONTS["small"],
                command=lambda k=k_key: self._set_kind_filter(k),
            )
            btn.grid(row=0, column=idx, padx=(0, 5))
            self._chip_buttons[k_key] = btn
        self._update_chip_styles()

        actions_row = ctk.CTkFrame(wrap, fg_color="transparent")
        actions_row.grid(row=1, column=0, sticky="ew")

        ctk.CTkButton(
            actions_row,
            text="Expandir tudo",
            width=110,
            height=26,
            font=FONTS["small"],
            fg_color="#374151",
            hover_color="#4B5563",
            command=self.expand_all,
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            actions_row,
            text="Recolher tudo",
            width=110,
            height=26,
            font=FONTS["small"],
            fg_color="#374151",
            hover_color="#4B5563",
            command=self.collapse_all,
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            actions_row,
            text="Redefinir mín/máx",
            width=130,
            height=26,
            font=FONTS["small"],
            fg_color="#2563EB",
            hover_color="#1D4ED8",
            command=self._on_reset_minmax,
        ).pack(side="left", padx=(0, 12))

        self._show_hidden_var = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            actions_row,
            text="Mostrar ocultos",
            variable=self._show_hidden_var,
            onvalue=True,
            offvalue=False,
            font=FONTS["small"],
            command=self._on_toggle_show_hidden,
        ).pack(side="left")

        self._count_label = ctk.CTkLabel(
            actions_row,
            text="",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
        )
        self._count_label.pack(side="right")

    def _build_table_header(self) -> None:
        hdr = ctk.CTkFrame(self, fg_color=COLORS["bg_card"], corner_radius=8, height=28)
        hdr.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 2))
        hdr.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            hdr,
            text="Dispositivo / Sensor",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=14, pady=4)
        ctk.CTkLabel(
            hdr,
            text="Atual          Mín            Máx          Unid.    •••",
            font=FONTS["mono"],
            text_color=COLORS["text_muted"],
            anchor="e",
        ).grid(row=0, column=1, sticky="e", padx=26, pady=4)

    def _build_virtual_canvas(self) -> None:
        container = ctk.CTkFrame(
            self,
            fg_color=COLORS["bg_card"],
            border_color=COLORS["border"],
            border_width=1,
            corner_radius=10,
        )
        container.grid(row=3, column=0, sticky="nsew", padx=16, pady=(0, 14))
        container.grid_columnconfigure(0, weight=1)
        container.grid_rowconfigure(0, weight=1)
        self._container = container

        self._canvas = tk.Canvas(
            container,
            bg=COLORS["bg_card"],
            highlightthickness=0,
            bd=0,
        )
        self._canvas.grid(row=0, column=0, sticky="nsew", padx=(4, 0), pady=4)

        self._scrollbar = ctk.CTkScrollbar(container, command=self._on_scrollbar)
        self._scrollbar.grid(row=0, column=1, sticky="ns", padx=4, pady=4)
        self._canvas.configure(yscrollcommand=self._scrollbar.set)

        self._canvas.bind("<Configure>", lambda _e: self._paint_viewport())
        self._canvas.bind("<Button-1>", self._on_canvas_click)
        self._canvas.bind("<Button-3>", self._on_canvas_context)
        self._canvas.bind("<MouseWheel>", self._on_mousewheel)

    def _on_scrollbar(self, *args: Any) -> None:
        self._canvas.yview(*args)
        self._paint_viewport()

    def _on_mousewheel(self, event: Any) -> None:
        delta = -1 if getattr(event, "delta", 0) > 0 else 1
        self._canvas.yview_scroll(delta * 3, "units")
        self._paint_viewport()

    def _set_kind_filter(self, kind_key: str) -> None:
        self._kind_filter = kind_key
        self._update_chip_styles()
        self._rebuild_rows_and_paint()

    def _update_chip_styles(self) -> None:
        palette = get_palette()
        for k, btn in self._chip_buttons.items():
            if k == self._kind_filter:
                btn.configure(fg_color=palette["accent"], text_color="#FFFFFF")
            else:
                btn.configure(fg_color=palette["bg_card_alt"], text_color=palette["text_secondary"])

    def expand_all(self) -> None:
        tree = self.store.get_hardware_tree()
        self._expanded_ids.update(collect_all_group_ids(tree))
        self._rebuild_rows_and_paint()

    def collapse_all(self) -> None:
        self._expanded_ids.clear()
        self._rebuild_rows_and_paint()

    def _on_reset_minmax(self) -> None:
        self.store.enqueue_command(ResetMinMax())

    def _on_toggle_show_hidden(self) -> None:
        self._show_hidden = bool(self._show_hidden_var.get())
        self._rebuild_rows_and_paint()

    def _toggle_hide_item(self, item_id: str) -> None:
        cfg = self.store.get_config()
        hidden = set(getattr(cfg, "hidden_hardware_ids", ()) or ())
        if item_id in hidden:
            hidden.remove(item_id)
        else:
            hidden.add(item_id)
        self.store.enqueue_command(SetHiddenHardwareIds(tuple(sorted(hidden))))
        self.store.enqueue_command(SaveConfig())
        self._rebuild_rows_and_paint()

    def _row_index_at_y(self, event_y: int) -> int | None:
        canvas_y = self._canvas.canvasy(event_y)
        idx = int(canvas_y // ROW_HEIGHT)
        if 0 <= idx < len(self._rows):
            return idx
        return None

    def _on_canvas_click(self, event: Any) -> None:
        idx = self._row_index_at_y(int(event.y))
        if idx is None:
            return
        row = self._rows[idx]
        width = max(300, self._canvas.winfo_width())
        # Clique no botão "..." à direita (últimos 42 px)
        if int(event.x) >= (width - 44):
            self._show_row_menu(event, row)
            return
        if row.is_group:
            if row.item_id in self._expanded_ids:
                self._expanded_ids.remove(row.item_id)
            else:
                self._expanded_ids.add(row.item_id)
            self._rebuild_rows_and_paint()

    def _on_canvas_context(self, event: Any) -> None:
        idx = self._row_index_at_y(int(event.y))
        if idx is not None:
            self._show_row_menu(event, self._rows[idx])

    def _show_row_menu(self, event: Any, row: FlatTreeRow) -> None:
        menu = tk.Menu(self, tearoff=0)
        action_lbl = "Reexibir item" if row.hidden else "Ocultar item"
        menu.add_command(
            label=f"{action_lbl}: {row.title}",
            command=lambda i=row.item_id: self._toggle_hide_item(i),
        )
        try:
            menu.tk_popup(int(event.x_root), int(event.y_root))
        finally:
            menu.grab_release()

    def refresh(self) -> None:
        """Atualiza dados da árvore mantendo < 30 ms mesmo com 800+ sensores."""
        focus_q = self.store.pop_hardware_focus()
        if focus_q:
            self._search_var.set(focus_q)
            self.expand_all()
            return
        self._rebuild_rows_and_paint()

    def _rebuild_rows_and_paint(self) -> None:
        tree = self.store.get_hardware_tree()
        if tree and not self._auto_expanded_once:
            self._expanded_ids.update(n.id for n in tree)
            self._auto_expanded_once = True

        cfg = self.store.get_config()
        temp_unit = str(getattr(cfg, "temp_unit", "C"))
        hidden_ids = set(getattr(cfg, "hidden_hardware_ids", ()) or ())

        filtered = filter_hardware_tree(
            tree,
            search_query=self._search_var.get(),
            kind_filter=self._kind_filter,
            hidden_ids=hidden_ids,
            show_hidden=self._show_hidden,
        )
        if self._search_var.get().strip():
            # Ao pesquisar, expande automaticamente grupos filtrados
            search_exp = set(self._expanded_ids) | collect_all_group_ids(filtered)
        else:
            search_exp = self._expanded_ids

        self._rows = flatten_visible_rows(
            filtered,
            search_exp,
            temp_unit=temp_unit,
            hidden_ids=hidden_ids,
        )
        total_sensors = sum(count_tree_sensors(n) for n in filtered)
        self._count_label.configure(
            text=f"{len(filtered)} dispositivo(s) • {total_sensors} sensor(es)"
        )
        self._paint_viewport()

    def _paint_viewport(self) -> None:
        """Desenha APENAS as ~20–35 linhas visíveis na janela de rolagem do Canvas."""
        palette = get_palette()
        canvas = self._canvas
        canvas.configure(bg=palette["bg_card"])
        self._container.configure(fg_color=palette["bg_card"], border_color=palette["border"])

        width = max(420, canvas.winfo_width())
        height = max(120, canvas.winfo_height())
        total_h = max(height, len(self._rows) * ROW_HEIGHT)
        canvas.configure(scrollregion=(0, 0, width, total_h))
        canvas.delete("all")

        if not self._rows:
            msg = (
                "Nenhum sensor recebido ainda (verifique as DLLs do LibreHardwareMonitor em libs/)."
                if not self.store.get_hardware_tree()
                else "Nenhum sensor corresponde ao filtro/busca atual."
            )
            canvas.create_text(
                width // 2,
                height // 2,
                text=msg,
                fill=palette["text_muted"],
                font=("Segoe UI", 11),
            )
            return

        top_y = canvas.canvasy(0)
        bot_y = top_y + height
        first_idx = max(0, int(top_y // ROW_HEIGHT) - 1)
        last_idx = min(len(self._rows), int(bot_y // ROW_HEIGHT) + 2)

        col_more_x = width - 20
        col_unit_x = width - 55
        col_max_x = width - 120
        col_min_x = width - 200
        col_val_x = width - 280

        for idx in range(first_idx, last_idx):
            row = self._rows[idx]
            y0 = idx * ROW_HEIGHT
            y_mid = y0 + ROW_HEIGHT // 2
            indent = 12 + row.depth * 18

            if row.is_group:
                canvas.create_rectangle(
                    4,
                    y0 + 1,
                    width - 4,
                    y0 + ROW_HEIGHT - 1,
                    fill=palette["bg_card_alt"],
                    outline="",
                )
                arrow = "▾" if row.expanded else "▸"
                title_txt = f"{arrow}  {row.title}"
                if row.hidden:
                    title_txt += "  (oculto)"
                canvas.create_text(
                    indent,
                    y_mid,
                    text=title_txt,
                    anchor="w",
                    fill=palette["text_muted"] if row.hidden else palette["text_primary"],
                    font=("Segoe UI", 10, "bold"),
                )
                canvas.create_text(
                    col_min_x - 30,
                    y_mid,
                    text=row.subtitle,
                    anchor="e",
                    fill=palette["text_muted"],
                    font=("Segoe UI", 9),
                )
                canvas.create_text(
                    col_unit_x,
                    y_mid,
                    text=row.val_str,
                    anchor="e",
                    fill=palette["accent"],
                    font=("Consolas", 10, "bold"),
                )
            else:
                if idx % 2 == 1:
                    canvas.create_rectangle(
                        4,
                        y0,
                        width - 4,
                        y0 + ROW_HEIGHT,
                        fill=palette["bg_root"],
                        outline="",
                    )
                s_title = f"{row.title} (oculto)" if row.hidden else row.title
                txt_col = palette["text_muted"] if row.hidden else palette["text_secondary"]
                val_col = palette["text_muted"] if row.hidden else palette["text_primary"]
                canvas.create_text(
                    indent + 12,
                    y_mid,
                    text=s_title,
                    anchor="w",
                    fill=txt_col,
                    font=("Segoe UI", 10),
                )
                canvas.create_text(
                    col_val_x,
                    y_mid,
                    text=row.val_str,
                    anchor="e",
                    fill=val_col,
                    font=("Consolas", 10, "bold"),
                )
                canvas.create_text(
                    col_min_x,
                    y_mid,
                    text=row.min_str,
                    anchor="e",
                    fill=palette["text_muted"],
                    font=("Consolas", 9),
                )
                canvas.create_text(
                    col_max_x,
                    y_mid,
                    text=row.max_str,
                    anchor="e",
                    fill=palette["text_muted"],
                    font=("Consolas", 9),
                )
                canvas.create_text(
                    col_unit_x,
                    y_mid,
                    text=row.unit_str,
                    anchor="e",
                    fill=palette["text_muted"],
                    font=("Segoe UI", 9),
                )

            canvas.create_text(
                col_more_x,
                y_mid,
                text="•••",
                anchor="center",
                fill=palette["text_muted"],
                font=("Segoe UI", 9),
            )


__all__ = ["FlatTreeRow", "HardwarePanel", "collect_all_group_ids", "flatten_visible_rows"]
