"""Testes automatizados do Agente K: detecção de pré-requisitos e FirstRunWizard."""

from __future__ import annotations

import ast
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.commands import SaveConfig, SetOpenRgbSettings
from core.config import HwPanelConfig
from core.prereqs import (
    CONFLICTING_RGB_PROCESSES,
    LHM_OPTIONAL_DLL,
    LHM_REQUIRED_DLL,
    OFFICIAL_URL_ALLOWLIST,
    OFFICIAL_URLS,
    PREREQ_ADMIN,
    PREREQ_LHM_DLLS,
    PREREQ_OPENRGB,
    PREREQ_RGB_CONFLICTS,
    PREREQ_RGB_DEVICES,
    PREREQ_RTSS,
    PrereqProbes,
    PrereqResult,
    PrereqStatus,
    _parse_tasklist_csv,
    is_official_url,
    run_prereq_checks,
)
from core.state import StateStore
from ui.wizard import (
    PREREQ_BADGE_STYLES,
    WIZARD_ANTICHEAT_NOTICE,
    FirstRunWizard,
    enqueue_openrgb_executable_selection,
    launch_openrgb_server,
    open_official_url,
    wizard_continue_button_label,
)


def _by_name(results: list[PrereqResult]) -> dict[str, PrereqResult]:
    return {r.name: r for r in results}


def _make_all_ok_probes(libs_dir: Path | None = None) -> PrereqProbes:
    base_libs = libs_dir or Path("C:/HwPanel/libs")
    return PrereqProbes(
        is_admin=lambda: True,
        get_libs_dir=lambda: base_libs,
        file_exists=lambda p: p.name in {LHM_REQUIRED_DLL, LHM_OPTIONAL_DLL},
        find_openrgb_executable=lambda _cfg: Path("C:/Program Files/OpenRGB/OpenRGB.exe"),
        is_port_open=lambda _h, _p, _t: True,
        find_rtss_executable=lambda: Path(
            "C:/Program Files (x86)/RivaTuner Statistics Server/RTSS.exe"
        ),
        is_rtss_shared_memory_open=lambda: True,
        list_running_processes=lambda: {"openrgb.exe", "rtss.exe", "explorer.exe"},
        probe_rgb_devices=lambda _h, _p, _t: ["DRAM", "GPU"],
    )


# ---------------------------------------------------------------------------
# 1. Combinações completas de run_prereq_checks com PrereqProbes simuladas
# ---------------------------------------------------------------------------


def test_prereqs_all_ok() -> None:
    results = run_prereq_checks(probes=_make_all_ok_probes())
    assert len(results) == 6
    assert all(r.status == PrereqStatus.OK for r in results)

    by_name = _by_name(results)
    assert by_name[PREREQ_ADMIN].status == PrereqStatus.OK
    assert by_name[PREREQ_LHM_DLLS].status == PrereqStatus.OK
    assert by_name[PREREQ_OPENRGB].status == PrereqStatus.OK
    assert by_name[PREREQ_RTSS].status == PrereqStatus.OK
    assert by_name[PREREQ_RGB_CONFLICTS].status == PrereqStatus.OK
    assert by_name[PREREQ_RGB_DEVICES].status == PrereqStatus.OK


def test_prereqs_without_openrgb() -> None:
    probes = PrereqProbes(
        is_admin=lambda: True,
        get_libs_dir=lambda: Path("C:/HwPanel/libs"),
        file_exists=lambda p: p.name in {LHM_REQUIRED_DLL, LHM_OPTIONAL_DLL},
        find_openrgb_executable=lambda _cfg: None,
        is_port_open=lambda _h, _p, _t: False,
        find_rtss_executable=lambda: Path("C:/RTSS/RTSS.exe"),
        is_rtss_shared_memory_open=lambda: True,
        list_running_processes=lambda: {"rtss.exe"},
        probe_rgb_devices=lambda _h, _p, _t: pytest.fail(
            "Não deve consultar dispositivos quando a porta do OpenRGB está fechada"
        ),
    )
    by_name = _by_name(run_prereq_checks(probes=probes))
    assert by_name[PREREQ_OPENRGB].status == PrereqStatus.MISSING
    assert by_name[PREREQ_OPENRGB].url == OFFICIAL_URLS["openrgb"]
    assert by_name[PREREQ_RGB_DEVICES].status == PrereqStatus.WARN


