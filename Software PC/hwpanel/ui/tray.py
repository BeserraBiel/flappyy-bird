"""Integração de bandeja do sistema (system tray) via pystray + Pillow."""

from __future__ import annotations

import atexit
import logging
import threading
from collections.abc import Callable, Mapping
from typing import Any

from core.commands import RgbOff, SetProfile, SetRgbTargetMode, ToggleOsd
from core.models import BackendHealth, BackendStatus
from core.profiles import list_profiles
from core.state import StateStore

logger = logging.getLogger("hwpanel.ui.tray")

HEALTH_COLORS: dict[str, tuple[int, int, int, int]] = {
    "ok": (34, 197, 94, 255),  # Verde (#22c55e)
    "warn": (234, 179, 8, 255),  # Amarelo (#eab308)
    "error": (239, 68, 68, 255),  # Vermelho (#ef4444)
}


def compute_overall_health(health_map: Mapping[str, BackendHealth] | None) -> str:
    """Consolida o mapa de saúde dos backends em ``'ok' | 'warn' | 'error'``."""
    if not health_map:
        return "warn"

    statuses = [h.status for h in health_map.values() if isinstance(h, BackendHealth)]
    if not statuses:
        return "warn"

    if any(s == BackendStatus.ERROR for s in statuses):
        return "error"
    if any(s in (BackendStatus.DISCONNECTED, BackendStatus.STARTING) for s in statuses):
        return "warn"
    return "ok"


