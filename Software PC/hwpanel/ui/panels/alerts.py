"""Aba Alertas: regras aviso/crítico editáveis, alertas ativos e histórico da sessão."""

from __future__ import annotations

import logging
from typing import Any

import customtkinter as ctk

from core.alerts import (
    ALERT_LEVEL_CRITICAL,
    default_alert_rules,
    validate_alert_thresholds,
)
from core.commands import SaveConfig, SetAlertRules
from core.state import StateStore
from core.units import format_temp
from ui.panel_base import Panel
from ui.theme import COLORS, FONTS, format_timestamp, get_palette

logger = logging.getLogger("hwpanel.ui.alerts")


class AlertsPanel(Panel):
    """Painel de visualização de alertas ativos, histórico e edição de limites."""

    title: str = "Alertas"

    def __init__(self, master: Any, store: StateStore, **kwargs: Any) -> None:
        super().__init__(master, store, fg_color="transparent", **kwargs)
        self._syncing = False
        self._last_rules_key: Any = None
        self._rule_widgets: dict[str, tuple[ctk.BooleanVar, ctk.CTkEntry, ctk.CTkEntry]] = {}

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 6))
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            header,
            text="Alertas e Limites Térmicos",
            font=FONTS["page_title"],
            text_color=COLORS["text_primary"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        scroll.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        scroll.grid_columnconfigure(0, weight=1)

        # Seção 1: Alertas Ativos
        active_card = ctk.CTkFrame(
            scroll,
            fg_color=COLORS["bg_card"],
            border_color=COLORS["border"],
            border_width=1,
            corner_radius=10,
        )
        active_card.grid(row=0, column=0, sticky="ew", padx=4, pady=(0, 10))
        active_card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            active_card,
            text="Alertas Ativos Agora",
            font=FONTS["section_title"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(10, 4))
        self._active_label = ctk.CTkLabel(
            active_card,
            text="Nenhum alerta ativo — sistema operando dentro dos limites.",
            font=FONTS["body"],
            text_color=COLORS["status_ok"],
            justify="left",
            anchor="w",
        )
        self._active_label.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))

        # Seção 2: Regras Editáveis (limites sempre configurados em °C / %)
        rules_card = ctk.CTkFrame(
            scroll,
            fg_color=COLORS["bg_card"],
            border_color=COLORS["border"],
            border_width=1,
            corner_radius=10,
        )
        rules_card.grid(row=1, column=0, sticky="ew", padx=4, pady=(0, 10))
        rules_card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            rules_card,
            text="Regras por Sensor (limites internos em °C ou % • histerese 3°C • 5s sustentado)",
            font=FONTS["section_title"],
            anchor="w",
        ).grid(row=0, column=0, columnspan=4, sticky="w", padx=14, pady=(10, 6))

        defaults = default_alert_rules()
        for r_idx, (r_key, r_def) in enumerate(defaults.items(), start=1):
            en_var = ctk.BooleanVar(value=bool(r_def["enabled"]))
            ctk.CTkCheckBox(
                rules_card,
                text=f"{r_def['label']} ({r_def['unit']})",
                variable=en_var,
                onvalue=True,
                offvalue=False,
            ).grid(row=r_idx, column=0, sticky="w", padx=14, pady=3)

            w_frame = ctk.CTkFrame(rules_card, fg_color="transparent")
            w_frame.grid(row=r_idx, column=1, padx=6, pady=3)
            ctk.CTkLabel(w_frame, text="Aviso:", font=FONTS["small"]).pack(side="left", padx=3)
            w_entry = ctk.CTkEntry(w_frame, width=62)
            w_entry.insert(0, f"{r_def['warn']:g}")
            w_entry.pack(side="left")

            c_frame = ctk.CTkFrame(rules_card, fg_color="transparent")
            c_frame.grid(row=r_idx, column=2, padx=6, pady=3)
            ctk.CTkLabel(c_frame, text="Crítico:", font=FONTS["small"]).pack(side="left", padx=3)
            c_entry = ctk.CTkEntry(c_frame, width=62)
            c_entry.insert(0, f"{r_def['critical']:g}")
            c_entry.pack(side="left")

            self._rule_widgets[r_key] = (en_var, w_entry, c_entry)

        opt_row = len(defaults) + 1
        self._notify_tray_var = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            rules_card,
            text="Notificação na bandeja ao entrar em crítico (opcional)",
            variable=self._notify_tray_var,
            onvalue=True,
            offvalue=False,
        ).grid(row=opt_row, column=0, columnspan=3, sticky="w", padx=14, pady=(8, 3))

        self._rgb_override_var = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            rules_card,
            text="Mudar RGB temporariamente para vermelho em crítico (opcional)",
            variable=self._rgb_override_var,
            onvalue=True,
            offvalue=False,
        ).grid(row=opt_row + 1, column=0, columnspan=3, sticky="w", padx=14, pady=3)

        btn_row = ctk.CTkFrame(rules_card, fg_color="transparent")
        btn_row.grid(row=opt_row + 2, column=0, columnspan=3, sticky="w", padx=14, pady=(8, 4))
        ctk.CTkButton(
            btn_row,
            text="Salvar regras",
            width=130,
            command=self._on_save_rules,
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            btn_row,
            text="Padrões de fábrica",
            width=140,
            fg_color="#4B5563",
            hover_color="#374151",
            command=self._on_restore_default_rules,
        ).pack(side="left")

        self._feedback_lbl = ctk.CTkLabel(
            rules_card,
            text="",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        )
        self._feedback_lbl.grid(
            row=opt_row + 3, column=0, columnspan=3, sticky="w", padx=14, pady=(0, 10)
        )

        # Seção 3: Histórico da sessão
        hist_card = ctk.CTkFrame(
            scroll,
            fg_color=COLORS["bg_card"],
            border_color=COLORS["border"],
            border_width=1,
            corner_radius=10,
        )
        hist_card.grid(row=2, column=0, sticky="ew", padx=4, pady=(0, 10))
        hist_card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            hist_card,
            text="Histórico de Alertas da Sessão",
            font=FONTS["section_title"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(10, 4))
        self._history_label = ctk.CTkLabel(
            hist_card,
            text="Nenhum evento registrado nesta sessão.",
            font=FONTS["mono"],
            text_color=COLORS["text_secondary"],
            justify="left",
            anchor="w",
        )
        self._history_label.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))

    def _on_save_rules(self) -> None:
        defaults = default_alert_rules()
        new_rules: dict[str, dict[str, Any]] = {}
        for key, (en_var, w_entry, c_entry) in self._rule_widgets.items():
            try:
                w_val = float(w_entry.get().strip().replace(",", "."))
                c_val = float(c_entry.get().strip().replace(",", "."))
            except ValueError:
                self._feedback_lbl.configure(
                    text=f"Valor numérico inválido em '{defaults[key]['label']}'.",
                    text_color=COLORS["status_error"],
                )
                return
            ok, reason = validate_alert_thresholds(w_val, c_val)
            if not ok:
                self._feedback_lbl.configure(
                    text=f"{defaults[key]['label']}: {reason}",
                    text_color=COLORS["status_error"],
                )
                return
            rule = dict(defaults[key])
            rule["enabled"] = bool(en_var.get())
            rule["warn"] = w_val
            rule["critical"] = c_val
            new_rules[key] = rule

        self.store.enqueue_command(
            SetAlertRules(
                rules=new_rules,
                notify_tray=bool(self._notify_tray_var.get()),
                rgb_override=bool(self._rgb_override_var.get()),
            )
        )
        self.store.enqueue_command(SaveConfig())
        self._feedback_lbl.configure(
            text="Regras de alerta validadas e salvas com sucesso.",
            text_color=COLORS["status_ok"],
        )

    def _on_restore_default_rules(self) -> None:
        defaults = default_alert_rules()
        self.store.enqueue_command(SetAlertRules(rules=defaults))
        self.store.enqueue_command(SaveConfig())
        self._last_rules_key = None
        self.refresh()
        self._feedback_lbl.configure(
            text="Regras restauradas para os padrões recomendados.",
            text_color=COLORS["status_ok"],
        )

    def _fmt_val_display(self, val: float, unit: str, temp_unit: str) -> str:
        if unit == "°C":
            return format_temp(val, unit=temp_unit)
        return f"{val:.1f} {unit}"

    def refresh(self) -> None:
        palette = get_palette()
        cfg = self.store.get_config()
        temp_unit = str(getattr(cfg, "temp_unit", "C"))

        active = self.store.get_active_alerts()
        if not active:
            self._active_label.configure(
                text="Nenhum alerta ativo — sistema operando dentro dos limites.",
                text_color=palette["status_ok"],
            )
        else:
            lines: list[str] = []
            has_crit = False
            for a in active:
                lvl = "CRÍTICO" if a.level == ALERT_LEVEL_CRITICAL else "AVISO"
                if a.level == ALERT_LEVEL_CRITICAL:
                    has_crit = True
                v_disp = self._fmt_val_display(a.value, a.unit, temp_unit)
                th_disp = self._fmt_val_display(a.threshold, a.unit, temp_unit)
                lines.append(f"[{lvl}] {a.label}: {v_disp} (limite {th_disp})")
            self._active_label.configure(
                text="\n".join(lines),
                text_color=palette["status_error"] if has_crit else palette["status_disconnected"],
            )

        history = self.store.get_alert_history()
        if not history:
            self._history_label.configure(text="Nenhum evento registrado nesta sessão.")
        else:
            h_lines: list[str] = []
            for h in reversed(history[-20:]):
                lvl = "CRÍTICO" if h.level == ALERT_LEVEL_CRITICAL else "AVISO  "
                v_disp = self._fmt_val_display(h.value, h.unit, temp_unit)
                h_lines.append(f"{format_timestamp(h.ts)}  [{lvl}]  {h.label}: {v_disp}")
            self._history_label.configure(text="\n".join(h_lines))

        if cfg is not None:
            rules = getattr(cfg, "alert_rules", None)
            if isinstance(rules, dict):
                r_key = (
                    tuple(
                        (k, bool(v.get("enabled", True)), float(v["warn"]), float(v["critical"]))
                        for k, v in sorted(rules.items())
                    ),
                    bool(getattr(cfg, "alert_notify_tray", False)),
                    bool(getattr(cfg, "alert_rgb_override", False)),
                )
                if r_key != self._last_rules_key:
                    for key, (en_var, w_entry, c_entry) in self._rule_widgets.items():
                        r_data = rules.get(key)
                        if isinstance(r_data, dict):
                            en_var.set(bool(r_data.get("enabled", True)))
                            w_entry.delete(0, "end")
                            w_entry.insert(0, f"{float(r_data['warn']):g}")
                            c_entry.delete(0, "end")
                            c_entry.insert(0, f"{float(r_data['critical']):g}")
                    self._notify_tray_var.set(bool(getattr(cfg, "alert_notify_tray", False)))
                    self._rgb_override_var.set(bool(getattr(cfg, "alert_rgb_override", False)))
                    self._last_rules_key = r_key


__all__ = ["AlertsPanel"]
