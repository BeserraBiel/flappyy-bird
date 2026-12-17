"""Assistente de Primeira Execução (FirstRunWizard) e verificação guiada de pré-requisitos.

A janela executa ``run_prereq_checks`` em thread de trabalho com barra de progresso
indeterminada e entrega os resultados na thread Tk via ``after(0, ...)`` para nunca
congelar a interface. NUNCA importa ``backends/*``.
"""

from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
import webbrowser
from collections.abc import Callable, Sequence
from tkinter import filedialog
from typing import Any

import customtkinter as ctk

from core.commands import SaveConfig, SetOpenRgbSettings
from core.paths import load_packaging_module
from core.prereqs import (
    DEFAULT_CHECK_BUDGET_S,
    DEFAULT_OPENRGB_HOST,
    DEFAULT_OPENRGB_PORT,
    PREREQ_OPENRGB,
    PrereqProbes,
    PrereqResult,
    PrereqStatus,
    is_official_url,
    run_prereq_checks,
)
from core.state import StateStore
from ui.theme import COLORS, FONTS

logger = logging.getLogger(__name__)

WIZARD_ANTICHEAT_NOTICE = (
    "Aviso anti-cheat: jogos com anti-cheat de kernel (Riot Vanguard, Easy Anti-Cheat / EAC, "
    "BattlEye) podem bloquear ou sinalizar o driver Ring0 do LibreHardwareMonitor ou o OSD do "
    "RTSS. Desative os backends afetados ou feche o HwPanel antes de jogar títulos incompatíveis."
)

# (rótulo, cor de fundo do badge, cor do texto do badge)
PREREQ_BADGE_STYLES: dict[PrereqStatus, tuple[str, str, str]] = {
    PrereqStatus.OK: ("OK", "#16A34A", "#F8FAFC"),
    PrereqStatus.WARN: ("AVISO", "#CA8A04", "#0F172A"),
    PrereqStatus.MISSING: ("AUSENTE", "#DC2626", "#F8FAFC"),
}


# ---------------------------------------------------------------------------
# Helpers puros / testáveis sem display
# ---------------------------------------------------------------------------
def open_official_url(
    url: str,
    *,
    opener: Callable[[str], Any] = webbrowser.open,
) -> bool:
    """Abre ``url`` no navegador APENAS se pertencer estritamente à allowlist oficial."""
    if not is_official_url(url):
        logger.warning("Bloqueada tentativa de abrir URL fora da allowlist oficial: %r", url)
        return False
    try:
        opener(url)
        return True
    except Exception as exc:
        logger.warning("Falha ao abrir URL oficial '%s': %s", url, exc)
        return False


def enqueue_openrgb_executable_selection(store: StateStore, selected_path: str) -> bool:
    """Enfileira ``SetOpenRgbSettings`` + ``SaveConfig`` para o executável escolhido."""
    cleaned = (selected_path or "").strip()
    if not cleaned:
        return False
    cfg = store.get_config()
    auto_launch = bool(getattr(cfg, "openrgb_auto_launch", False)) if cfg is not None else False
    store.enqueue_command(SetOpenRgbSettings(path=cleaned, auto_launch=auto_launch))
    store.enqueue_command(SaveConfig())
    return True