def create_tray_image(size: int = 64, health: str = "ok") -> Any:
    """Gera o ícone do HwPanel em memória com ``PIL.Image`` refletindo o health geral.

    Args:
        size: Dimensão quadrada em pixels (padrão 64).
        health: Nível de saúde ``'ok'`` (verde), ``'warn'`` (amarelo) ou ``'error'`` (vermelho).
    """
    from PIL import Image, ImageDraw

    accent = HEALTH_COLORS.get(health, HEALTH_COLORS["warn"])

    img = Image.new("RGBA", (size, size), (15, 23, 42, 255))
    draw = ImageDraw.Draw(img)

    pad = max(4, size // 10)
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=max(6, size // 6),
        fill=(30, 41, 59, 255),
        outline=accent,
        width=max(2, size // 18),
    )

    # Barras minimalistas representando CPU (azul) e GPU (laranja)
    bar_w = max(6, size // 6)
    gap = max(4, size // 12)
    left_x = (size - (2 * bar_w + gap)) // 2
    bottom_y = size - pad - max(6, size // 8)
    cpu_top = pad + max(8, size // 5)
    gpu_top = pad + max(12, size // 3)

    draw.rectangle(
        [left_x, cpu_top, left_x + bar_w, bottom_y],
        fill=(56, 189, 248, 255),
    )
    draw.rectangle(
        [left_x + bar_w + gap, gpu_top, left_x + 2 * bar_w + gap, bottom_y],
        fill=(249, 115, 22, 255),
    )

    # Indicador circular de status (canto superior direito) visível mesmo em 16x16
    dot_r = max(4, size // 7)
    dot_cx = size - pad - dot_r + 1
    dot_cy = pad + dot_r - 1
    draw.ellipse(
        [dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r],
        fill=accent,
        outline=(15, 23, 42, 255),
        width=max(1, size // 32),
    )
    return img


class TrayController:
    """Controlador do ícone de bandeja com menu completo, perfis e degradação silenciosa.

    Callbacks do menu nunca tocam widgets Tk nem hardware diretamente: apenas
    enfileiram comandos em ``StateStore`` ou invocam callbacks agendados pelo caller.
    """

    def __init__(
        self,
        on_open: Callable[[], None],
        on_exit: Callable[[], None],
        *,
        enabled: bool = False,
        title: str = "HwPanel",
        store: StateStore | None = None,
        on_toggle_compact: Callable[[], None] | None = None,
        notify_on_osd_toggle: bool = False,
    ) -> None:
        self._on_open = on_open
        self._on_exit = on_exit
        self._enabled = bool(enabled)
        self._title = title
        self._store = store
        self._on_toggle_compact = on_toggle_compact
        self._notify_on_osd_toggle = bool(notify_on_osd_toggle)

        self._icon: Any | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._current_health: str = "ok"
        self._atexit_registered = False
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        """Indica se o tray foi habilitado na configuração."""
        return self._enabled

    @property
    def is_running(self) -> bool:
        """Indica se o ícone de bandeja está ativo."""
        with self._lock:
            return self._running

    @property
    def current_health(self) -> str:
        """Retorna o último nível de saúde refletido no ícone (``'ok' | 'warn' | 'error'``)."""
        with self._lock:
            return self._current_health

    def _is_osd_enabled(self, _item: Any = None) -> bool:
        if self._store is None:
            return False
        cfg = self._store.get_config()
        return bool(getattr(cfg, "enable_osd", False))

    def _is_profile_active(self, name: str) -> Callable[[Any], bool]:
        def _checked(_item: Any = None) -> bool:
            if self._store is None:
                return False
            cfg = self._store.get_config()
            return getattr(cfg, "active_profile", None) == name

        return _checked

    def _get_profile_names(self) -> list[str]:
        if self._store is None:
            return []
        cfg = self._store.get_config()
        if cfg is None:
            return []
        return list_profiles(cfg)

    def _handle_open(self, _icon: Any = None, _item: Any = None) -> None:
        try:
            self._on_open()
        except Exception as exc:
            logger.warning("Erro ao restaurar janela pelo tray: %s", exc)

    def _handle_exit(self, _icon: Any = None, _item: Any = None) -> None:
        try:
            self._on_exit()
        except Exception as exc:
            logger.warning("Erro ao solicitar encerramento pelo tray: %s", exc)

    def _handle_toggle_osd(self, _icon: Any = None, _item: Any = None) -> None:
        if self._store is None:
            return
        try:
            was_enabled = self._is_osd_enabled()
            self._store.enqueue_command(ToggleOsd())
            if self._notify_on_osd_toggle:
                state_msg = "OSD desativado" if was_enabled else "OSD ativado"
                self.notify(self._title, state_msg)
        except Exception as exc:
            logger.warning("Erro ao alternar OSD pelo tray: %s", exc)

    def _handle_select_profile(self, name: str) -> Callable[..., None]:
        def _action(_icon: Any = None, _item: Any = None) -> None:
            if self._store is None:
                return
            try:
                self._store.enqueue_command(SetProfile(name=name))
            except Exception as exc:
                logger.warning("Erro ao ativar perfil '%s' pelo tray: %s", name, exc)

        return _action

    def _handle_rgb_off(self, _icon: Any = None, _item: Any = None) -> None:
        if self._store is None:
            return
        try:
            self._store.enqueue_command(RgbOff())
        except Exception as exc:
            logger.warning("Erro ao desligar RGB pelo tray: %s", exc)

    def _handle_rgb_target_off(self, target: str) -> Callable[..., None]:
        def _action(_icon: Any = None, _item: Any = None) -> None:
            if self._store is None:
                return
            try:
                self._store.enqueue_command(SetRgbTargetMode(target=target, mode="off"))
            except Exception as exc:
                logger.warning("Erro ao desligar RGB de '%s' pelo tray: %s", target, exc)

        return _action

    def _handle_toggle_compact(self, _icon: Any = None, _item: Any = None) -> None:
        if self._on_toggle_compact is None:
            return
        try:
            self._on_toggle_compact()
        except Exception as exc:
            logger.warning("Erro ao alternar overlay compacto pelo tray: %s", exc)

    def _build_menu(self, pystray_mod: Any) -> Any:
        items: list[Any] = [
            pystray_mod.MenuItem("Abrir HwPanel", self._handle_open, default=True),
        ]

        if self._store is not None:
            items.append(
                pystray_mod.MenuItem(
                    "OSD",
                    self._handle_toggle_osd,
                    checked=self._is_osd_enabled,
                )
            )

            def _profile_items() -> list[Any]:
                names = self._get_profile_names()
                if not names:
                    return [pystray_mod.MenuItem("(sem perfis)", None, enabled=False)]
                return [
                    pystray_mod.MenuItem(
                        name,
                        self._handle_select_profile(name),
                        checked=self._is_profile_active(name),
                        radio=True,
                    )
                    for name in names
                ]

            items.append(
                pystray_mod.MenuItem(
                    "Perfil",
                    pystray_mod.Menu(_profile_items),
                )
            )
            items.append(pystray_mod.MenuItem("RGB desligar", self._handle_rgb_off))
            items.append(pystray_mod.MenuItem("GPU: desligar", self._handle_rgb_target_off("gpu")))
            items.append(pystray_mod.MenuItem("RAM: desligar", self._handle_rgb_target_off("ram")))

        if self._on_toggle_compact is not None:
            items.append(pystray_mod.MenuItem("Overlay compacto", self._handle_toggle_compact))

        items.append(pystray_mod.Menu.SEPARATOR)
        items.append(pystray_mod.MenuItem("Sair", self._handle_exit))
        return pystray_mod.Menu(*items)

    def start(self) -> bool:
        """Inicia o ícone na bandeja em thread dedicada se ``enabled=True``.

        Em caso de falha de importação ou inicialização de ``pystray``/``PIL``,
        registra ``WARNING`` e retorna ``False`` sem derrubar a aplicação.
        """
        if not self._enabled:
            return False

        with self._lock:
            if self._running:
                return True

        try:
            import pystray

            initial_health = (
                compute_overall_health(self._store.get_all_health())
                if self._store is not None
                else "ok"
            )
            image = create_tray_image(64, health=initial_health)
            menu = self._build_menu(pystray)
            icon = pystray.Icon(
                name="HwPanel",
                icon=image,
                title=self._title,
                menu=menu,
            )
        except Exception as exc:
            logger.warning("System tray indisponível (degradação silenciosa): %s", exc)
            return False

        def _run_icon() -> None:
            try:
                icon.run()
            except Exception as exc:
                logger.warning("Loop do system tray encerrado com erro: %s", exc)
            finally:
                with self._lock:
                    self._running = False

        try:
            thread = threading.Thread(target=_run_icon, name="HwPanel-tray", daemon=True)
            with self._lock:
                self._icon = icon
                self._thread = thread
                self._current_health = initial_health
                self._running = True
                if not self._atexit_registered:
                    atexit.register(self.stop)
                    self._atexit_registered = True
            thread.start()
            logger.info("Ícone de bandeja (system tray) iniciado (health=%s).", initial_health)
            return True
        except Exception as exc:
            logger.warning("Falha ao iniciar thread do system tray: %s", exc)
            with self._lock:
                self._icon = None
                self._thread = None
                self._running = False
            return False

    def run_detached(self) -> bool:
        """Alias explícito para ``start()`` (execução destacada em thread própria)."""
        return self.start()

    def update_health(self, health: str | None = None) -> str:
        """Atualiza a cor do ícone na bandeja conforme o health geral dos backends."""
        target = (
            health
            if health in HEALTH_COLORS
            else compute_overall_health(
                self._store.get_all_health() if self._store is not None else None
            )
        )

        with self._lock:
            changed = target != self._current_health
            icon = self._icon
            running = self._running
            if changed:
                self._current_health = target

        if changed and running and icon is not None:
            try:
                icon.icon = create_tray_image(64, health=target)
                icon.update_menu()
            except Exception as exc:
                logger.debug("Falha ignorada ao atualizar ícone do tray: %s", exc)

        return target

    def refresh(self) -> str:
        """Sincroniza o ícone e menu do tray com o estado atual do ``StateStore``."""
        return self.update_health(None)

    def notify(self, title: str, message: str) -> bool:
        """Exibe notificação curta no sistema operacional, se o ícone estiver ativo."""
        with self._lock:
            icon = self._icon
            running = self._running

        if not running or icon is None:
            return False

        try:
            icon.notify(str(message), str(title))
            return True
        except Exception as exc:
            logger.debug("Notificação do tray indisponível/falhou: %s", exc)
            return False

    def stop(self) -> None:
        """Encerra o ícone de bandeja sem deixar ícone fantasma (idempotente)."""
        with self._lock:
            icon = self._icon
            thread = self._thread
            self._icon = None
            self._thread = None
            self._running = False

        if icon is not None:
            try:
                icon.visible = False
            except Exception as exc:
                logger.debug("Erro ignorado ao ocultar ícone do tray: %s", exc)
            try:
                icon.stop()
            except Exception as exc:
                logger.debug("Erro ignorado ao parar system tray: %s", exc)

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)


__all__ = [
    "HEALTH_COLORS",
    "TrayController",
    "compute_overall_health",
    "create_tray_image",
]
