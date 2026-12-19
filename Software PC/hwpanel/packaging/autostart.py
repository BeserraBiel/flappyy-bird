"""Gerenciamento de inicialização automática no Windows via Agendador de Tarefas (schtasks).

Usa tarefa ``/SC ONLOGON /RL HIGHEST`` para permitir inicialização elevada sem prompt UAC
repetitivo no logon. Nunca executa comandos com ``shell=True``.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.paths import get_bundle_root, is_frozen

logger = logging.getLogger("hwpanel.packaging.autostart")

TASK_NAME = "HwPanel"

RunnerFn = Callable[..., Any]


def build_create_task_args(exe_path: Path, args: str = "") -> list[str]:
    """Monta lista segura de argumentos para ``schtasks.exe /Create``."""
    cleaned_args = args.strip()
    if cleaned_args:
        task_run = f'"{exe_path}" {cleaned_args}'
    else:
        task_run = f'"{exe_path}"'

    return [
        "schtasks.exe",
        "/Create",
        "/TN",
        TASK_NAME,
        "/TR",
        task_run,
        "/SC",
        "ONLOGON",
        "/RL",
        "HIGHEST",
        "/F",
    ]


def build_delete_task_args() -> list[str]:
    """Monta lista segura de argumentos para ``schtasks.exe /Delete``."""
    return [
        "schtasks.exe",
        "/Delete",
        "/TN",
        TASK_NAME,
        "/F",
    ]


def build_query_task_args() -> list[str]:
    """Monta lista segura de argumentos para ``schtasks.exe /Query``."""
    return [
        "schtasks.exe",
        "/Query",
        "/TN",
        TASK_NAME,
    ]


def _resolve_target(exe_path: str | Path | None) -> tuple[Path, str, bool]:
    """Resolve executável e argumentos para registro no Agendador de Tarefas."""
    if exe_path is not None:
        return Path(exe_path).resolve(), "", False

    if is_frozen():
        return Path(sys.executable).resolve(), "", False

    app_script = (get_bundle_root() / "app.py").resolve()
    logger.warning(
        "Autostart em modo desenvolvimento: a tarefa apontará para '%s' executando '%s'. "
        "Para uso diário recomenda-se o executável empacotado HwPanel.exe.",
        sys.executable,
        app_script,
    )
    return Path(sys.executable).resolve(), f'"{app_script}"', True


def _run_schtasks(cmd: list[str], runner: RunnerFn) -> Any:
    """Executa ``schtasks.exe`` sem ``shell=True`` e com captura de saída."""
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "check": False,
    }
    if runner is subprocess.run:
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if create_no_window:
            kwargs["creationflags"] = create_no_window
    return runner(cmd, **kwargs)


def _extract_output(result: Any) -> str:
    """Extrai mensagem resumida de ``stderr`` ou ``stdout`` de um ``CompletedProcess``."""
    stderr = (getattr(result, "stderr", "") or "").strip()
    stdout = (getattr(result, "stdout", "") or "").strip()
    return stderr or stdout or f"código de saída {getattr(result, 'returncode', 'desconhecido')}"


def enable_autostart(
    exe_path: str | Path | None = None,
    *,
    runner: RunnerFn = subprocess.run,
) -> tuple[bool, str]:
    """Cria ou atualiza a tarefa agendada de inicialização automática do HwPanel."""
    target_exe, target_args, is_dev = _resolve_target(exe_path)
    cmd = build_create_task_args(target_exe, target_args)

    try:
        result = _run_schtasks(cmd, runner)
    except OSError as exc:
        msg = f"Falha ao executar schtasks.exe para habilitar autostart: {exc}"
        logger.error("%s", msg)
        return False, msg

    if getattr(result, "returncode", 1) == 0:
        msg = f"Inicialização automática '{TASK_NAME}' habilitada com sucesso."
        if is_dev:
            msg += " (Aviso: registrado em modo desenvolvimento via interpretador Python.)"
        logger.info("%s", msg)
        return True, msg

    detail = _extract_output(result)
    msg = (
        f"Não foi possível habilitar a inicialização automática '{TASK_NAME}' "
        f"(verifique privilégios de Administrador): {detail}"
    )
    logger.warning("%s", msg)
    return False, msg


def disable_autostart(*, runner: RunnerFn = subprocess.run) -> tuple[bool, str]:
    """Remove a tarefa agendada de inicialização automática do HwPanel."""
    cmd = build_delete_task_args()

    try:
        result = _run_schtasks(cmd, runner)
    except OSError as exc:
        msg = f"Falha ao executar schtasks.exe para desabilitar autostart: {exc}"
        logger.error("%s", msg)
        return False, msg

    if getattr(result, "returncode", 1) == 0:
        msg = f"Inicialização automática '{TASK_NAME}' removida com sucesso."
        logger.info("%s", msg)
        return True, msg

    detail = _extract_output(result)
    msg = f"Não foi possível remover a tarefa '{TASK_NAME}': {detail}"
    logger.warning("%s", msg)
    return False, msg


def is_autostart_enabled(*, runner: RunnerFn = subprocess.run) -> bool:
    """Consulta no Agendador de Tarefas se a tarefa do HwPanel está registrada."""
    cmd = build_query_task_args()
    try:
        result = _run_schtasks(cmd, runner)
    except OSError as exc:
        logger.debug("Falha ao consultar tarefa '%s' via schtasks.exe: %s", TASK_NAME, exc)
        return False
    return bool(getattr(result, "returncode", 1) == 0)


__all__ = [
    "TASK_NAME",
    "build_create_task_args",
    "build_delete_task_args",
    "build_query_task_args",
    "disable_autostart",
    "enable_autostart",
    "is_autostart_enabled",
]
