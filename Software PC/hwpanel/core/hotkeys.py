"""Gerenciador de atalhos globais via Win32 RegisterHotKey/UnregisterHotKey (sem hooks)."""

from __future__ import annotations

import atexit
import ctypes
import logging
import threading
from collections.abc import Callable, Mapping
from typing import Any, Protocol

logger = logging.getLogger("hwpanel.core.hotkeys")

# Constantes Win32 oficiais (WinUser.h)
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_QUIT = 0x0012
WM_HOTKEY = 0x0312
PM_NOREMOVE = 0x0000

_MODIFIER_MAP: dict[str, int] = {
    "ALT": MOD_ALT,
    "CTRL": MOD_CONTROL,
    "CONTROL": MOD_CONTROL,
    "SHIFT": MOD_SHIFT,
    "WIN": MOD_WIN,
    "SUPER": MOD_WIN,
    "META": MOD_WIN,
}

_SPECIAL_VK_MAP: dict[str, int] = {
    "BACKSPACE": 0x08,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "PAUSE": 0x13,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "SPACE": 0x20,
    "PAGEUP": 0x21,
    "PGUP": 0x21,
    "PAGEDOWN": 0x22,
    "PGDN": 0x22,
    "END": 0x23,
    "HOME": 0x24,
    "LEFT": 0x25,
    "UP": 0x26,
    "RIGHT": 0x27,
    "DOWN": 0x28,
    "PRINTSCREEN": 0x2C,
    "PRTSC": 0x2C,
    "INSERT": 0x2D,
    "INS": 0x2D,
    "DELETE": 0x2E,
    "DEL": 0x2E,
}

# Adiciona F1..F24 (0x70..0x87) e NUMPAD0..NUMPAD9 (0x60..0x69)
for _fn in range(1, 25):
    _SPECIAL_VK_MAP[f"F{_fn}"] = 0x6F + _fn
for _num in range(10):
    _SPECIAL_VK_MAP[f"NUMPAD{_num}"] = 0x60 + _num

# Combinações reservadas pelo sistema operacional Windows que não devem ser registradas
RESERVED_HOTKEYS: frozenset[tuple[int, int]] = frozenset(
    {
        (MOD_ALT, 0x73),  # Alt+F4
        (MOD_CONTROL | MOD_ALT, 0x2E),  # Ctrl+Alt+Del
        (MOD_WIN, ord("L")),  # Win+L
        (MOD_CONTROL | MOD_SHIFT, 0x1B),  # Ctrl+Shift+Esc
        (MOD_ALT, 0x09),  # Alt+Tab
    }
)


def parse_hotkey(combo: str) -> tuple[int, int]:
    """Faz parse e validação de uma combinação de atalho (ex.: ``'Ctrl+Alt+O'``).

    Retorna ``(modifiers, vk)`` compatível com Win32 ``RegisterHotKey``.
    Levanta ``ValueError`` se a combinação for vazia, malformada, sem modificador
    ou reservada pelo Windows.
    """
    if not isinstance(combo, str) or not combo.strip():
        raise ValueError("Combinação de atalho não pode ser vazia.")

    raw_parts = combo.split("+")
    parts: list[str] = []
    for raw in raw_parts:
        token = raw.strip().upper()
        if not token:
            raise ValueError(f"Combinação de atalho malformada: {combo!r}")
        parts.append(token)

    modifiers = 0
    key_token: str | None = None

    for token in parts:
        mod_bit = _MODIFIER_MAP.get(token)
        if mod_bit is not None:
            if modifiers & mod_bit:
                raise ValueError(f"Modificador duplicado '{token}' em {combo!r}.")
            modifiers |= mod_bit
        else:
            if key_token is not None:
                raise ValueError(
                    f"Mais de uma tecla principal informada ({key_token!r} e {token!r}) "
                    f"em {combo!r}."
                )
            key_token = token

    if modifiers == 0:
        raise ValueError(
            f"Atalho {combo!r} deve conter ao menos um modificador (Ctrl, Alt, Shift ou Win)."
        )

    if key_token is None:
        raise ValueError(f"Atalho {combo!r} não contém tecla principal.")

    vk: int | None = None
    if len(key_token) == 1 and ("A" <= key_token <= "Z" or "0" <= key_token <= "9"):
        vk = ord(key_token)
    else:
        vk = _SPECIAL_VK_MAP.get(key_token)

    if vk is None:
        raise ValueError(f"Tecla desconhecida ou não suportada '{key_token}' em {combo!r}.")

    if (modifiers, vk) in RESERVED_HOTKEYS:
        raise ValueError(f"Combinação reservada pelo sistema operacional: {combo!r}.")

    return modifiers, vk


