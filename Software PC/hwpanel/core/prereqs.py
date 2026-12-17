"""Detecção de pré-requisitos do sistema para o Assistente de Primeira Execução e diagnóstico.

Todas as verificações usam sondas injetáveis (``PrereqProbes``) com implementações reais
seguras por padrão e orçamento total de execução <= 5 s, permitindo 100% de testabilidade
sem depender do hardware ou de serviços reais em execução.
"""

from __future__ import annotations

import csv
import ctypes
import io
import logging
import os
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from core.paths import get_libs_dir

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constantes públicas e allowlist de URLs oficiais
# ---------------------------------------------------------------------------
OFFICIAL_URLS: dict[str, str] = {
    "lhm": "https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases",
    "openrgb": "https://openrgb.org/",
    "rtss": "https://www.guru3d.com/download/rtss-rivatuner-statistics-server-download/",
}

OFFICIAL_URL_ALLOWLIST: frozenset[str] = frozenset(OFFICIAL_URLS.values())

DEFAULT_OPENRGB_HOST = "127.0.0.1"
DEFAULT_OPENRGB_PORT = 6742
DEFAULT_PORT_TIMEOUT_S = 0.4
DEFAULT_DEVICE_PROBE_TIMEOUT_S = 1.0
DEFAULT_PROCESS_LIST_TIMEOUT_S = 1.5
DEFAULT_CHECK_BUDGET_S = 5.0

LHM_REQUIRED_DLL = "LibreHardwareMonitorLib.dll"
LHM_OPTIONAL_DLL = "HidSharp.dll"
RTSS_SHARED_MEMORY_NAME = "RTSSSharedMemoryV2"
_FILE_MAP_READ = 0x0004

# Nomes padronizados dos itens de pré-requisito
PREREQ_ADMIN = "Privilégio de Administrador"
PREREQ_LHM_DLLS = "DLLs do LibreHardwareMonitor"
PREREQ_OPENRGB = "OpenRGB (Servidor SDK)"
PREREQ_RTSS = "RTSS (On-Screen Display)"
PREREQ_RGB_CONFLICTS = "Conflitos de Software RGB"
PREREQ_RGB_DEVICES = "Dispositivos RGB (DRAM + GPU)"

# TODO: Confirmar nomes exatos via tasklist no PC do usuário
CONFLICTING_RGB_PROCESSES: dict[str, str] = {
    "xpgprime.exe": "XPG Prime",
    "xpg prime.exe": "XPG Prime",
    "gcc.exe": "Gigabyte Control Center (GCC)",
    "rgbfusion.exe": "Gigabyte RGB Fusion",
    "ledkeeper2.exe": "MSI Center / Mystic Light",
    "msi center.exe": "MSI Center",
    "icue.exe": "Corsair iCUE",
    "armourycrate.exe": "ASUS Armoury Crate",
    "signalrgb.exe": "SignalRGB",
}


class PrereqStatus(Enum):
    """Status padronizado de verificação de um pré-requisito."""

    OK = "ok"
    WARN = "warn"
    MISSING = "missing"


@dataclass(frozen=True)
class PrereqResult:
    """Resultado imutável de uma verificação de pré-requisito."""

    name: str
    status: PrereqStatus
    detail: str
    action: str = ""
    url: str = ""


def is_official_url(url: str) -> bool:
    """Retorna ``True`` apenas se ``url`` pertencer exatamente à allowlist oficial."""
    return isinstance(url, str) and url in OFFICIAL_URL_ALLOWLIST


# ---------------------------------------------------------------------------
# Sondas padrão seguras (Windows)
# ---------------------------------------------------------------------------
def default_is_admin() -> bool:
    """Verifica privilégio de Administrador via ``shell32.IsUserAnAdmin``."""
    try:
        shell32 = getattr(getattr(ctypes, "windll", None), "shell32", None)
        if shell32 is None:
            return False
        return bool(shell32.IsUserAnAdmin())
    except Exception as exc:
        logger.debug("Falha ao verificar IsUserAnAdmin: %s", exc)
        return False


def _default_file_exists(path: Path) -> bool:
    """Retorna ``True`` se ``path`` existir e for um arquivo regular."""
    try:
        return path.is_file()
    except OSError:
        return False


