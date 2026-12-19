"""Resolução unificada de diretórios (modo desenvolvimento e PyInstaller congelado)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

APP_DATA_DIR_NAME = "HwPanel"


def is_frozen() -> bool:
    """Retorna ``True`` quando executando a partir de um bundle PyInstaller."""
    return bool(getattr(sys, "frozen", False))


def get_bundle_root() -> Path:
    """Retorna a raiz de recursos (``sys._MEIPASS`` quando congelado, ou raiz ``hwpanel/``)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_libs_dir() -> Path:
    """Retorna o diretório de DLLs (``libs/``) compatível com dev e PyInstaller one-folder.

    Quando congelado, verifica tanto ``<pasta_do_exe>/libs`` quanto ``_internal/libs``
    (``sys._MEIPASS/libs``), priorizando o caminho que contiver ``LibreHardwareMonitorLib.dll``.
    """
    candidates: list[Path] = []
    if is_frozen():
        candidates.append(Path(sys.executable).resolve().parent / "libs")
    candidates.append(get_bundle_root() / "libs")

    for cand in candidates:
        if (cand / "LibreHardwareMonitorLib.dll").is_file():
            return cand
    for cand in candidates:
        if cand.is_dir():
            return cand
    return candidates[0]


def get_user_data_dir() -> Path:
    """Retorna ``%APPDATA%\\HwPanel`` para config e logs (nunca ao lado do executável)."""
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        return Path(appdata) / APP_DATA_DIR_NAME
    return Path.home() / "AppData" / "Roaming" / APP_DATA_DIR_NAME


def get_logs_dir() -> Path:
    """Retorna ``%APPDATA%\\HwPanel\\logs`` para arquivos de log rotacionados."""
    return get_user_data_dir() / "logs"


def get_default_config_path() -> Path:
    """Retorna ``%APPDATA%\\HwPanel\\config.json``."""
    return get_user_data_dir() / "config.json"


def load_packaging_module(module_name: str) -> Any:
    """Carrega módulo de ``packaging/<module_name>.py`` sem sombrear o pacote PyPI ``packaging``."""
    import importlib.util

    candidates = [
        get_bundle_root() / "packaging" / f"{module_name}.py",
        Path(__file__).resolve().parent.parent / "packaging" / f"{module_name}.py",
    ]
    for candidate in candidates:
        if candidate.is_file():
            spec = importlib.util.spec_from_file_location(
                f"hwpanel_packaging_{module_name}",
                candidate,
            )
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    raise FileNotFoundError(f"Módulo packaging/{module_name}.py não encontrado.")


__all__ = [
    "APP_DATA_DIR_NAME",
    "get_bundle_root",
    "get_default_config_path",
    "get_libs_dir",
    "get_logs_dir",
    "get_user_data_dir",
    "is_frozen",
    "load_packaging_module",
]