class HotkeyWin32Api(Protocol):
    """Protocolo mínimo da API Win32 de hotkeys (permite injeção de mock em testes)."""

    def ensure_message_queue(self) -> None: ...
    def get_current_thread_id(self) -> int: ...
    def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool: ...
    def unregister_hotkey(self, hotkey_id: int) -> bool: ...
    def get_message(self) -> tuple[int, int, int] | None: ...
    def post_quit(self, thread_id: int) -> bool: ...


class _RealWin32HotkeyApi:
    """Implementação real usando ``ctypes.windll.user32`` e ``kernel32`` (sem hooks)."""

    def __init__(self) -> None:
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            raise RuntimeError("API Win32 indisponível nesta plataforma.")
        from ctypes import wintypes

        self._wintypes = wintypes
        self._user32 = windll.user32
        self._kernel32 = windll.kernel32

        self._user32.RegisterHotKey.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
            wintypes.UINT,
            wintypes.UINT,
        ]
        self._user32.RegisterHotKey.restype = wintypes.BOOL

        self._user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        self._user32.UnregisterHotKey.restype = wintypes.BOOL

        self._user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        self._user32.GetMessageW.restype = ctypes.c_int

        self._user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        self._user32.PeekMessageW.restype = wintypes.BOOL

        self._user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        self._user32.PostThreadMessageW.restype = wintypes.BOOL

        self._kernel32.GetCurrentThreadId.argtypes = []
        self._kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    def ensure_message_queue(self) -> None:
        msg = self._wintypes.MSG()
        self._user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)

    def get_current_thread_id(self) -> int:
        return int(self._kernel32.GetCurrentThreadId())

    def register_hotkey(self, hotkey_id: int, modifiers: int, vk: int) -> bool:
        return bool(
            self._user32.RegisterHotKey(
                None, int(hotkey_id), int(modifiers | MOD_NOREPEAT), int(vk)
            )
        )

    def unregister_hotkey(self, hotkey_id: int) -> bool:
        return bool(self._user32.UnregisterHotKey(None, int(hotkey_id)))

    def get_message(self) -> tuple[int, int, int] | None:
        msg = self._wintypes.MSG()
        res = int(self._user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
        if res <= 0:
            return None
        return (int(msg.message), int(msg.wParam), int(msg.lParam))

    def post_quit(self, thread_id: int) -> bool:
        return bool(self._user32.PostThreadMessageW(int(thread_id), WM_QUIT, 0, 0))


class HotkeyManager:
    """Gerencia atalhos globais em thread dedicada com Win32 message loop.

    Usa exclusivamente ``RegisterHotKey`` / ``UnregisterHotKey`` (sem hooks globais
    de teclado), garantindo compatibilidade com jogos com anti-cheat de kernel.
    """

    def __init__(self, *, win32_api: HotkeyWin32Api | Any | None = None) -> None:
        self._api: HotkeyWin32Api | Any | None = win32_api
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._win32_thread_id: int | None = None
        self._registered_ids: dict[int, tuple[str, str, Callable[[], None]]] = {}
        self._next_id: int = 1
        self._atexit_registered: bool = False

    def _get_api(self) -> HotkeyWin32Api | Any | None:
        if self._api is not None:
            return self._api
        try:
            self._api = _RealWin32HotkeyApi()
            return self._api
        except Exception as exc:
            logger.warning("Win32 Hotkey API indisponível (degradação silenciosa): %s", exc)
            return None

    @property
    def is_running(self) -> bool:
        """Indica se a thread de atalhos globais está ativa."""
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def registered_actions(self) -> dict[str, str]:
        """Retorna mapa ``{acao: combo}`` dos atalhos atualmente registrados."""
        with self._lock:
            return {action: combo for action, combo, _cb in self._registered_ids.values()}

    def register_all(
        self,
        hotkeys_map: Mapping[str, str],
        callback_map: Mapping[str, Callable[[], None]],
    ) -> dict[str, str]:
        """Valida e registra os atalhos configurados em thread dedicada.

        Nunca levanta exceção em caso de conflito ou combinação inválida; retorna
        um dicionário ``{acao: mensagem_erro}`` para exibição na UI/logs.
        """
        self.stop()
        conflicts: dict[str, str] = {}

        if not isinstance(hotkeys_map, Mapping):
            return conflicts

        pending: list[tuple[int, str, str, int, int, Callable[[], None]]] = []
        seen_combos: dict[tuple[int, int], str] = {}

        for action, raw_combo in hotkeys_map.items():
            if not isinstance(action, str):
                continue
            combo = raw_combo.strip() if isinstance(raw_combo, str) else ""
            if not combo:
                continue

            callback = callback_map.get(action)
            if callback is None or not callable(callback):
                msg = f"Nenhum callback registrado para a ação '{action}'."
                logger.warning("Atalho ignorado (%s): %s", action, msg)
                conflicts[action] = msg
                continue

            try:
                modifiers, vk = parse_hotkey(combo)
            except ValueError as exc:
                logger.warning("Atalho inválido para '%s' (%r): %s", action, combo, exc)
                conflicts[action] = str(exc)
                continue

            combo_key = (modifiers, vk)
            if combo_key in seen_combos:
                other = seen_combos[combo_key]
                msg = f"Conflito interno: '{combo}' já atribuído à ação '{other}'."
                logger.warning("Atalho '%s' em conflito: %s", action, msg)
                conflicts[action] = msg
                continue

            seen_combos[combo_key] = action
            with self._lock:
                hotkey_id = self._next_id
                self._next_id += 1
            pending.append((hotkey_id, action, combo, modifiers, vk, callback))

        if not pending:
            return conflicts

        api = self._get_api()
        if api is None:
            for _hk_id, action, _combo, _mods, _vk, _cb in pending:
                conflicts[action] = "API Win32 de atalhos indisponível neste ambiente."
            return conflicts

        ready_event = threading.Event()
        reg_conflicts: dict[str, str] = {}

        def _worker() -> None:
            local_registered: dict[int, tuple[str, str, Callable[[], None]]] = {}
            try:
                try:
                    api.ensure_message_queue()
                except Exception as exc:
                    logger.debug("ensure_message_queue falhou: %s", exc)

                tid = int(api.get_current_thread_id())
                with self._lock:
                    self._win32_thread_id = tid

                for hk_id, action, combo, modifiers, vk, cb in pending:
                    try:
                        ok = bool(api.register_hotkey(hk_id, modifiers, vk))
                    except Exception as exc:
                        ok = False
                        logger.warning("Erro ao registrar atalho '%s' (%s): %s", action, combo, exc)

                    if ok:
                        local_registered[hk_id] = (action, combo, cb)
                        logger.info(
                            "Atalho global registrado: %s -> %s (id=%d)",
                            action,
                            combo,
                            hk_id,
                        )
                    else:
                        msg = f"Atalho '{combo}' já está em uso por outro aplicativo."
                        reg_conflicts[action] = msg
                        logger.warning("Conflito ao registrar atalho '%s': %s", action, msg)

                with self._lock:
                    self._registered_ids = dict(local_registered)
            finally:
                ready_event.set()

            if not local_registered:
                with self._lock:
                    self._win32_thread_id = None
                return

            try:
                while True:
                    msg = api.get_message()
                    if msg is None:
                        break
                    msg_id, wparam, _lparam = msg
                    if msg_id == WM_HOTKEY:
                        entry = local_registered.get(int(wparam))
                        if entry is not None:
                            action_name, _combo_str, cb_fn = entry
                            try:
                                cb_fn()
                            except Exception as exc:
                                logger.warning(
                                    "Erro no callback do atalho '%s': %s",
                                    action_name,
                                    exc,
                                )
            except Exception as exc:
                logger.warning("Loop de mensagens de atalhos encerrado com erro: %s", exc)
            finally:
                for hk_id in list(local_registered.keys()):
                    try:
                        api.unregister_hotkey(hk_id)
                    except Exception as exc:
                        logger.debug("Erro ignorado ao desregistrar hotkey id=%d: %s", hk_id, exc)
                with self._lock:
                    self._registered_ids = {}
                    self._win32_thread_id = None

        thread = threading.Thread(target=_worker, name="HwPanel-hotkeys", daemon=True)
        with self._lock:
            self._thread = thread
            if not self._atexit_registered:
                atexit.register(self.stop)
                self._atexit_registered = True

        thread.start()
        ready_event.wait(timeout=5.0)
        conflicts.update(reg_conflicts)

        if not self.registered_actions:
            thread.join(timeout=1.0)
            with self._lock:
                if self._thread is thread:
                    self._thread = None

        return conflicts

    def reload(
        self,
        hotkeys_map: Mapping[str, str],
        callback_map: Mapping[str, Callable[[], None]],
    ) -> dict[str, str]:
        """Desregistra atalhos ativos e registra o novo mapa de atalhos."""
        self.stop()
        return self.register_all(hotkeys_map, callback_map)

    def stop(self) -> None:
        """Encerra o loop Win32 e garante desregistro de todos os atalhos (idempotente)."""
        with self._lock:
            thread = self._thread
            tid = self._win32_thread_id
            api = self._api

        if thread is None:
            return

        if tid is not None and api is not None:
            try:
                api.post_quit(tid)
            except Exception as exc:
                logger.debug("Erro ignorado ao enviar WM_QUIT para thread de hotkeys: %s", exc)

        if thread is not threading.current_thread():
            thread.join(timeout=3.0)

        with self._lock:
            if self._thread is thread:
                self._thread = None
                self._win32_thread_id = None
                self._registered_ids = {}


__all__ = [
    "HotkeyManager",
    "HotkeyWin32Api",
    "MOD_ALT",
    "MOD_CONTROL",
    "MOD_NOREPEAT",
    "MOD_SHIFT",
    "MOD_WIN",
    "RESERVED_HOTKEYS",
    "WM_HOTKEY",
    "WM_QUIT",
    "parse_hotkey",
]