def _openrgb_common_paths() -> list[Path]:
    """Retorna locais comuns de instalação do OpenRGB no Windows."""
    candidates: list[Path] = []
    env_specs = (
        ("ProgramFiles", ("OpenRGB", "OpenRGB.exe")),
        ("ProgramFiles(x86)", ("OpenRGB", "OpenRGB.exe")),
        ("LOCALAPPDATA", ("Programs", "OpenRGB", "OpenRGB.exe")),
        ("LOCALAPPDATA", ("OpenRGB", "OpenRGB.exe")),
    )
    for env_var, parts in env_specs:
        base = os.environ.get(env_var, "").strip()
        if base:
            candidates.append(Path(base).joinpath(*parts))
    candidates.append(Path("C:/OpenRGB/OpenRGB.exe"))
    return candidates


def _find_process_exe_via_psutil(target_name_lower: str) -> Path | None:
    """Tenta obter o caminho do executável de um processo em execução via ``psutil``."""
    try:
        import psutil  # type: ignore[import-not-found]
    except ImportError:
        return None

    try:
        for proc in psutil.process_iter(["name", "exe"]):
            info = proc.info or {}
            name = (info.get("name") or "").strip().lower()
            if name == target_name_lower:
                exe = (info.get("exe") or "").strip()
                if exe:
                    candidate = Path(exe)
                    if candidate.is_file():
                        return candidate
    except Exception as exc:
        logger.debug("Erro ao consultar processo '%s' via psutil: %s", target_name_lower, exc)
    return None


def default_find_openrgb_executable(configured_path: str = "") -> Path | None:
    """Localiza ``OpenRGB.exe`` no config, locais comuns do Windows ou processo ativo."""
    cleaned = (configured_path or "").strip()
    if cleaned:
        configured = Path(os.path.expandvars(cleaned)).expanduser()
        if _default_file_exists(configured) and configured.suffix.lower() == ".exe":
            return configured

    for candidate in _openrgb_common_paths():
        if _default_file_exists(candidate) and candidate.suffix.lower() == ".exe":
            return candidate

    return _find_process_exe_via_psutil("openrgb.exe")


def default_is_port_open(
    host: str,
    port: int,
    timeout_s: float = DEFAULT_PORT_TIMEOUT_S,
) -> bool:
    """Testa abertura TCP rápida em ``(host, port)`` com timeout curto."""
    try:
        with socket.create_connection((host, int(port)), timeout=max(0.05, float(timeout_s))):
            return True
    except OSError:
        return False


def _rtss_common_paths() -> list[Path]:
    """Retorna locais comuns de instalação do RTSS no Windows."""
    candidates: list[Path] = []
    env_specs = (
        ("ProgramFiles(x86)", ("RivaTuner Statistics Server", "RTSS.exe")),
        ("ProgramFiles", ("RivaTuner Statistics Server", "RTSS.exe")),
    )
    for env_var, parts in env_specs:
        base = os.environ.get(env_var, "").strip()
        if base:
            candidates.append(Path(base).joinpath(*parts))
    return candidates


def _find_rtss_via_registry() -> Path | None:
    """Tenta localizar o caminho de instalação do RTSS via registro do Windows.

    TODO: Confirmar chave exata de registro e caminhos customizados do RTSS no PC do usuário.
    """
    try:
        import winreg
    except ImportError:
        return None

    uninstall_keys = (
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\RTSS",
        ),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\RTSS"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Unwinder\RTSS"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Unwinder\RTSS"),
    )
    for hive, subkey in uninstall_keys:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                for value_name in ("InstallPath", "InstallLocation", "DisplayIcon"):
                    try:
                        raw_val, _ = winreg.QueryValueEx(key, value_name)
                    except OSError:
                        continue
                    if not isinstance(raw_val, str) or not raw_val.strip():
                        continue
                    cleaned = raw_val.strip().strip('"').split(",")[0]
                    candidate = Path(cleaned)
                    if candidate.is_dir():
                        candidate = candidate / "RTSS.exe"
                    if _default_file_exists(candidate) and candidate.suffix.lower() == ".exe":
                        return candidate
        except OSError:
            continue
    return None


def default_find_rtss_executable() -> Path | None:
    """Localiza ``RTSS.exe`` em caminhos comuns do Windows ou no registro."""
    for candidate in _rtss_common_paths():
        if _default_file_exists(candidate):
            return candidate
    reg_path = _find_rtss_via_registry()
    if reg_path is not None:
        return reg_path
    return _find_process_exe_via_psutil("rtss.exe")