def test_prereqs_openrgb_installed_but_port_closed() -> None:
    probes = PrereqProbes(
        is_admin=lambda: True,
        get_libs_dir=lambda: Path("C:/HwPanel/libs"),
        file_exists=lambda _p: True,
        find_openrgb_executable=lambda _cfg: Path("C:/Program Files/OpenRGB/OpenRGB.exe"),
        is_port_open=lambda _h, _p, _t: False,
        find_rtss_executable=lambda: Path("C:/RTSS/RTSS.exe"),
        is_rtss_shared_memory_open=lambda: True,
        list_running_processes=lambda: {"rtss.exe"},
        probe_rgb_devices=lambda _h, _p, _t: [],
    )
    by_name = _by_name(run_prereq_checks(probes=probes))
    assert by_name[PREREQ_OPENRGB].status == PrereqStatus.WARN
    assert "fechado" in by_name[PREREQ_OPENRGB].detail.lower()
    assert by_name[PREREQ_OPENRGB].url == OFFICIAL_URLS["openrgb"]

    # Também cobre caso em que OpenRGB.exe está rodando, mas servidor SDK desligado
    probes_running = PrereqProbes(
        is_admin=lambda: True,
        get_libs_dir=lambda: Path("C:/HwPanel/libs"),
        file_exists=lambda _p: True,
        find_openrgb_executable=lambda _cfg: None,
        is_port_open=lambda _h, _p, _t: False,
        find_rtss_executable=lambda: Path("C:/RTSS/RTSS.exe"),
        is_rtss_shared_memory_open=lambda: True,
        list_running_processes=lambda: {"openrgb.exe", "rtss.exe"},
        probe_rgb_devices=lambda _h, _p, _t: [],
    )
    by_name_running = _by_name(run_prereq_checks(probes=probes_running))
    assert by_name_running[PREREQ_OPENRGB].status == PrereqStatus.WARN
    assert "execução" in by_name_running[PREREQ_OPENRGB].detail.lower()


def test_prereqs_rtss_installed_closed_vs_not_installed_vs_running_no_shm() -> None:
    # 1) Instalado mas fechado -> WARN
    probes_closed = PrereqProbes(
        is_admin=lambda: True,
        get_libs_dir=lambda: Path("C:/HwPanel/libs"),
        file_exists=lambda _p: True,
        find_openrgb_executable=lambda _cfg: Path("C:/OpenRGB/OpenRGB.exe"),
        is_port_open=lambda _h, _p, _t: True,
        find_rtss_executable=lambda: Path(
            "C:/Program Files (x86)/RivaTuner Statistics Server/RTSS.exe"
        ),
        is_rtss_shared_memory_open=lambda: False,
        list_running_processes=lambda: {"openrgb.exe"},
        probe_rgb_devices=lambda _h, _p, _t: ["DRAM", "GPU"],
    )
    res_closed = _by_name(run_prereq_checks(probes=probes_closed))[PREREQ_RTSS]
    assert res_closed.status == PrereqStatus.WARN
    assert "fechado" in res_closed.detail.lower()
    assert res_closed.url == OFFICIAL_URLS["rtss"]

    # 2) Não instalado -> MISSING
    probes_missing = PrereqProbes(
        is_admin=lambda: True,
        get_libs_dir=lambda: Path("C:/HwPanel/libs"),
        file_exists=lambda _p: True,
        find_openrgb_executable=lambda _cfg: Path("C:/OpenRGB/OpenRGB.exe"),
        is_port_open=lambda _h, _p, _t: True,
        find_rtss_executable=lambda: None,
        is_rtss_shared_memory_open=lambda: False,
        list_running_processes=lambda: {"openrgb.exe"},
        probe_rgb_devices=lambda _h, _p, _t: ["DRAM", "GPU"],
    )
    res_missing = _by_name(run_prereq_checks(probes=probes_missing))[PREREQ_RTSS]
    assert res_missing.status == PrereqStatus.MISSING
    assert "não instalado" in res_missing.detail.lower()
    assert res_missing.url == OFFICIAL_URLS["rtss"]

    # 3) Processo rodando, mas SHM indisponível -> WARN
    probes_no_shm = PrereqProbes(
        is_admin=lambda: True,
        get_libs_dir=lambda: Path("C:/HwPanel/libs"),
        file_exists=lambda _p: True,
        find_openrgb_executable=lambda _cfg: Path("C:/OpenRGB/OpenRGB.exe"),
        is_port_open=lambda _h, _p, _t: True,
        find_rtss_executable=lambda: Path("C:/RTSS/RTSS.exe"),
        is_rtss_shared_memory_open=lambda: False,
        list_running_processes=lambda: {"openrgb.exe", "rtss.exe"},
        probe_rgb_devices=lambda _h, _p, _t: ["DRAM", "GPU"],
    )
    res_no_shm = _by_name(run_prereq_checks(probes=probes_no_shm))[PREREQ_RTSS]
    assert res_no_shm.status == PrereqStatus.WARN
    assert "rtsssharedmemoryv2" in res_no_shm.detail.lower()


