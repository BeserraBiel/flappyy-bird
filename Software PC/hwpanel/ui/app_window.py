"""Janela principal CustomTkinter do HwPanel: sidebar, painéis dinâmicos, DPI e instância única."""

from __future__ import annotations

import ctypes
import importlib
import logging
import time
from collections.abc import Callable
from typing import Any

import customtkinter as ctk

from core.state import StateStore
from ui.panel_base import Panel
from ui.theme import COLORS, FONTS
from ui.tray import TrayController

logger = logging.getLogger("hwpanel.ui.app_window")

WINDOW_TITLE = "HwPanel"
MUTEX_NAME = "Local\\HwPanel_SingleInstance_Mutex"
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9
REFRESH_INTERVAL_MS = 500
REFRESH_WARN_THRESHOLD_MS = 30.0

PANEL_REGISTRY: tuple[tuple[str, str, str, str], ...] = (
    ("dashboard", "Início", "ui.panels.dashboard", "DashboardPanel"),
    ("hardware", "Hardware", "ui.panels.hardware", "HardwarePanel"),
    ("alerts", "Alertas", "ui.panels.alerts", "AlertsPanel"),
    ("lighting", "Iluminação", "ui.panels.lighting", "LightingPanel"),
    ("osd", "OSD", "ui.panels.osd", "OsdPanel"),
    ("status", "Status", "ui.panels.status", "StatusPanel"),
    ("settings", "Configurações", "ui.panels.settings", "SettingsPanel"),
)