def default_is_rtss_shared_memory_open() -> bool:
    """Verifica se a memória compartilhada ``RTSSSharedMemoryV2`` está abrível (somente leitura)."""
    try:
        kernel32 = getattr(getattr(ctypes, "windll", None), "kernel32", None)
        if kernel32 is None:
            return False
        open_mapping = kernel32.OpenFileMappingW
        open_mapping.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
        open_mapping.restype = ctypes.c_void_p

        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int

        handle = open_mapping(_FILE_MAP_READ, 0, RTSS_SHARED_MEMORY_NAME)
        if not handle:
            return False
        try:
            return True
        finally:
            close_handle(handle)
    except Exception as exc:
        logger.debug("Falha ao testar OpenFileMappingW('%s'): %s", RTSS_SHARED_MEMORY_NAME, exc)
        return False


def _parse_tasklist_csv(stdout: str) -> set[str]:
    """Extrai nomes de processos (lowercase) da saída ``tasklist /FO CSV /NH``."""
    names: set[str] = set()
    reader = csv.reader(io.StringIO(stdout))
    for row in reader:
        if not row:
            continue
        image_name = row[0].strip().lower()
        if image_name and image_name.endswith(".exe"):
            names.add(image_name)
    return names


def default_list_running_processes(
    timeout_s: float = DEFAULT_PROCESS_LIST_TIMEOUT_S,
) -> set[str]:
    """Lista nomes de processos em execução (lowercase) via ``psutil`` ou ``tasklist`` fallback."""
    try:
        import psutil  # type: ignore[import-not-found]

        names: set[str] = set()
        for proc in psutil.process_iter(["name"]):
            name = (proc.info.get("name") or "").strip().lower()
            if name:
                names.add(name)
        return names
    except ImportError:
        pass
    except Exception as exc:
        logger.debug("Falha ao listar processos com psutil: %s; tentando tasklist.", exc)

    popen_kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": max(0.2, float(timeout_s)),
    }
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if create_no_window:
        popen_kwargs["creationflags"] = create_no_window

    try:
        completed = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], **popen_kwargs)
        if completed.returncode != 0:
            return set()
        return _parse_tasklist_csv(completed.stdout or "")
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Falha ao listar processos com tasklist: %s", exc)
        return set()


def _extract_device_type_name(dev: Any) -> str:
    """Extrai o nome do tipo de um dispositivo OpenRGB em letras maiúsculas."""
    dev_type = getattr(dev, "type", None)
    if dev_type is None:
        return "UNKNOWN"
    name = getattr(dev_type, "name", None)
    if isinstance(name, str) and name.strip():
        return name.strip().upper()
    return str(dev_type).strip().upper()


def default_probe_rgb_devices(
    host: str,
    port: int,
    timeout_s: float = DEFAULT_DEVICE_PROBE_TIMEOUT_S,
) -> list[str] | None:
    """Consulta rapidamente os tipos de dispositivos expostos pelo servidor OpenRGB SDK.

    Retorna uma lista de nomes de tipos (ex.: ``['DRAM', 'GPU']``), ``[]`` se não houver
    dispositivos, ou ``None`` em caso de erro/timeout na consulta.
    """
    result_box: dict[str, list[str] | None] = {"types": None}

    def _worker() -> None:
        client: Any | None = None
        try:
            from openrgb import OpenRGBClient

            client = OpenRGBClient(address=host, port=int(port), name="HwPanel-PrereqCheck")
            devices = list(getattr(client, "devices", ()) or ())
            result_box["types"] = [_extract_device_type_name(d) for d in devices]
        except Exception as exc:
            logger.debug("Falha ao consultar dispositivos OpenRGB (%s:%d): %s", host, port, exc)
            result_box["types"] = None
        finally:
            if client is not None:
                disconnect_fn = getattr(client, "disconnect", None)
                if callable(disconnect_fn):
                    try:
                        disconnect_fn()
                    except Exception:
                        pass

    worker = threading.Thread(target=_worker, name="hwpanel-openrgb-probe", daemon=True)
    worker.start()
    worker.join(timeout=max(0.1, float(timeout_s)))
    if worker.is_alive():
        logger.debug("Timeout (%.2fs) ao consultar dispositivos OpenRGB.", timeout_s)
        return None
    return result_box["types"]