def launch_openrgb_server(
    openrgb_path: str = "",
    host: str = DEFAULT_OPENRGB_HOST,
    port: int = DEFAULT_OPENRGB_PORT,
    *,
    loader: Callable[[str], Any] = load_packaging_module,
    startup_timeout_s: float = 4.5,
) -> tuple[bool, str]:
    """Tenta iniciar o servidor SDK do OpenRGB via ``packaging/openrgb_launcher.py``."""
    try:
        launcher_mod = loader("openrgb_launcher")
    except FileNotFoundError:
        msg = (
            "Módulo openrgb_launcher indisponível. Abra o OpenRGB manualmente, vá à aba "
            "'SDK Server' e clique em 'Start Server' (ou execute OpenRGB.exe --server)."
        )
        logger.info("%s", msg)
        return False, msg
    except Exception as exc:
        msg = (
            f"Não foi possível carregar openrgb_launcher ({exc}). "
            "Abra o OpenRGB manualmente com o servidor SDK ativado."
        )
        logger.warning("%s", msg)
        return False, msg

    launcher_cls = getattr(launcher_mod, "OpenRgbLauncher", None)
    if launcher_cls is None:
        msg = (
            "openrgb_launcher não expõe OpenRgbLauncher. "
            "Abra o OpenRGB manualmente com o servidor SDK ativado."
        )
        logger.warning("%s", msg)
        return False, msg

    try:
        launcher = launcher_cls(
            executable_path=openrgb_path or None,
            host=host,
            port=int(port),
            startup_timeout_s=max(0.5, float(startup_timeout_s)),
        )
        started = bool(launcher.ensure_running())
    except Exception as exc:
        msg = (
            f"Falha ao iniciar o OpenRGB ({exc}). "
            "Abra o OpenRGB manualmente na aba 'SDK Server' → 'Start Server'."
        )
        logger.warning("%s", msg)
        return False, msg

    if started:
        return True, f"Servidor OpenRGB SDK ativo em {host}:{port}."
    return (
        False,
        "Não foi possível iniciar o servidor OpenRGB automaticamente. "
        "Verifique o caminho de OpenRGB.exe ou abra-o manualmente com --server.",
    )


def wizard_continue_button_label(results: Sequence[PrereqResult] | None) -> str:
    """Retorna ``'Concluir'`` se todos os itens estiverem OK, senão ``'Continuar mesmo assim'``."""
    if results and all(r.status == PrereqStatus.OK for r in results):
        return "Concluir"
    return "Continuar mesmo assim"


