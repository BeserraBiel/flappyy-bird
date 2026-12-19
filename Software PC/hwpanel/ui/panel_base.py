"""Interface base dos painéis da GUI do HwPanel."""

from __future__ import annotations

from typing import Any

import customtkinter as ctk

from core.state import StateStore


class Panel(ctk.CTkFrame):
    """Classe base para todas as telas da interface gráfica do HwPanel.

    Cada subclasse recebe ``store: StateStore`` para leitura de telemetria/saúde
    e envio de comandos pela fila, nunca tocando backends de hardware diretamente.
    """

    title: str = "Painel"

    def __init__(self, master: Any, store: StateStore, **kwargs: Any) -> None:
        super().__init__(master, **kwargs)
        self.store = store

    def refresh(self) -> None:
        """Atualiza a interface a partir do ``StateStore`` (chamado a cada 500 ms)."""
        return None