# ---------------------------------------------------------------------------
# Contêiner de sondas injetáveis
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PrereqProbes:
    """Conjunto de sondas injetáveis usadas por ``run_prereq_checks``."""

    is_admin: Callable[[], bool] = default_is_admin
    get_libs_dir: Callable[[], Path] = get_libs_dir
    file_exists: Callable[[Path], bool] = _default_file_exists
    find_openrgb_executable: Callable[[str], Path | None] = default_find_openrgb_executable
    is_port_open: Callable[[str, int, float], bool] = default_is_port_open
    find_rtss_executable: Callable[[], Path | None] = default_find_rtss_executable
    is_rtss_shared_memory_open: Callable[[], bool] = default_is_rtss_shared_memory_open
    list_running_processes: Callable[[], set[str]] = default_list_running_processes
    probe_rgb_devices: Callable[[str, int, float], list[str] | None] = default_probe_rgb_devices
    monotonic: Callable[[], float] = time.monotonic


# ---------------------------------------------------------------------------
# Verificações individuais puras
# ---------------------------------------------------------------------------
def _safe_call(fn: Callable[..., Any], *args: Any, default: Any, label: str) -> Any:
    """Executa uma sonda isolando exceções inesperadas."""
    try:
        return fn(*args)
    except Exception as exc:
        logger.warning("Erro na sonda '%s': %s", label, exc)
        return default


def check_admin(probes: PrereqProbes) -> PrereqResult:
    """Verifica se o HwPanel está rodando com privilégio de Administrador."""
    elevated = bool(_safe_call(probes.is_admin, default=False, label="is_admin"))
    if elevated:
        return PrereqResult(
            name=PREREQ_ADMIN,
            status=PrereqStatus.OK,
            detail="Executando como Administrador. Acesso completo aos sensores Ring0 (LHM).",
        )
    return PrereqResult(
        name=PREREQ_ADMIN,
        status=PrereqStatus.WARN,
        detail=(
            "HwPanel não está executando como Administrador. Alguns sensores de CPU/GPU "
            "e o acesso SMBus podem ficar indisponíveis."
        ),
        action="Feche e abra o HwPanel com 'Executar como administrador'.",
    )


def check_lhm_dlls(probes: PrereqProbes) -> PrereqResult:
    """Verifica a presença das DLLs do LibreHardwareMonitor em ``libs/``."""
    libs_dir = _safe_call(probes.get_libs_dir, default=Path("libs"), label="get_libs_dir")
    lhm_dll = Path(libs_dir) / LHM_REQUIRED_DLL
    hid_dll = Path(libs_dir) / LHM_OPTIONAL_DLL

    has_lhm = bool(_safe_call(probes.file_exists, lhm_dll, default=False, label="lhm_dll"))
    has_hid = bool(_safe_call(probes.file_exists, hid_dll, default=False, label="hid_dll"))

    if has_lhm and has_hid:
        return PrereqResult(
            name=PREREQ_LHM_DLLS,
            status=PrereqStatus.OK,
            detail=f"{LHM_REQUIRED_DLL} e {LHM_OPTIONAL_DLL} encontradas em '{libs_dir}'.",
        )
    if has_lhm and not has_hid:
        return PrereqResult(
            name=PREREQ_LHM_DLLS,
            status=PrereqStatus.WARN,
            detail=(
                f"{LHM_REQUIRED_DLL} encontrada em '{libs_dir}', "
                f"mas {LHM_OPTIONAL_DLL} está ausente."
            ),
            action=(
                f"Baixe a release oficial do LibreHardwareMonitor e copie "
                f"{LHM_OPTIONAL_DLL} para '{libs_dir}'."
            ),
            url=OFFICIAL_URLS["lhm"],
        )
    return PrereqResult(
        name=PREREQ_LHM_DLLS,
        status=PrereqStatus.MISSING,
        detail=f"{LHM_REQUIRED_DLL} não encontrada em '{libs_dir}'.",
        action=(
            f"Baixe o LibreHardwareMonitor oficial (MPL-2.0) e extraia as DLLs em '{libs_dir}'."
        ),
        url=OFFICIAL_URLS["lhm"],
    )