# ---------------------------------------------------------------------------
# Janela modal do Assistente de Primeira Execução
# ---------------------------------------------------------------------------
class FirstRunWizard(ctk.CTkToplevel):
    """Janela modal de primeira execução que verifica pré-requisitos sem bloquear o uso."""

    def __init__(
        self,
        master: Any,
        store: StateStore,
        *,
        on_complete: Callable[[], None] | None = None,
        probes: PrereqProbes | None = None,
        open_url_fn: Callable[[str], Any] = webbrowser.open,
        browse_file_fn: Callable[..., str] | None = None,
        launcher_loader: Callable[[str], Any] = load_packaging_module,
        check_budget_s: float = DEFAULT_CHECK_BUDGET_S,
        auto_start: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(master, **kwargs)
        self._store = store
        self._on_complete = on_complete
        self._probes = probes
        self._open_url_fn = open_url_fn
        self._browse_file_fn = browse_file_fn or filedialog.askopenfilename
        self._launcher_loader = launcher_loader
        self._check_budget_s = max(0.5, float(check_budget_s))

        self._closed = False
        self._checking = False
        self._launching_openrgb = False
        self._override_openrgb_path: str | None = None
        self._results: list[PrereqResult] = []
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._poll_job: str | None = None

        self.title("HwPanel — Assistente de Pré-requisitos")
        self.geometry("760x640")
        self.minsize(640, 520)
        self.configure(fg_color=COLORS["bg_root"])
        self.protocol("WM_DELETE_WINDOW", self._handle_close_only)

        self._build_ui()

        try:
            self.transient(master)
            self.grab_set()
        except tk.TclError:
            logger.debug("Não foi possível definir modal transient/grab_set no FirstRunWizard.")

        if auto_start:
            self.start_checks()

    @property
    def results(self) -> list[PrereqResult]:
        """Retorna cópia dos últimos resultados de verificação."""
        return list(self._results)

    def _get_openrgb_params(self) -> tuple[str, str, int]:
        """Lê parâmetros atuais do OpenRGB do ``StateStore`` (ou override recém-escolhido)."""
        cfg = self._store.get_config()
        cfg_path = str(getattr(cfg, "openrgb_path", "") or "") if cfg is not None else ""
        path = self._override_openrgb_path if self._override_openrgb_path is not None else cfg_path
        host = (
            str(getattr(cfg, "openrgb_host", DEFAULT_OPENRGB_HOST) or DEFAULT_OPENRGB_HOST)
            if cfg is not None
            else DEFAULT_OPENRGB_HOST
        )
        port = (
            int(getattr(cfg, "openrgb_port", DEFAULT_OPENRGB_PORT) or DEFAULT_OPENRGB_PORT)
            if cfg is not None
            else DEFAULT_OPENRGB_PORT
        )
        return path, host, port

    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # Cabeçalho
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=20, pady=(18, 6))
        header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header,
            text="Verificação de Pré-requisitos do HwPanel",
            font=FONTS["page_title"],
            text_color=COLORS["text_primary"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            header,
            text=(
                "Verificamos privilégios, DLLs de sensores, OpenRGB, RTSS e possíveis conflitos "
                "de software RGB. Você pode continuar usando o HwPanel mesmo se algum item "
                "estiver ausente."
            ),
            font=FONTS["body"],
            text_color=COLORS["text_secondary"],
            justify="left",
            wraplength=700,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", pady=(4, 0))

        # Barra de progresso indeterminada + feedback
        progress_frame = ctk.CTkFrame(self, fg_color="transparent")
        progress_frame.grid(row=1, column=0, sticky="ew", padx=20, pady=(4, 8))
        progress_frame.grid_columnconfigure(0, weight=1)

        self._status_label = ctk.CTkLabel(
            progress_frame,
            text="Preparando verificação de pré-requisitos...",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        )
        self._status_label.grid(row=0, column=0, sticky="ew", pady=(0, 4))

        self._progress = ctk.CTkProgressBar(
            progress_frame,
            mode="indeterminate",
            progress_color=COLORS["accent"],
            fg_color=COLORS["progress_track"],
            height=8,
        )
        self._progress.grid(row=1, column=0, sticky="ew")

        # Área rolável com os cards de pré-requisitos
        self._results_scroll = ctk.CTkScrollableFrame(
            self,
            fg_color=COLORS["bg_surface"],
            border_color=COLORS["border"],
            border_width=1,
            corner_radius=10,
        )
        self._results_scroll.grid(row=2, column=0, sticky="nsew", padx=20, pady=(0, 10))
        self._results_scroll.grid_columnconfigure(0, weight=1)

        # Aviso de anti-cheat de kernel (regra global)
        anticheat_frame = ctk.CTkFrame(
            self,
            fg_color=COLORS["banner_warn_bg"],
            border_color=COLORS["banner_warn_border"],
            border_width=1,
            corner_radius=8,
        )
        anticheat_frame.grid(row=3, column=0, sticky="ew", padx=20, pady=(0, 10))
        anticheat_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            anticheat_frame,
            text=WIZARD_ANTICHEAT_NOTICE,
            font=FONTS["small"],
            text_color=COLORS["banner_warn_text"],
            justify="left",
            wraplength=690,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=12, pady=8)

        # Rodapé de ações (botão Continuar/Concluir SEMPRE habilitado)
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=4, column=0, sticky="ew", padx=20, pady=(0, 16))
        footer.grid_columnconfigure(0, weight=1)

        self._feedback_label = ctk.CTkLabel(
            footer,
            text="",
            font=FONTS["small"],
            text_color=COLORS["text_secondary"],
            anchor="w",
            justify="left",
            wraplength=360,
        )
        self._feedback_label.grid(row=0, column=0, sticky="w")

        btn_box = ctk.CTkFrame(footer, fg_color="transparent")
        btn_box.grid(row=0, column=1, sticky="e")

        self._recheck_btn = ctk.CTkButton(
            btn_box,
            text="Verificar novamente",
            command=self.start_checks,
            fg_color=COLORS["bg_card_alt"],
            hover_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            width=155,
        )
        self._recheck_btn.pack(side="left", padx=(0, 10))

        self._continue_btn = ctk.CTkButton(
            btn_box,
            text="Continuar mesmo assim",
            command=self._handle_complete,
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color="#0F172A",
            font=FONTS["body_bold"],
            width=185,
        )
        self._continue_btn.pack(side="left")

    def _enqueue_ui(self, callback: Callable[[], None]) -> None:
        """Enfileira ``callback`` a partir de thread de trabalho sem tocar Tcl/Tk."""
        if not self._closed:
            self._ui_queue.put(callback)

    def _ensure_ui_poll(self) -> None:
        """Agenda drenagem da fila na thread Tk via ``after(...)`` quando há trabalho ativo."""
        if self._closed or self._poll_job is not None:
            return
        try:
            self._poll_job = self.after(30, self._drain_ui_queue)
        except tk.TclError:
            self._poll_job = None

    def _drain_ui_queue(self) -> None:
        """Executa callbacks entregues pelas threads de trabalho na thread principal Tk."""
        self._poll_job = None
        if self._closed:
            return
        while True:
            try:
                cb = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if self._closed:
                return
            try:
                cb()
            except tk.TclError:
                return
        if (self._checking or self._launching_openrgb) and not self._closed:
            self._ensure_ui_poll()

    def _set_checking_state(self, active: bool, message: str) -> None:
        self._checking = active
        self._status_label.configure(text=message)
        if active:
            self._recheck_btn.configure(state="disabled")
            self._progress.grid()
            self._progress.start()
        else:
            self._progress.stop()
            self._progress.grid_remove()
            self._recheck_btn.configure(state="normal")
        # Botão Continuar/Concluir NUNCA é desabilitado
        self._continue_btn.configure(state="normal")

    def start_checks(self) -> None:
        """Dispara ``run_prereq_checks`` em thread de trabalho sem bloquear a UI."""
        if self._checking or self._closed:
            return

        self._set_checking_state(True, "Verificando pré-requisitos do sistema (até 5 s)...")
        self._ensure_ui_poll()
        openrgb_path, host, port = self._get_openrgb_params()

        def _worker() -> None:
            try:
                results = run_prereq_checks(
                    openrgb_path=openrgb_path,
                    openrgb_host=host,
                    openrgb_port=port,
                    probes=self._probes,
                    budget_s=self._check_budget_s,
                )
            except Exception as exc:
                logger.exception("Erro inesperado ao verificar pré-requisitos: %s", exc)
                results = []
            self._enqueue_ui(lambda: self._on_checks_finished(results))

        threading.Thread(target=_worker, name="hwpanel-prereq-wizard", daemon=True).start()

    def _on_checks_finished(self, results: list[PrereqResult]) -> None:
        if self._closed:
            return
        self._results = list(results)
        self._render_results(results)

        ok_count = sum(1 for r in results if r.status == PrereqStatus.OK)
        total = len(results)
        self._set_checking_state(
            False,
            f"Verificação concluída: {ok_count}/{total} pré-requisitos prontos.",
        )
        self._continue_btn.configure(text=wizard_continue_button_label(results))

    def _render_results(self, results: Sequence[PrereqResult]) -> None:
        for child in self._results_scroll.winfo_children():
            child.destroy()

        if not results:
            ctk.CTkLabel(
                self._results_scroll,
                text="Não foi possível obter os resultados da verificação.",
                font=FONTS["body"],
                text_color=COLORS["text_muted"],
            ).grid(row=0, column=0, sticky="w", padx=12, pady=12)
            return

        for idx, item in enumerate(results):
            self._build_result_card(idx, item)

    def _build_result_card(self, row: int, item: PrereqResult) -> None:
        card = ctk.CTkFrame(
            self._results_scroll,
            fg_color=COLORS["bg_card"],
            border_color=COLORS["border"],
            border_width=1,
            corner_radius=8,
        )
        card.grid(row=row, column=0, sticky="ew", padx=6, pady=(0, 8))
        card.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))
        top.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            top,
            text=item.name,
            font=FONTS["card_title"],
            text_color=COLORS["text_primary"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        badge_text, badge_bg, badge_fg = PREREQ_BADGE_STYLES[item.status]
        badge = ctk.CTkLabel(
            top,
            text=f"  {badge_text}  ",
            font=FONTS["badge"],
            fg_color=badge_bg,
            text_color=badge_fg,
            corner_radius=6,
        )
        badge.grid(row=0, column=1, sticky="e")

        ctk.CTkLabel(
            card,
            text=item.detail,
            font=FONTS["body"],
            text_color=COLORS["text_secondary"],
            justify="left",
            wraplength=650,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 4))

        if item.action:
            ctk.CTkLabel(
                card,
                text=f"Ação recomendada: {item.action}",
                font=FONTS["small"],
                text_color=COLORS["text_muted"],
                justify="left",
                wraplength=650,
                anchor="w",
            ).grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 6))

        actions_row = ctk.CTkFrame(card, fg_color="transparent")
        has_actions = False

        if item.url and is_official_url(item.url):
            has_actions = True
            ctk.CTkButton(
                actions_row,
                text="Abrir página oficial",
                command=lambda u=item.url: self._handle_open_url(u),
                fg_color=COLORS["bg_card_alt"],
                hover_color=COLORS["border"],
                text_color=COLORS["text_primary"],
                height=28,
                width=145,
            ).pack(side="left", padx=(0, 8))

        if item.name == PREREQ_OPENRGB:
            has_actions = True
            ctk.CTkButton(
                actions_row,
                text="Procurar executável...",
                command=self._handle_browse_openrgb,
                fg_color=COLORS["bg_card_alt"],
                hover_color=COLORS["border"],
                text_color=COLORS["text_primary"],
                height=28,
                width=160,
            ).pack(side="left", padx=(0, 8))

            if item.status != PrereqStatus.OK:
                ctk.CTkButton(
                    actions_row,
                    text="Iniciar OpenRGB com servidor",
                    command=self._handle_start_openrgb,
                    fg_color=COLORS["nav_active"],
                    hover_color=COLORS["accent_hover"],
                    text_color=COLORS["text_primary"],
                    height=28,
                    width=205,
                ).pack(side="left")

        if has_actions:
            actions_row.grid(row=3, column=0, sticky="w", padx=12, pady=(2, 10))
        else:
            card.grid_configure(pady=(0, 8))

    def _handle_open_url(self, url: str) -> None:
        if open_official_url(url, opener=self._open_url_fn):
            self._feedback_label.configure(text=f"Página oficial aberta: {url}")
        else:
            self._feedback_label.configure(text="URL não autorizada ou falha ao abrir navegador.")

    def _handle_browse_openrgb(self) -> None:
        selected = self._browse_file_fn(
            title="Selecionar OpenRGB.exe",
            filetypes=[("Executável Windows", "*.exe"), ("Todos os arquivos", "*.*")],
        )
        if not selected:
            return
        if enqueue_openrgb_executable_selection(self._store, selected):
            self._override_openrgb_path = selected
            self._feedback_label.configure(
                text="Caminho do OpenRGB salvo na fila. Verificando novamente..."
            )
            self.start_checks()

    def _handle_start_openrgb(self) -> None:
        if self._launching_openrgb or self._closed:
            return
        self._launching_openrgb = True
        self._feedback_label.configure(text="Iniciando OpenRGB com servidor SDK...")
        self._ensure_ui_poll()
        openrgb_path, host, port = self._get_openrgb_params()

        def _worker() -> None:
            ok, msg = launch_openrgb_server(
                openrgb_path=openrgb_path,
                host=host,
                port=port,
                loader=self._launcher_loader,
            )
            self._enqueue_ui(lambda: self._on_openrgb_launch_done(ok, msg))

        threading.Thread(target=_worker, name="hwpanel-openrgb-launch", daemon=True).start()

    def _on_openrgb_launch_done(self, ok: bool, message: str) -> None:
        self._launching_openrgb = False
        if self._closed:
            return
        self._feedback_label.configure(text=message)
        if ok:
            self.start_checks()

    def _release_and_destroy(self) -> None:
        self._closed = True
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except tk.TclError:
                pass
            self._poll_job = None
        try:
            self._progress.stop()
        except Exception:
            pass
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass

    def _handle_complete(self) -> None:
        """Executa ``on_complete`` (marca ``first_run_done`` e salva) e fecha o wizard."""
        if self._on_complete is not None:
            try:
                self._on_complete()
            except Exception as exc:
                logger.warning("Erro no callback on_complete do FirstRunWizard: %s", exc)
        self._release_and_destroy()

    def _handle_close_only(self) -> None:
        """Fecha o wizard pelo botão X sem bloquear o aplicativo."""
        self._release_and_destroy()


__all__ = [
    "PREREQ_BADGE_STYLES",
    "WIZARD_ANTICHEAT_NOTICE",
    "FirstRunWizard",
    "enqueue_openrgb_executable_selection",
    "launch_openrgb_server",
    "open_official_url",
    "wizard_continue_button_label",
]