def set_dpi_awareness() -> bool:
    """Configura DPI awareness no Windows (Per-Monitor com fallback legacy)."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return False

    try:
        shcore = getattr(windll, "shcore", None)
        if shcore is not None:
            # 2 = PROCESS_PER_MONITOR_DPI_AWARE
            hr = shcore.SetProcessDpiAwareness(2)
            if hr == 0:
                return True
    except Exception as exc:
        logger.debug("SetProcessDpiAwareness(2) falhou; tentando fallback: %s", exc)

    try:
        user32 = getattr(windll, "user32", None)
        if user32 is not None:
            return bool(user32.SetProcessDPIAware())
    except Exception as exc:
        logger.debug("SetProcessDPIAware() falhou: %s", exc)

    return False


class SingleInstanceMutex:
    """Garante instância única do HwPanel via mutex nomeado Win32."""

    def __init__(
        self,
        name: str = MUTEX_NAME,
        *,
        kernel32: Any | None = None,
        user32: Any | None = None,
    ) -> None:
        self.name = name
        windll = getattr(ctypes, "windll", None)
        self._kernel32 = kernel32 if kernel32 is not None else getattr(windll, "kernel32", None)
        self._user32 = user32 if user32 is not None else getattr(windll, "user32", None)
        self._handle: Any | None = None
        self.already_exists: bool = False

    def acquire(self) -> bool:
        """Tenta adquirir o mutex nomeado.

        Retorna ``False`` se outra instância já estiver em execução
        (``GetLastError() == 183``), ou ``True`` caso contrário.
        """
        if self._kernel32 is None:
            return True

        try:
            handle = self._kernel32.CreateMutexW(None, False, self.name)
            last_error = int(self._kernel32.GetLastError())
        except Exception as exc:
            logger.warning("Falha ao criar mutex de instância única: %s", exc)
            return True

        if last_error == ERROR_ALREADY_EXISTS:
            self.already_exists = True
            if handle:
                try:
                    self._kernel32.CloseHandle(handle)
                except Exception:
                    pass
            return False

        self._handle = handle
        self.already_exists = False
        return True

    def bring_existing_to_front(self, window_title: str = WINDOW_TITLE) -> bool:
        """Localiza a janela existente pelo título e a traz para o primeiro plano."""
        if self._user32 is None:
            return False

        try:
            hwnd = self._user32.FindWindowW(None, window_title)
            if not hwnd:
                return False
            self._user32.ShowWindow(hwnd, SW_RESTORE)
            self._user32.SetForegroundWindow(hwnd)
            return True
        except Exception as exc:
            logger.warning("Falha ao ativar janela existente '%s': %s", window_title, exc)
            return False

    def release(self) -> None:
        """Libera o handle do mutex de forma segura e idempotente."""
        handle = self._handle
        self._handle = None
        if handle and self._kernel32 is not None:
            try:
                self._kernel32.CloseHandle(handle)
            except Exception as exc:
                logger.debug("Erro ignorado ao liberar mutex: %s", exc)

    def __enter__(self) -> SingleInstanceMutex:
        self.acquire()
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()


def load_panel_class(
    module_path: str,
    class_name: str,
) -> tuple[type[Panel] | None, str | None]:
    """Importa dinamicamente uma subclasse de ``Panel`` sem propagar exceções."""
    try:
        module = importlib.import_module(module_path)
    except Exception as exc:
        msg = f"Falha ao importar módulo '{module_path}': {exc}"
        logger.warning("%s", msg)
        return None, msg

    cls = getattr(module, class_name, None)
    if cls is None:
        msg = f"Classe '{class_name}' não encontrada em '{module_path}'."
        logger.warning("%s", msg)
        return None, msg

    if not isinstance(cls, type) or not issubclass(cls, Panel):
        msg = f"'{module_path}.{class_name}' não é uma subclasse válida de ui.panel_base.Panel."
        logger.warning("%s", msg)
        return None, msg

    return cls, None


class ErrorPlaceholderPanel(Panel):
    """Painel isolado exibido quando uma tela falha ao importar ou instanciar."""

    title: str = "Erro"

    def __init__(
        self,
        master: Any,
        store: StateStore,
        *,
        panel_title: str = "Painel",
        error_message: str = "Erro desconhecido ao carregar o painel.",
        **kwargs: Any,
    ) -> None:
        super().__init__(master, store, fg_color="transparent", **kwargs)
        self.title = panel_title
        self.error_message = error_message

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)

        card = ctk.CTkFrame(
            self,
            fg_color=COLORS["banner_danger_bg"],
            border_color=COLORS["banner_danger_border"],
            border_width=1,
            corner_radius=12,
        )
        card.grid(row=0, column=0, padx=24, pady=24, sticky="ew")
        card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            card,
            text=f"Painel '{panel_title}' indisponível",
            font=FONTS["page_title"],
            text_color=COLORS["banner_danger_text"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 6))

        ctk.CTkLabel(
            card,
            text=(
                "Este painel falhou ao carregar, mas os demais painéis e serviços "
                "do HwPanel continuam operando normalmente."
            ),
            font=FONTS["body"],
            text_color=COLORS["text_secondary"],
            justify="left",
            wraplength=680,
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 8))

        ctk.CTkLabel(
            card,
            text=error_message,
            font=FONTS["mono"],
            text_color=COLORS["banner_danger_text"],
            justify="left",
            wraplength=680,
            anchor="w",
        ).grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 16))

    def refresh(self) -> None:
        """No-op seguro para o placeholder de erro."""
        return None


def instantiate_panel(
    master: Any,
    store: StateStore,
    *,
    panel_title: str,
    module_path: str,
    class_name: str,
) -> Panel:
    """Carrega e instancia um painel ou retorna ``ErrorPlaceholderPanel`` em caso de falha."""
    cls, err = load_panel_class(module_path, class_name)
    if cls is None:
        return ErrorPlaceholderPanel(
            master,
            store,
            panel_title=panel_title,
            error_message=err or "Falha ao carregar classe do painel.",
        )
    try:
        return cls(master, store)
    except Exception as exc:
        msg = f"Falha ao instanciar '{module_path}.{class_name}': {exc}"
        logger.exception("%s", msg)
        return ErrorPlaceholderPanel(
            master,
            store,
            panel_title=panel_title,
            error_message=msg,
        )


def execute_panel_refresh(
    panel: Any,
    *,
    warn_threshold_ms: float = REFRESH_WARN_THRESHOLD_MS,
    clock: Callable[[], float] = time.perf_counter,
    log: logging.Logger | None = None,
) -> float | None:
    """Executa ``panel.refresh()`` com isolamento de exceções e medição de duração.

    Registra ``WARNING`` se a atualização exceder ``warn_threshold_ms`` (padrão 30 ms).
    Retorna a duração em milissegundos, ou ``None`` se ``refresh()`` falhar.
    """
    active_log = log or logger
    panel_name = getattr(panel, "title", type(panel).__name__)
    t0 = clock()
    try:
        panel.refresh()
    except Exception:
        active_log.exception("Exceção isolada durante refresh() do painel '%s'.", panel_name)
        return None

    elapsed_ms = (clock() - t0) * 1000.0
    if elapsed_ms > warn_threshold_ms:
        active_log.warning(
            "Refresh lento no painel '%s': %.2f ms (limite: %.1f ms).",
            panel_name,
            elapsed_ms,
            warn_threshold_ms,
        )
    return elapsed_ms


class HwPanelWindow(ctk.CTk):
    """Janela principal do HwPanel com navegação lateral e loop ``after(500)``."""

    def __init__(self, orchestrator: Any, store: StateStore) -> None:
        ctk.set_appearance_mode("dark")
        super().__init__(fg_color=COLORS["bg_root"])

        self._orchestrator = orchestrator
        self._store = store
        self._after_id: str | None = None
        self._closing = False
        self._orchestrator_stopped = False

        self._panels: dict[str, Panel] = {}
        self._nav_buttons: dict[str, ctk.CTkButton] = {}
        self._active_key: str | None = None

        self.title(WINDOW_TITLE)
        self.geometry("1060x680")
        self.minsize(860, 560)
        self.protocol("WM_DELETE_WINDOW", self.shutdown)

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        self._build_content_area()

        cfg = self._store.get_config()
        try:
            from ui.theme import apply_theme

            apply_theme(str(getattr(cfg, "theme", "system")))
        except Exception as exc:
            logger.debug("Tema inicial não aplicado: %s", exc)

        tray_enabled = bool(getattr(cfg, "tray_enabled", getattr(cfg, "enable_tray", False)))
        self._tray = TrayController(
            on_open=self._schedule_restore_from_tray,
            on_exit=self._schedule_shutdown_from_tray,
            enabled=tray_enabled,
            title=WINDOW_TITLE,
            store=self._store,
            on_toggle_compact=self._schedule_toggle_compact,
        )
        tray_started = self._tray.start()

        self._compact_window: Any | None = None
        self._hotkeys: Any | None = None
        self._hotkey_conflicts: dict[str, str] = {}
        self._setup_hotkeys(cfg)

        self.select_panel("dashboard")
        self._schedule_refresh()

        if cfg is not None and not bool(getattr(cfg, "first_run_done", True)):
            self.after(200, self._maybe_open_first_run_wizard)

        if bool(getattr(cfg, "start_minimized", False)):
            if tray_started:
                self.withdraw()
            else:
                self.iconify()

    def _build_sidebar(self) -> None:
        sidebar = ctk.CTkFrame(
            self,
            width=200,
            fg_color=COLORS["bg_sidebar"],
            corner_radius=0,
        )
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)
        sidebar.grid_columnconfigure(0, weight=1)
        sidebar.grid_rowconfigure(len(PANEL_REGISTRY) + 2, weight=1)

        ctk.CTkLabel(
            sidebar,
            text="HwPanel",
            font=FONTS["app_title"],
            text_color=COLORS["accent"],
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=18, pady=(20, 4))

        ctk.CTkLabel(
            sidebar,
            text="Telemetria • RGB • OSD",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        ).grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 18))

        for idx, (key, label, _mod, _cls) in enumerate(PANEL_REGISTRY, start=2):
            btn = ctk.CTkButton(
                sidebar,
                text=label,
                font=FONTS["body_bold"],
                anchor="w",
                height=38,
                corner_radius=8,
                fg_color="transparent",
                hover_color=COLORS["nav_hover"],
                text_color=COLORS["text_secondary"],
                command=lambda k=key: self.select_panel(k),
            )
            btn.grid(row=idx, column=0, sticky="ew", padx=12, pady=3)
            self._nav_buttons[key] = btn

        ctk.CTkLabel(
            sidebar,
            text="v1.0 • Dark UI",
            font=FONTS["small"],
            text_color=COLORS["text_muted"],
            anchor="w",
        ).grid(row=len(PANEL_REGISTRY) + 3, column=0, sticky="sw", padx=18, pady=14)

    def _build_content_area(self) -> None:
        right = ctk.CTkFrame(self, fg_color=COLORS["bg_root"], corner_radius=0)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)
        self._right_container = right

        # Cabeçalho global: título da aba + selo de alertas + unidade °C/°F + tema
        topbar = ctk.CTkFrame(
            right,
            fg_color=COLORS["bg_sidebar"],
            height=48,
            corner_radius=0,
        )
        topbar.grid(row=0, column=0, sticky="ew")
        topbar.grid_columnconfigure(0, weight=1)
        self._topbar = topbar

        self._header_title = ctk.CTkLabel(
            topbar,
            text="Início",
            font=FONTS["section_title"],
            text_color=COLORS["text_primary"],
            anchor="w",
        )
        self._header_title.grid(row=0, column=0, sticky="w", padx=18, pady=10)

        self._alert_pill = ctk.CTkButton(
            topbar,
            text="Tudo normal",
            width=120,
            height=28,
            corner_radius=14,
            font=FONTS["small"],
            fg_color=COLORS["status_ok"],
            hover_color="#059669",
            text_color="#FFFFFF",
            command=lambda: self.select_panel("alerts"),
        )
        self._alert_pill.grid(row=0, column=1, padx=6, pady=10)

        self._unit_btn = ctk.CTkButton(
            topbar,
            text="°C",
            width=54,
            height=28,
            corner_radius=8,
            font=FONTS["body_bold"],
            fg_color=COLORS["bg_card_alt"],
            hover_color=COLORS["nav_hover"],
            text_color=COLORS["text_primary"],
            command=self._on_toggle_unit_header,
        )
        self._unit_btn.grid(row=0, column=2, padx=4, pady=10)

        self._theme_btn = ctk.CTkButton(
            topbar,
            text="Tema",
            width=96,
            height=28,
            corner_radius=8,
            font=FONTS["small"],
            fg_color=COLORS["bg_card_alt"],
            hover_color=COLORS["nav_hover"],
            text_color=COLORS["text_primary"],
            command=self._on_cycle_theme_header,
        )
        self._theme_btn.grid(row=0, column=3, padx=(4, 16), pady=10)

        self._content = ctk.CTkFrame(right, fg_color=COLORS["bg_root"], corner_radius=0)
        self._content.grid(row=1, column=0, sticky="nsew")
        self._content.grid_columnconfigure(0, weight=1)
        self._content.grid_rowconfigure(0, weight=1)
        self._last_crit_notified = 0

    def _on_toggle_unit_header(self) -> None:
        from core.commands import SaveConfig, SetTempUnit

        cfg = self._store.get_config()
        cur = str(getattr(cfg, "temp_unit", "C"))
        nxt = "F" if cur == "C" else "C"
        self._store.enqueue_command(SetTempUnit(nxt))
        self._store.enqueue_command(SaveConfig())

    def _on_cycle_theme_header(self) -> None:
        from core.commands import SaveConfig, SetTheme
        from ui.theme import apply_theme

        cfg = self._store.get_config()
        cur = str(getattr(cfg, "theme", "system"))
        order = ("system", "dark", "light")
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "dark"
        apply_theme(nxt)
        self._store.enqueue_command(SetTheme(nxt))
        self._store.enqueue_command(SaveConfig())

    def _refresh_header_bar(self) -> None:
        from core.alerts import ALERT_LEVEL_CRITICAL
        from core.commands import SetRgbColor

        cfg = self._store.get_config()
        unit = str(getattr(cfg, "temp_unit", "C"))
        theme_map = {"system": "Auto", "dark": "Escuro", "light": "Claro"}
        t_lbl = theme_map.get(str(getattr(cfg, "theme", "system")), "Auto")
        self._unit_btn.configure(text=f"°{unit}")
        self._theme_btn.configure(text=f"Tema: {t_lbl}")

        alerts = self._store.get_active_alerts()
        crit_count = sum(1 for a in alerts if getattr(a, "level", "") == ALERT_LEVEL_CRITICAL)
        warn_count = len(alerts) - crit_count

        if crit_count > 0:
            self._alert_pill.configure(
                text=f"{crit_count} crítico(s)",
                fg_color=COLORS["status_error"],
                hover_color="#DC2626",
            )
            if crit_count > self._last_crit_notified:
                if bool(getattr(cfg, "alert_notify_tray", False)):
                    self._tray.notify("HwPanel — Alerta Crítico", f"{crit_count} sensor(es) em nível crítico!")
                if bool(getattr(cfg, "alert_rgb_override", False)):
                    self._store.enqueue_command(SetRgbColor(255, 0, 0))
            self._last_crit_notified = crit_count
        elif warn_count > 0:
            self._alert_pill.configure(
                text=f"{warn_count} aviso(s)",
                fg_color=COLORS["status_disconnected"],
                hover_color="#D97706",
            )
            self._last_crit_notified = 0
        else:
            self._alert_pill.configure(
                text="Tudo normal",
                fg_color=COLORS["status_ok"],
                hover_color="#059669",
            )
            self._last_crit_notified = 0

    def _get_or_create_panel(self, key: str) -> Panel:
        if key in self._panels:
            return self._panels[key]

        entry = next((item for item in PANEL_REGISTRY if item[0] == key), None)
        if entry is None:
            panel: Panel = ErrorPlaceholderPanel(
                self._content,
                self._store,
                panel_title=key,
                error_message=f"Painel desconhecido: '{key}'.",
            )
        else:
            _k, label, module_path, class_name = entry
            panel = instantiate_panel(
                self._content,
                self._store,
                panel_title=label,
                module_path=module_path,
                class_name=class_name,
            )

        self._panels[key] = panel
        return panel

    def select_panel(self, key: str) -> None:
        """Alterna para o painel identificado por ``key`` e controla coleta da árvore Hardware."""
        from core.commands import SetFullTreeEnabled

        prev_key = self._active_key
        if prev_key is not None and prev_key in self._panels:
            self._panels[prev_key].grid_forget()

        if key == "hardware" and prev_key != "hardware":
            self._store.enqueue_command(SetFullTreeEnabled(True))
        elif key != "hardware" and prev_key == "hardware":
            self._store.enqueue_command(SetFullTreeEnabled(False))

        panel = self._get_or_create_panel(key)
        panel.grid(row=0, column=0, sticky="nsew")
        self._active_key = key

        entry = next((item for item in PANEL_REGISTRY if item[0] == key), None)
        if entry is not None and hasattr(self, "_header_title"):
            self._header_title.configure(text=entry[1])

        for btn_key, btn in self._nav_buttons.items():
            if btn_key == key:
                btn.configure(fg_color=COLORS["nav_active"], text_color=COLORS["text_primary"])
            else:
                btn.configure(fg_color="transparent", text_color=COLORS["text_secondary"])

        execute_panel_refresh(panel)

    def _schedule_refresh(self) -> None:
        if self._closing:
            return
        self._after_id = self.after(REFRESH_INTERVAL_MS, self._on_refresh_tick)

    def _setup_hotkeys(self, cfg: Any) -> None:
        """Registra atalhos globais via RegisterHotKey sem tocar Tk da thread secundária."""
        hotkeys_map = getattr(cfg, "hotkeys", None)
        if not isinstance(hotkeys_map, dict) or not hotkeys_map:
            return
        try:
            from core.commands import RgbOff, ToggleOsd
            from core.hotkeys import HotkeyManager

            callbacks = {
                "toggle_osd": lambda: self._store.enqueue_command(ToggleOsd()),
                "rgb_off": lambda: self._store.enqueue_command(RgbOff()),
                "toggle_compact": self._schedule_toggle_compact,
            }
            self._hotkeys = HotkeyManager()
            self._hotkey_conflicts = self._hotkeys.register_all(hotkeys_map, callbacks)
            if self._hotkey_conflicts:
                logger.warning("Conflitos de atalhos globais: %s", self._hotkey_conflicts)
        except Exception as exc:
            logger.warning("Atalhos globais indisponíveis: %s", exc)
            self._hotkeys = None

    def _schedule_toggle_compact(self) -> None:
        if not self._closing:
            try:
                self.after(0, self.toggle_compact_overlay)
            except Exception:
                pass

    def toggle_compact_overlay(self) -> None:
        """Alterna exibição da janela de overlay compacto para segundo monitor."""
        if self._closing:
            return
        try:
            if self._compact_window is not None and self._compact_window.winfo_exists():
                self._compact_window.destroy()
                self._compact_window = None
                return
            from ui.compact_window import CompactOverlayWindow

            self._compact_window = CompactOverlayWindow(self, self._store)
            self._compact_window.refresh()
        except Exception as exc:
            logger.warning("Falha ao alternar overlay compacto: %s", exc)
            self._compact_window = None

    def _maybe_open_first_run_wizard(self) -> None:
        if self._closing:
            return
        try:
            import dataclasses

            from core.commands import SaveConfig
            from ui.wizard import FirstRunWizard

            def _mark_done() -> None:
                cur = self._store.get_config()
                if cur is not None and dataclasses.is_dataclass(cur):
                    updated = dataclasses.replace(cur, first_run_done=True)
                    self._store.set_config(updated)
                    if hasattr(self._orchestrator, "config"):
                        self._orchestrator.config = updated
                self._store.enqueue_command(SaveConfig())

            FirstRunWizard(self, self._store, on_complete=_mark_done)
        except Exception as exc:
            logger.debug("FirstRunWizard não aberto automaticamente: %s", exc)

    def _on_refresh_tick(self) -> None:
        self._after_id = None
        if self._closing:
            return

        if self._active_key is not None and self._active_key in self._panels:
            execute_panel_refresh(self._panels[self._active_key])

        if hasattr(self, "_alert_pill"):
            try:
                self._refresh_header_bar()
            except Exception:
                pass

        if self._compact_window is not None:
            try:
                if self._compact_window.winfo_exists():
                    self._compact_window.refresh()
                else:
                    self._compact_window = None
            except Exception:
                self._compact_window = None

        try:
            self._tray.refresh()
        except Exception:
            pass

        self._schedule_refresh()

    def _schedule_restore_from_tray(self) -> None:
        if not self._closing:
            try:
                self.after(0, self.restore_window)
            except Exception:
                pass

    def _schedule_shutdown_from_tray(self) -> None:
        if not self._closing:
            try:
                self.after(0, self.shutdown)
            except Exception:
                pass

    def restore_window(self) -> None:
        """Restaura e traz a janela para frente (acionado pelo menu do tray)."""
        if self._closing:
            return
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()

    def shutdown(self) -> None:
        """Encerra timer ``after()``, tray, janela e orquestrador de forma limpa."""
        if self._closing:
            return
        self._closing = True

        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

        if self._hotkeys is not None:
            try:
                self._hotkeys.stop()
            except Exception as exc:
                logger.debug("Erro ao parar HotkeyManager no shutdown: %s", exc)
            self._hotkeys = None

        if self._compact_window is not None:
            try:
                if self._compact_window.winfo_exists():
                    self._compact_window.destroy()
            except Exception:
                pass
            self._compact_window = None

        try:
            self._tray.stop()
        except Exception as exc:
            logger.debug("Erro ao parar tray no shutdown: %s", exc)

        try:
            self.destroy()
        except Exception as exc:
            logger.debug("Erro ao destruir janela no shutdown: %s", exc)

        self._stop_orchestrator_once()

    def _stop_orchestrator_once(self) -> None:
        if self._orchestrator_stopped:
            return
        self._orchestrator_stopped = True
        if self._orchestrator is not None:
            try:
                self._orchestrator.stop()
            except Exception as exc:
                logger.warning("Erro ao encerrar orquestrador no fechamento da GUI: %s", exc)


def run_gui(orchestrator: Any, store: StateStore) -> int:
    """Ponto de entrada da interface gráfica CustomTkinter do HwPanel."""
    set_dpi_awareness()

    mutex = SingleInstanceMutex(MUTEX_NAME)
    if not mutex.acquire():
        logger.info("Outra instância do HwPanel já está ativa; trazendo janela para frente.")
        mutex.bring_existing_to_front(WINDOW_TITLE)
        return 0

    try:
        if orchestrator is not None:
            orchestrator.start()

        window = HwPanelWindow(orchestrator, store)
        window.mainloop()
        return 0
    finally:
        if orchestrator is not None:
            try:
                orchestrator.stop()
            except Exception as exc:
                logger.warning("Erro ao encerrar orquestrador em run_gui: %s", exc)
        mutex.release()