def test_prereqs_without_admin() -> None:
    base = _make_all_ok_probes()
    probes = PrereqProbes(**{**base.__dict__, "is_admin": lambda: False})
    res = _by_name(run_prereq_checks(probes=probes))[PREREQ_ADMIN]
    assert res.status == PrereqStatus.WARN
    assert "administrador" in res.detail.lower()
    assert "administrador" in res.action.lower()


def test_prereqs_lhm_dlls_missing_and_partial(tmp_path: Path) -> None:
    # Ambas ausentes -> MISSING
    base = _make_all_ok_probes(libs_dir=tmp_path)
    probes_missing = PrereqProbes(
        **{
            **base.__dict__,
            "get_libs_dir": lambda: tmp_path,
            "file_exists": lambda p: p.is_file(),
        }
    )
    res_missing = _by_name(run_prereq_checks(probes=probes_missing))[PREREQ_LHM_DLLS]
    assert res_missing.status == PrereqStatus.MISSING
    assert res_missing.url == OFFICIAL_URLS["lhm"]

    # Apenas LibreHardwareMonitorLib.dll presente (sem HidSharp.dll) -> WARN
    (tmp_path / LHM_REQUIRED_DLL).write_bytes(b"dll")
    res_partial = _by_name(run_prereq_checks(probes=probes_missing))[PREREQ_LHM_DLLS]
    assert res_partial.status == PrereqStatus.WARN
    assert LHM_OPTIONAL_DLL in res_partial.detail

    # Ambas presentes -> OK
    (tmp_path / LHM_OPTIONAL_DLL).write_bytes(b"dll")
    res_ok = _by_name(run_prereq_checks(probes=probes_missing))[PREREQ_LHM_DLLS]
    assert res_ok.status == PrereqStatus.OK


def test_prereqs_conflicting_rgb_software_running() -> None:
    base = _make_all_ok_probes()
    probes = PrereqProbes(
        **{
            **base.__dict__,
            "list_running_processes": lambda: {
                "openrgb.exe",
                "gcc.exe",
                "icue.exe",
                "xpgprime.exe",
            },
        }
    )
    res = _by_name(run_prereq_checks(probes=probes))[PREREQ_RGB_CONFLICTS]
    assert res.status == PrereqStatus.WARN
    assert "smbus" in res.detail.lower()
    assert "gcc.exe" in res.detail.lower()
    assert "icue.exe" in res.detail.lower()
    assert "xpgprime.exe" in res.detail.lower()
    assert len(CONFLICTING_RGB_PROCESSES) >= 6