def check_openrgb(
    probes: PrereqProbes,
    *,
    openrgb_path: str = "",
    host: str = DEFAULT_OPENRGB_HOST,
    port: int = DEFAULT_OPENRGB_PORT,
    running_processes: set[str] | None = None,
    port_timeout_s: float = DEFAULT_PORT_TIMEOUT_S,
) -> tuple[PrereqResult, bool]:
    """Verifica instalação do OpenRGB e se o servidor SDK responde na porta configurada."""
    procs = {p.lower() for p in (running_processes or set())}
    server_listening = bool(
        _safe_call(
            probes.is_port_open,
            host,
            int(port),
            port_timeout_s,
            default=False,
            label="openrgb_port",
        )
    )
    exe_path = _safe_call(
        probes.find_openrgb_executable,
        openrgb_path,
        default=None,
        label="find_openrgb_executable",
    )
    proc_running = "openrgb.exe" in procs

    if server_listening:
        loc_info = f" ({exe_path})" if exe_path is not None else ""
        return (
            PrereqResult(
                name=PREREQ_OPENRGB,
                status=PrereqStatus.OK,
                detail=f"Servidor SDK do OpenRGB ativo em {host}:{port}{loc_info}.",
            ),
            True,
        )

    if proc_running:
        return (
            PrereqResult(
                name=PREREQ_OPENRGB,
                status=PrereqStatus.WARN,
                detail=(
                    f"OpenRGB está em execução, mas o servidor SDK em {host}:{port} "
                    "não está respondendo."
                ),
                action=(
                    "Ative o servidor SDK no OpenRGB (aba 'SDK Server' → 'Start Server') "
                    "ou use 'Iniciar OpenRGB com servidor'."
                ),
                url=OFFICIAL_URLS["openrgb"],
            ),
            False,
        )

    if exe_path is not None:
        return (
            PrereqResult(
                name=PREREQ_OPENRGB,
                status=PrereqStatus.WARN,
                detail=(
                    f"OpenRGB instalado em '{exe_path}', mas o servidor SDK "
                    f"({host}:{port}) está fechado."
                ),
                action="Clique em 'Iniciar OpenRGB com servidor' ou abra o OpenRGB com --server.",
                url=OFFICIAL_URLS["openrgb"],
            ),
            False,
        )

    return (
        PrereqResult(
            name=PREREQ_OPENRGB,
            status=PrereqStatus.MISSING,
            detail=(
                f"OpenRGB não encontrado nos locais padrão e servidor SDK "
                f"({host}:{port}) inacessível."
            ),
            action=(
                "Instale o OpenRGB oficial (GPL-2.0, não redistribuído pelo HwPanel) "
                "ou selecione o OpenRGB.exe manualmente."
            ),
            url=OFFICIAL_URLS["openrgb"],
        ),
        False,
    )


def check_rtss(
    probes: PrereqProbes,
    *,
    running_processes: set[str] | None = None,
) -> PrereqResult:
    """Verifica instalação do RTSS e disponibilidade da memória compartilhada."""
    procs = {p.lower() for p in (running_processes or set())}
    shm_open = bool(
        _safe_call(
            probes.is_rtss_shared_memory_open,
            default=False,
            label="rtss_shared_memory",
        )
    )
    exe_path = _safe_call(
        probes.find_rtss_executable,
        default=None,
        label="find_rtss_executable",
    )
    proc_running = "rtss.exe" in procs

    if shm_open:
        return PrereqResult(
            name=PREREQ_RTSS,
            status=PrereqStatus.OK,
            detail=(
                f"RTSS ativo com memória compartilhada '{RTSS_SHARED_MEMORY_NAME}' disponível."
            ),
        )

    if proc_running:
        return PrereqResult(
            name=PREREQ_RTSS,
            status=PrereqStatus.WARN,
            detail=(
                f"RTSS.exe está em execução, mas '{RTSS_SHARED_MEMORY_NAME}' "
                "não pôde ser aberta."
            ),
            action="Reinicie o RivaTuner Statistics Server e clique em 'Verificar novamente'.",
            url=OFFICIAL_URLS["rtss"],
        )

    if exe_path is not None:
        return PrereqResult(
            name=PREREQ_RTSS,
            status=PrereqStatus.WARN,
            detail=(
                f"RTSS instalado em '{exe_path}', mas fechado "
                f"(memória compartilhada '{RTSS_SHARED_MEMORY_NAME}' inativa)."
            ),
            action="Abra o RivaTuner Statistics Server para exibir o OSD nos jogos.",
            url=OFFICIAL_URLS["rtss"],
        )

    return PrereqResult(
        name=PREREQ_RTSS,
        status=PrereqStatus.MISSING,
        detail="RTSS não instalado ou não encontrado nos locais padrão do Windows.",
        action=(
            "Baixe e instale o RTSS na página oficial do Guru3D "
            "(software proprietário, não redistribuído pelo HwPanel)."
        ),
        url=OFFICIAL_URLS["rtss"],
    )


