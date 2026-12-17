"""Inicialização e gerenciamento opcional do servidor SDK do OpenRGB.

O HwPanel NÃO embute o binário do OpenRGB (licença GPL-2.0). Este módulo apenas
localiza uma instalação existente no sistema do usuário, inicia o servidor SDK
local quando solicitado e encerra exclusivamente a instância iniciada por ele.
"""

from __future__ import annotations

import logging
import os
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger("hwpanel.packaging.openrgb_launcher")

OPENRGB_DOWNLOAD_URL = "https://openrgb.org/"

PortChecker = Callable[[str, int, float], bool]
PopenFn = Callable[..., Any]


def _default_port_checker(host: str, port: int, timeout_s: float) -> bool:
    """Testa abertura TCP rápida na porta do servidor SDK do OpenRGB."""
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def _default_windows_search_paths() -> list[Path]:
    """Retorna caminhos padrão onde o OpenRGB costuma ser instalado no Windows."""
    candidates: list[Path] = []
    env_roots = (
        ("ProgramFiles", ("OpenRGB", "OpenRGB.exe")),
        ("ProgramFiles(x86)", ("OpenRGB", "OpenRGB.exe")),
        ("LOCALAPPDATA", ("Programs", "OpenRGB", "OpenRGB.exe")),
        ("LOCALAPPDATA", ("OpenRGB", "OpenRGB.exe")),
    )
    for env_var, parts in env_roots:
        base = os.environ.get(env_var, "").strip()
        if base:
            candidates.append(Path(base).joinpath(*parts))
    return candidates


class OpenRgbLauncher:
    """Gerencia a inicialização sob demanda do processo ``OpenRGB.exe --server``."""

    def __init__(
        self,
        executable_path: str | None = None,
        host: str = "127.0.0.1",
        port: int = 6742,
        startup_timeout_s: float = 10.0,
        *,
        popen_fn: PopenFn | None = None,
        port_checker: PortChecker | None = None,
        poll_interval_s: float = 0.25,
    ) -> None:
        self.executable_path = (executable_path or "").strip() or None
        self.host = host
        self.port = int(port)
        self.startup_timeout_s = max(0.1, float(startup_timeout_s))
        self._popen_fn: PopenFn = popen_fn or subprocess.Popen
        self._port_checker: PortChecker = port_checker or _default_port_checker
        self._poll_interval_s = max(0.01, float(poll_interval_s))
        self._process: Any | None = None
        self._started_by_us: bool = False

    @property
    def started_by_us(self) -> bool:
        """Indica se o servidor OpenRGB ativo foi iniciado por esta instância."""
        return self._started_by_us

    @property
    def process(self) -> Any | None:
        """Retorna o handle do processo filho iniciado por este launcher, se houver."""
        return self._process

    def find_executable(self) -> Path | None:
        """Localiza ``OpenRGB.exe`` no caminho configurado ou nos locais padrão do Windows."""
        if self.executable_path:
            configured = Path(os.path.expandvars(self.executable_path)).expanduser()
            if configured.is_file() and configured.suffix.lower() == ".exe":
                return configured
            logger.warning(
                "Caminho configurado do OpenRGB é inválido ou não é um .exe: '%s'. "
                "Tentando locais padrão do Windows.",
                configured,
            )

        for candidate in _default_windows_search_paths():
            if candidate.is_file() and candidate.suffix.lower() == ".exe":
                return candidate
        return None

    def is_server_listening(self, timeout_s: float = 0.3) -> bool:
        """Verifica se já há um servidor OpenRGB SDK escutando em ``(host, port)``."""
        try:
            return bool(self._port_checker(self.host, self.port, timeout_s))
        except Exception as exc:
            logger.debug("Erro ao testar porta do OpenRGB (%s:%d): %s", self.host, self.port, exc)
            return False

    def ensure_running(self) -> bool:
        """Garante que o servidor OpenRGB SDK esteja ativo, iniciando-o se necessário."""
        if self.is_server_listening():
            logger.info(
                "Servidor OpenRGB já ativo em %s:%d; reaproveitando instância existente.",
                self.host,
                self.port,
            )
            self._started_by_us = False
            return True

        exe = self.find_executable()
        if exe is None:
            logger.warning(
                "OpenRGB.exe não encontrado. Instale o OpenRGB oficial em %s "
                "(o HwPanel não redistribui o binário do OpenRGB) e informe o caminho "
                "em Configurações ou deixe-o em '%%ProgramFiles%%\\OpenRGB\\OpenRGB.exe'.",
                OPENRGB_DOWNLOAD_URL,
            )
            return False

        cmd = [str(exe), "--server", "--server-port", str(self.port)]
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if create_no_window:
            popen_kwargs["creationflags"] = create_no_window

        logger.info("Iniciando servidor OpenRGB SDK: %s", cmd)
        try:
            proc = self._popen_fn(cmd, **popen_kwargs)
        except OSError as exc:
            logger.error("Falha ao iniciar OpenRGB ('%s'): %s", exe, exc)
            return False

        self._process = proc
        self._started_by_us = True

        deadline = time.monotonic() + self.startup_timeout_s
        while True:
            if self.is_server_listening():
                logger.info(
                    "Servidor OpenRGB SDK pronto em %s:%d (iniciado pelo HwPanel).",
                    self.host,
                    self.port,
                )
                return True

            if hasattr(proc, "poll") and proc.poll() is not None:
                logger.warning(
                    "Processo OpenRGB encerrou prematuramente (código=%s) "
                    "antes de abrir a porta %d.",
                    proc.poll(),
                    self.port,
                )
                self._started_by_us = False
                self._process = None
                return False

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning(
                    "Timeout (%.1fs) aguardando servidor OpenRGB SDK abrir em %s:%d.",
                    self.startup_timeout_s,
                    self.host,
                    self.port,
                )
                self.stop_if_started()
                return False

            time.sleep(min(self._poll_interval_s, remaining))

    def stop_if_started(self) -> None:
        """Encerra graciosamente apenas o processo OpenRGB iniciado por este launcher."""
        if not self._started_by_us or self._process is None:
            return

        proc = self._process
        try:
            if hasattr(proc, "poll") and proc.poll() is not None:
                logger.debug("Instância própria do OpenRGB já havia encerrado.")
                return

            logger.info("Encerrando instância do OpenRGB iniciada pelo HwPanel...")
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                logger.warning("OpenRGB não respondeu ao terminate(); forçando kill().")
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    logger.warning("OpenRGB não encerrou mesmo após kill().")
        except OSError as exc:
            logger.warning("Erro ao encerrar instância própria do OpenRGB: %s", exc)
        finally:
            self._started_by_us = False
            self._process = None


__all__ = ["OPENRGB_DOWNLOAD_URL", "OpenRgbLauncher"]