@pytest.mark.parametrize(
    ("detected_types", "expected_status", "expected_fragment"),
    [
        (["DRAM", "GPU"], PrereqStatus.OK, "dram e gpu"),
        (["DRAM"], PrereqStatus.WARN, "nenhuma gpu"),
        (["GPU"], PrereqStatus.WARN, "nenhum módulo dram"),
        ([], PrereqStatus.WARN, "nenhum dispositivo dram ou gpu"),
        (["MOTHERBOARD", "MOUSE"], PrereqStatus.WARN, "nenhum dispositivo dram ou gpu"),
        (None, PrereqStatus.WARN, "tempo limite"),
    ],
)
def test_prereqs_rgb_devices_combinations(
    detected_types: list[str] | None,
    expected_status: PrereqStatus,
    expected_fragment: str,
) -> None:
    base = _make_all_ok_probes()
    probes = PrereqProbes(
        **{
            **base.__dict__,
            "probe_rgb_devices": lambda _h, _p, _t: detected_types,
        }
    )
    res = _by_name(run_prereq_checks(probes=probes))[PREREQ_RGB_DEVICES]
    assert res.status == expected_status
    assert expected_fragment in res.detail.lower()


def test_prereqs_probe_exceptions_isolated_and_budget_fast() -> None:
    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("falha simulada na sonda")

    probes = PrereqProbes(
        is_admin=_boom,
        get_libs_dir=_boom,
        file_exists=_boom,
        find_openrgb_executable=_boom,
        is_port_open=_boom,
        find_rtss_executable=_boom,
        is_rtss_shared_memory_open=_boom,
        list_running_processes=_boom,
        probe_rgb_devices=_boom,
    )
    t0 = time.monotonic()
    results = run_prereq_checks(probes=probes, budget_s=5.0)
    elapsed = time.monotonic() - t0
    assert len(results) == 6
    assert elapsed < 1.0


def test_parse_tasklist_csv() -> None:
    sample = (
        '"System Idle Process","0","Services","0","8 K"\n'
        '"RTSS.exe","4120","Console","1","22,100 K"\n'
        '"OpenRGB.exe","5200","Console","1","45,000 K"\n'
        '"GCC.exe","6100","Console","1","90,000 K"\n'
    )
    parsed = _parse_tasklist_csv(sample)
    assert parsed == {"rtss.exe", "openrgb.exe", "gcc.exe"}


# ---------------------------------------------------------------------------
# 2. Allowlist estrita de URLs oficiais
# ---------------------------------------------------------------------------


def test_official_url_allowlist_and_opener() -> None:
    assert OFFICIAL_URLS["lhm"] == (
        "https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases"
    )
    assert OFFICIAL_URLS["openrgb"] == "https://openrgb.org/"
    assert OFFICIAL_URLS["rtss"] == (
        "https://www.guru3d.com/download/rtss-rivatuner-statistics-server-download/"
    )

    opened: list[str] = []
    for url in OFFICIAL_URL_ALLOWLIST:
        assert is_official_url(url) is True
        assert open_official_url(url, opener=opened.append) is True
    assert set(opened) == OFFICIAL_URL_ALLOWLIST

    blocked_urls = [
        "",
        "http://openrgb.org/",
        "https://openrgb.org/malicious",
        "https://evil.example.com/download.exe",
        "https://github.com/outro/repo/releases",
        "file:///C:/Windows/System32/cmd.exe",
        "javascript:alert(1)",
    ]
    opened.clear()
    for bad_url in blocked_urls:
        assert is_official_url(bad_url) is False
        assert open_official_url(bad_url, opener=opened.append) is False
    assert opened == []


# ---------------------------------------------------------------------------
# 3. Helpers do FirstRunWizard, comandos, launcher, anti-cheat e arquitetura
# ---------------------------------------------------------------------------