def check_conflicting_rgb_software(
    running_processes: set[str] | None,
    *,
    known_conflicts: Mapping[str, str] = CONFLICTING_RGB_PROCESSES,
) -> PrereqResult:
    """Detecta softwares RGB de fabricantes em execução que disputam o barramento SMBus."""
    procs = {p.lower() for p in (running_processes or set())}
    detected: list[str] = []
    seen_labels: set[str] = set()

    for proc_name, friendly_name in sorted(known_conflicts.items()):
        if proc_name.lower() in procs and friendly_name not in seen_labels:
            detected.append(f"{friendly_name} ({proc_name})")
            seen_labels.add(friendly_name)

    if not detected:
        return PrereqResult(
            name=PREREQ_RGB_CONFLICTS,
            status=PrereqStatus.OK,
            detail="Nenhum software RGB conflitante detectado em execução.",
        )

    joined = ", ".join(detected)
    return PrereqResult(
        name=PREREQ_RGB_CONFLICTS,
        status=PrereqStatus.WARN,
        detail=(
            f"Software(s) RGB conflitante(s) em execução: {joined}. "
            "Pode ocorrer conflito de SMBus com o OpenRGB ao controlar RAM e GPU."
        ),
        action=(
            "Feche esses aplicativos RGB (incluindo processos em segundo plano) "
            "antes de usar o controle RGB do HwPanel."
        ),
    )


def check_rgb_devices(
    probes: PrereqProbes,
    *,
    server_listening: bool,
    host: str = DEFAULT_OPENRGB_HOST,
    port: int = DEFAULT_OPENRGB_PORT,
    timeout_s: float = DEFAULT_DEVICE_PROBE_TIMEOUT_S,
) -> PrereqResult:
    """Verifica se o OpenRGB expõe dispositivos ``DRAM`` e ``GPU`` quando o servidor está ativo."""
    if not server_listening:
        return PrereqResult(
            name=PREREQ_RGB_DEVICES,
            status=PrereqStatus.WARN,
            detail="Verificação pendente: o servidor SDK do OpenRGB não está ativo.",
            action="Inicie o servidor OpenRGB e clique em 'Verificar novamente'.",
        )

    raw_types = _safe_call(
        probes.probe_rgb_devices,
        host,
        int(port),
        timeout_s,
        default=None,
        label="probe_rgb_devices",
    )
    if raw_types is None:
        return PrereqResult(
            name=PREREQ_RGB_DEVICES,
            status=PrereqStatus.WARN,
            detail=(
                "Servidor OpenRGB respondeu na porta, mas não foi possível consultar "
                "os dispositivos dentro do tempo limite."
            ),
            action="Verifique no OpenRGB se os dispositivos estão listados e tente novamente.",
        )

    normalized = {str(item).strip().upper() for item in raw_types if str(item).strip()}
    has_dram = "DRAM" in normalized
    has_gpu = "GPU" in normalized

    if has_dram and has_gpu:
        return PrereqResult(
            name=PREREQ_RGB_DEVICES,
            status=PrereqStatus.OK,
            detail="Dispositivos DRAM e GPU detectados pelo servidor OpenRGB.",
        )

    if has_dram and not has_gpu:
        return PrereqResult(
            name=PREREQ_RGB_DEVICES,
            status=PrereqStatus.WARN,
            detail="Dispositivo DRAM detectado, mas nenhuma GPU RGB foi reportada pelo OpenRGB.",
            action=(
                "Verifique o suporte da GPU no OpenRGB e feche softwares RGB conflitantes "
                "(ex.: GCC/RGB Fusion)."
            ),
        )

    if has_gpu and not has_dram:
        return PrereqResult(
            name=PREREQ_RGB_DEVICES,
            status=PrereqStatus.WARN,
            detail="Dispositivo GPU detectado, mas nenhum módulo DRAM foi reportado pelo OpenRGB.",
            action=(
                "Execute o OpenRGB como Administrador para habilitar a detecção SMBus da RAM "
                "e feche softwares RGB conflitantes."
            ),
        )

    return PrereqResult(
        name=PREREQ_RGB_DEVICES,
        status=PrereqStatus.WARN,
        detail="Nenhum dispositivo DRAM ou GPU detectado pelo OpenRGB.",
        action=(
            "Abra o OpenRGB como Administrador, verifique se DRAM/GPU aparecem na lista "
            "e feche softwares RGB conflitantes."
        ),
    )


def run_prereq_checks(
    *,
    openrgb_path: str = "",
    openrgb_host: str = DEFAULT_OPENRGB_HOST,
    openrgb_port: int = DEFAULT_OPENRGB_PORT,
    probes: PrereqProbes | None = None,
    budget_s: float = DEFAULT_CHECK_BUDGET_S,
) -> list[PrereqResult]:
    """Executa as 6 verificações de pré-requisitos respeitando ``budget_s`` (padrão <= 5 s)."""
    active_probes = probes or PrereqProbes()
    deadline = active_probes.monotonic() + max(0.5, float(budget_s))

    running_processes = _safe_call(
        active_probes.list_running_processes,
        default=set(),
        label="list_running_processes",
    )
    if not isinstance(running_processes, set):
        running_processes = {str(p).lower() for p in (running_processes or ())}

    admin_res = check_admin(active_probes)
    lhm_res = check_lhm_dlls(active_probes)

    remaining_for_port = max(
        0.05, min(DEFAULT_PORT_TIMEOUT_S, deadline - active_probes.monotonic())
    )
    openrgb_res, server_listening = check_openrgb(
        active_probes,
        openrgb_path=openrgb_path,
        host=openrgb_host,
        port=openrgb_port,
        running_processes=running_processes,
        port_timeout_s=remaining_for_port,
    )

    rtss_res = check_rtss(active_probes, running_processes=running_processes)
    conflicts_res = check_conflicting_rgb_software(running_processes)

    remaining_for_devices = max(
        0.1,
        min(DEFAULT_DEVICE_PROBE_TIMEOUT_S, deadline - active_probes.monotonic()),
    )
    rgb_devices_res = check_rgb_devices(
        active_probes,
        server_listening=server_listening,
        host=openrgb_host,
        port=openrgb_port,
        timeout_s=remaining_for_devices,
    )

    return [
        admin_res,
        lhm_res,
        openrgb_res,
        rtss_res,
        conflicts_res,
        rgb_devices_res,
    ]


__all__ = [
    "CONFLICTING_RGB_PROCESSES",
    "DEFAULT_CHECK_BUDGET_S",
    "DEFAULT_DEVICE_PROBE_TIMEOUT_S",
    "DEFAULT_OPENRGB_HOST",
    "DEFAULT_OPENRGB_PORT",
    "DEFAULT_PORT_TIMEOUT_S",
    "DEFAULT_PROCESS_LIST_TIMEOUT_S",
    "LHM_OPTIONAL_DLL",
    "LHM_REQUIRED_DLL",
    "OFFICIAL_URLS",
    "OFFICIAL_URL_ALLOWLIST",
    "PREREQ_ADMIN",
    "PREREQ_LHM_DLLS",
    "PREREQ_OPENRGB",
    "PREREQ_RGB_CONFLICTS",
    "PREREQ_RGB_DEVICES",
    "PREREQ_RTSS",
    "PrereqProbes",
    "PrereqResult",
    "PrereqStatus",
    "RTSS_SHARED_MEMORY_NAME",
    "check_admin",
    "check_conflicting_rgb_software",
    "check_lhm_dlls",
    "check_openrgb",
    "check_rgb_devices",
    "check_rtss",
    "default_find_openrgb_executable",
    "default_find_rtss_executable",
    "default_is_admin",
    "default_is_port_open",
    "default_is_rtss_shared_memory_open",
    "default_list_running_processes",
    "default_probe_rgb_devices",
    "is_official_url",
    "run_prereq_checks",
]
