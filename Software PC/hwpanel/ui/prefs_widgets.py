"""Widgets reutilizáveis de preferências visuais (Tema e Unidade de Temperatura)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import customtkinter as ctk

from core.commands import SetTempUnit
from core.state import StateStore
from core.units import normalize_temp_unit
from ui.theme import (
    FONTS,
    apply_theme,
    apply_unit,
    get_palette,
    normalize_theme_mode,
)

logger = logging.getLogger(__name__)

THEME_LABEL_TO_MODE: dict[str, str] = {
    "Sistema": "system",
    "Claro": "light",
    "Escuro": "dark",
}
THEME_MODE_TO_LABEL: dict[str, str] = {v: k for k, v in THEME_LABEL_TO_MODE.items()}

UNIT_LABEL_TO_CODE: dict[str, str] = {
    "°C": "C",
    "°F": "F",
}
UNIT_CODE_TO_LABEL: dict[str, str] = {v: k for k, v in UNIT_LABEL_TO_CODE.items()}


def theme_label_to_mode(label: str) -> str:
    """Converte o rótulo da UI (``'Sistema' | 'Claro' | 'Escuro'``) para o código de tema."""
    if label in THEME_LABEL_TO_MODE:
        return THEME_LABEL_TO_MODE[label]
    return normalize_theme_mode(label)


def theme_mode_to_label(mode: str) -> str:
    """Converte o código de tema (``'system' | 'light' | 'dark'``) para rótulo em português."""
    return THEME_MODE_TO_LABEL[normalize_theme_mode(mode)]


def unit_label_to_code(label: str) -> str:
    """Converte o rótulo da UI (``'°C' | '°F'``) para código de unidade (``'C' | 'F'``)."""
    if label in UNIT_LABEL_TO_CODE:
        return UNIT_LABEL_TO_CODE[label]
    return normalize_temp_unit(label)


def unit_code_to_label(unit: str) -> str:
    """Converte código de unidade (``'C' | 'F'``) para rótulo da UI (``'°C' | '°F'``)."""
    return UNIT_CODE_TO_LABEL[normalize_temp_unit(unit)]


def dispatch_unit_change(store: StateStore, unit: str) -> str:
    """Aplica a unidade na camada de tema e enfileira ``SetTempUnit`` no ``StateStore``."""
    normalized = apply_unit(unit)
    store.enqueue_command(SetTempUnit(unit=normalized))
    return normalized


class PreferencesSection(ctk.CTkFrame):
    """Seção reutilizável de Aparência (Tema) e Unidade de Temperatura (°C / °F).

    Projetada para ser encaixada em ``SettingsPanel`` e sincronizada com ``StateStore``.
    """

    def __init__(
        self,
        master: Any,
        store: StateStore,
        *,
        on_theme_changed: Callable[[str], None] | None = None,
        on_unit_changed: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(master, **kwargs)
        self.store = store
        self._on_theme_changed = on_theme_changed
        self._on_unit_changed = on_unit_changed
        self._syncing = False
        self._last_pref_key: tuple[str, str] | None = None

        self._build_ui()
        self.sync_from_store()

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        palette = get_palette()

        self._title_label = ctk.CTkLabel(
            self,
            text="Aparência e unidades",
            font=ctk.CTkFont(*FONTS["card_title"]),
        )
        self._title_label.grid(row=0, column=0, sticky="w", padx=12, pady=(10, 6))

        # Linha 1: Tema
        theme_row = ctk.CTkFrame(self, fg_color="transparent")
        theme_row.grid(row=1, column=0, sticky="ew", padx=12, pady=4)
        theme_row.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(theme_row, text="Tema da interface:").grid(
            row=0, column=0, sticky="w", padx=(0, 12)
        )
        self._theme_selector = ctk.CTkSegmentedButton(
            theme_row,
            values=list(THEME_LABEL_TO_MODE.keys()),
            command=self._handle_theme_selected,
        )
        self._theme_selector.set("Sistema")
        self._theme_selector.grid(row=0, column=1, sticky="w")

        # Linha 2: Unidade de temperatura
        unit_row = ctk.CTkFrame(self, fg_color="transparent")
        unit_row.grid(row=2, column=0, sticky="ew", padx=12, pady=4)
        unit_row.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(unit_row, text="Unidade de temperatura:").grid(
            row=0, column=0, sticky="w", padx=(0, 12)
        )
        self._unit_selector = ctk.CTkSegmentedButton(
            unit_row,
            values=list(UNIT_LABEL_TO_CODE.keys()),
            command=self._handle_unit_selected,
        )
        self._unit_selector.set("°C")
        self._unit_selector.grid(row=0, column=1, sticky="w")

        # Feedback discreto
        self._feedback_label = ctk.CTkLabel(
            self,
            text="Limites térmicos internos permanecem em °C; a conversão é apenas visual.",
            text_color=palette["text_muted"],
            font=ctk.CTkFont(*FONTS["small"]),
            justify="left",
            wraplength=600,
        )
        self._feedback_label.grid(row=3, column=0, sticky="w", padx=12, pady=(4, 10))

    def _handle_theme_selected(self, label: str) -> None:
        if self._syncing:
            return
        mode = theme_label_to_mode(label)
        resolved = apply_theme(mode)
        palette = get_palette(resolved)
        self._feedback_label.configure(
            text=f"Tema aplicado: {theme_mode_to_label(mode)} (efetivo: {resolved}).",
            text_color=palette["text_muted"],
        )
        if self._on_theme_changed is not None:
            try:
                self._on_theme_changed(mode)
            except Exception as exc:
                logger.warning("Callback on_theme_changed falhou: %s", exc)

    def _handle_unit_selected(self, label: str) -> None:
        if self._syncing:
            return
        code = dispatch_unit_change(self.store, unit_label_to_code(label))
        palette = get_palette()
        self._feedback_label.configure(
            text=f"Unidade de temperatura alterada para {unit_code_to_label(code)}.",
            text_color=palette["text_muted"],
        )
        if self._on_unit_changed is not None:
            try:
                self._on_unit_changed(code)
            except Exception as exc:
                logger.warning("Callback on_unit_changed falhou: %s", exc)

    def sync_from_store(self) -> None:
        """Sincroniza seletores de tema e unidade com ``HwPanelConfig`` no ``StateStore``."""
        cfg = self.store.get_config()
        if cfg is None:
            return

        theme_mode = normalize_theme_mode(getattr(cfg, "theme", "system"))
        temp_unit = normalize_temp_unit(getattr(cfg, "temp_unit", "C"))
        pref_key = (theme_mode, temp_unit)
        if pref_key == self._last_pref_key:
            return

        self._syncing = True
        try:
            self._theme_selector.set(theme_mode_to_label(theme_mode))
            self._unit_selector.set(unit_code_to_label(temp_unit))
            apply_unit(temp_unit)
            self._last_pref_key = pref_key
        finally:
            self._syncing = False

    def refresh(self) -> None:
        """Alias para ``sync_from_store()`` compatível com o loop de refresh dos painéis."""
        self.sync_from_store()


__all__ = [
    "PreferencesSection",
    "THEME_LABEL_TO_MODE",
    "THEME_MODE_TO_LABEL",
    "UNIT_CODE_TO_LABEL",
    "UNIT_LABEL_TO_CODE",
    "dispatch_unit_change",
    "theme_label_to_mode",
    "theme_mode_to_label",
    "unit_code_to_label",
    "unit_label_to_code",
]