def test_enqueue_openrgb_executable_selection() -> None:
    store = StateStore()
    store.set_config(HwPanelConfig(openrgb_auto_launch=True))

    assert enqueue_openrgb_executable_selection(store, "") is False
    assert store.command_queue.empty()

    selected = r"C:\Tools\OpenRGB\OpenRGB.exe"
    assert enqueue_openrgb_executable_selection(store, selected) is True

    cmd1 = store.command_queue.get_nowait()
    cmd2 = store.command_queue.get_nowait()
    assert cmd1 == SetOpenRgbSettings(path=selected, auto_launch=True)
    assert cmd2 == SaveConfig()
    assert store.command_queue.empty()


def test_launch_openrgb_server_success_failure_and_missing_module() -> None:
    # 1) Sucesso via mock do módulo packaging/openrgb_launcher.py
    class FakeLauncherOk:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        def ensure_running(self) -> bool:
            return True

    ok, msg = launch_openrgb_server(
        openrgb_path="C:/OpenRGB/OpenRGB.exe",
        host="127.0.0.1",
        port=6742,
        loader=lambda _name: SimpleNamespace(OpenRgbLauncher=FakeLauncherOk),
    )
    assert ok is True
    assert "6742" in msg

    # 2) Falha ao iniciar -> orienta manualmente
    class FakeLauncherFail:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def ensure_running(self) -> bool:
            return False

    ok_fail, msg_fail = launch_openrgb_server(
        loader=lambda _name: SimpleNamespace(OpenRgbLauncher=FakeLauncherFail),
    )
    assert ok_fail is False
    assert "--server" in msg_fail

    # 3) Módulo indisponível -> orienta manualmente sem levantar exceção
    def _missing_loader(_name: str) -> Any:
        raise FileNotFoundError("openrgb_launcher.py ausente")

    ok_missing, msg_missing = launch_openrgb_server(loader=_missing_loader)
    assert ok_missing is False
    assert "manualmente" in msg_missing.lower()


def test_wizard_labels_badges_anticheat_and_no_backends_import() -> None:
    for status in PrereqStatus:
        label, bg, fg = PREREQ_BADGE_STYLES[status]
        assert label
        assert bg.startswith("#")
        assert fg.startswith("#")

    all_ok = [PrereqResult(name="X", status=PrereqStatus.OK, detail="ok")]
    has_warn = [PrereqResult(name="X", status=PrereqStatus.WARN, detail="warn")]
    assert wizard_continue_button_label(all_ok) == "Concluir"
    assert wizard_continue_button_label(has_warn) == "Continuar mesmo assim"
    assert wizard_continue_button_label([]) == "Continuar mesmo assim"
    assert wizard_continue_button_label(None) == "Continuar mesmo assim"

    for keyword in ("Vanguard", "EAC", "BattlEye"):
        assert keyword in WIZARD_ANTICHEAT_NOTICE

    # Regra inviolável: ui/wizard.py NUNCA importa backends/*
    wizard_path = Path(__file__).resolve().parents[1] / "ui" / "wizard.py"
    tree = ast.parse(wizard_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("backends")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith("backends")


def test_first_run_wizard_tk_flow_never_blocks_and_calls_on_complete() -> None:
    import tkinter as tk

    import customtkinter as ctk

    try:
        root = ctk.CTk()
    except tk.TclError:
        pytest.skip("Display Tk indisponível neste ambiente.")

    root.withdraw()
    store = StateStore()
    store.set_config(HwPanelConfig())
    completed: list[bool] = []

    try:
        wizard = FirstRunWizard(
            root,
            store,
            on_complete=lambda: completed.append(True),
            probes=_make_all_ok_probes(),
            auto_start=True,
        )
        # Mesmo durante a checagem, o botão Continuar/Concluir está sempre habilitado
        assert wizard._continue_btn.cget("state") == "normal"

        deadline = time.monotonic() + 3.0
        while wizard._checking and time.monotonic() < deadline:
            root.update()
            time.sleep(0.02)
        root.update()

        assert len(wizard.results) == 6
        assert wizard._continue_btn.cget("text") == "Concluir"
        assert wizard._continue_btn.cget("state") == "normal"

        wizard._handle_complete()
        root.update()
        assert completed == [True]
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass
