"""Testes unitários do Agente G (empacotamento, OpenRgbLauncher, autostart e hooks)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.paths import get_bundle_root, load_packaging_module


class _FakeProcess:
    """Processo simulado para testar ``OpenRgbLauncher`` sem binário externo."""

    def __init__(
        self,
        *,
        exit_code: int | None = None,
        timeout_on_wait: bool = False,
    ) -> None:
        self._exit_code = exit_code
        self._timeout_on_wait = timeout_on_wait
        self.terminated = False
        self.killed = False
        self.wait_calls: list[float | None] = []

    def poll(self) -> int | None:
        return self._exit_code

    def terminate(self) -> None:
        self.terminated = True
        if not self._timeout_on_wait:
            self._exit_code = 0

    def kill(self) -> None:
        self.killed = True
        self._exit_code = -9

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls.append(timeout)
        if self._timeout_on_wait and not self.killed:
            raise subprocess.TimeoutExpired(cmd="OpenRGB.exe", timeout=timeout or 0.0)
        return self._exit_code if self._exit_code is not None else 0


def test_packaging_dir_has_no_init_and_pypi_packaging_is_not_shadowed() -> None:
    """Garante que ``packaging/__init__.py`` não existe e não sombreia o PyPI ``packaging``."""
    root = get_bundle_root()
    assert not (root / "packaging" / "__init__.py").exists()

    import packaging.version

    assert packaging.version.Version("1.2.3") > packaging.version.Version("1.0.0")


# ---------------------------------------------------------------------------
# OpenRgbLauncher
# ---------------------------------------------------------------------------


def test_openrgb_launcher_reuses_existing_listening_server() -> None:
    """Se a porta já estiver aberta, reaproveita sem iniciar novo processo."""
    mod = load_packaging_module("openrgb_launcher")
    popen_calls: list[Any] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProcess:
        popen_calls.append((cmd, kwargs))
        return _FakeProcess()

    launcher = mod.OpenRgbLauncher(
        host="127.0.0.1",
        port=6742,
        popen_fn=fake_popen,
        port_checker=lambda h, p, t: True,
    )

    assert launcher.ensure_running() is True
    assert launcher.started_by_us is False
    assert launcher.process is None
    assert popen_calls == []

    # Não deve tentar encerrar nada quando não foi iniciado por nós
    launcher.stop_if_started()
    assert launcher.started_by_us is False


def test_openrgb_launcher_find_executable_configured_and_windows_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Testa busca por caminho configurado e fallback para locais padrão do Windows."""
    mod = load_packaging_module("openrgb_launcher")

    custom_exe = tmp_path / "Custom" / "OpenRGB.exe"
    custom_exe.parent.mkdir(parents=True)
    custom_exe.write_bytes(b"MZ")

    launcher_cfg = mod.OpenRgbLauncher(executable_path=str(custom_exe))
    assert launcher_cfg.find_executable() == custom_exe

    # Caminho configurado inexistente cai para %ProgramFiles%\OpenRGB\OpenRGB.exe
    pf_dir = tmp_path / "ProgramFiles"
    pf_exe = pf_dir / "OpenRGB" / "OpenRGB.exe"
    pf_exe.parent.mkdir(parents=True)
    pf_exe.write_bytes(b"MZ")

    monkeypatch.setenv("ProgramFiles", str(pf_dir))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "Missing86"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "MissingLocal"))

    launcher_fallback = mod.OpenRgbLauncher(executable_path=str(tmp_path / "nao_existe.exe"))
    assert launcher_fallback.find_executable() == pf_exe


def test_openrgb_launcher_missing_executable_returns_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Quando o executável não existe, loga orientação e retorna False sem lançar exceção."""
    mod = load_packaging_module("openrgb_launcher")
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "EmptyPF"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "EmptyPF86"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "EmptyLocal"))

    launcher = mod.OpenRgbLauncher(
        executable_path=None,
        port_checker=lambda h, p, t: False,
    )
    assert launcher.find_executable() is None
    assert launcher.ensure_running() is False
    assert launcher.started_by_us is False


def test_openrgb_launcher_starts_waits_and_stops_only_own_process(tmp_path: Path) -> None:
    """Inicia sem shell=True, aguarda porta abrir e encerra somente a própria instância."""
    mod = load_packaging_module("openrgb_launcher")
    exe = tmp_path / "OpenRGB.exe"
    exe.write_bytes(b"MZ")

    fake_proc = _FakeProcess()
    captured: dict[str, Any] = {}
    checks = iter([False, False, True])

    def fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProcess:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return fake_proc

    launcher = mod.OpenRgbLauncher(
        executable_path=str(exe),
        host="127.0.0.1",
        port=6749,
        startup_timeout_s=2.0,
        poll_interval_s=0.01,
        popen_fn=fake_popen,
        port_checker=lambda h, p, t: next(checks, True),
    )

    assert launcher.ensure_running() is True
    assert launcher.started_by_us is True
    assert captured["cmd"] == [str(exe), "--server", "--server-port", "6749"]
    assert captured["kwargs"].get("shell", False) is False

    launcher.stop_if_started()
    assert fake_proc.terminated is True
    assert fake_proc.killed is False
    assert launcher.started_by_us is False
    assert launcher.process is None


def test_openrgb_launcher_timeout_cleans_up_process_with_kill_fallback(tmp_path: Path) -> None:
    """Em timeout sem abrir porta, encerra o processo (fallback kill) e retorna False."""
    mod = load_packaging_module("openrgb_launcher")
    exe = tmp_path / "OpenRGB.exe"
    exe.write_bytes(b"MZ")

    stubborn_proc = _FakeProcess(timeout_on_wait=True)

    launcher = mod.OpenRgbLauncher(
        executable_path=str(exe),
        startup_timeout_s=0.1,
        poll_interval_s=0.02,
        popen_fn=lambda cmd, **kwargs: stubborn_proc,
        port_checker=lambda h, p, t: False,
    )

    assert launcher.ensure_running() is False
    assert stubborn_proc.terminated is True
    assert stubborn_proc.killed is True
    assert launcher.started_by_us is False


def test_openrgb_launcher_premature_exit_returns_false(tmp_path: Path) -> None:
    """Se o processo encerrar antes de abrir a porta, retorna False imediatamente."""
    mod = load_packaging_module("openrgb_launcher")
    exe = tmp_path / "OpenRGB.exe"
    exe.write_bytes(b"MZ")

    crashed_proc = _FakeProcess(exit_code=1)

    launcher = mod.OpenRgbLauncher(
        executable_path=str(exe),
        startup_timeout_s=2.0,
        poll_interval_s=0.01,
        popen_fn=lambda cmd, **kwargs: crashed_proc,
        port_checker=lambda h, p, t: False,
    )

    assert launcher.ensure_running() is False
    assert launcher.started_by_us is False


# ---------------------------------------------------------------------------
# autostart.py
# ---------------------------------------------------------------------------


def test_autostart_build_args() -> None:
    """Verifica construção segura dos argumentos do schtasks.exe."""
    mod = load_packaging_module("autostart")
    assert mod.TASK_NAME == "HwPanel"

    exe = Path(r"C:\Program Files\HwPanel\HwPanel.exe")
    create_cmd = mod.build_create_task_args(exe)
    assert create_cmd == [
        "schtasks.exe",
        "/Create",
        "/TN",
        "HwPanel",
        "/TR",
        f'"{exe}"',
        "/SC",
        "ONLOGON",
        "/RL",
        "HIGHEST",
        "/F",
    ]

    create_with_args = mod.build_create_task_args(exe, "--minimized")
    assert create_with_args[5] == f'"{exe}" --minimized'

    assert mod.build_delete_task_args() == [
        "schtasks.exe",
        "/Delete",
        "/TN",
        "HwPanel",
        "/F",
    ]
    assert mod.build_query_task_args() == [
        "schtasks.exe",
        "/Query",
        "/TN",
        "HwPanel",
    ]


def test_autostart_enable_disable_query_with_mock_runner(tmp_path: Path) -> None:
    """Testa enable/disable/is_enabled com mock runner garantindo ausência de shell=True."""
    mod = load_packaging_module("autostart")
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def ok_runner(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append((cmd, kwargs))
        return SimpleNamespace(returncode=0, stdout="SUCCESS", stderr="")

    exe = tmp_path / "HwPanel.exe"
    ok, msg = mod.enable_autostart(exe, runner=ok_runner)
    assert ok is True
    assert "HwPanel" in msg
    assert calls[-1][0][0] == "schtasks.exe"
    assert "/Create" in calls[-1][0]
    assert calls[-1][1].get("shell", False) is False

    assert mod.is_autostart_enabled(runner=ok_runner) is True
    assert "/Query" in calls[-1][0]

    ok_del, msg_del = mod.disable_autostart(runner=ok_runner)
    assert ok_del is True
    assert "removida" in msg_del.lower()
    assert "/Delete" in calls[-1][0]

    def fail_runner(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(returncode=1, stdout="", stderr="Access is denied.")

    ok_fail, msg_fail = mod.enable_autostart(exe, runner=fail_runner)
    assert ok_fail is False
    assert "Access is denied." in msg_fail
    assert mod.is_autostart_enabled(runner=fail_runner) is False

    ok_del_fail, _ = mod.disable_autostart(runner=fail_runner)
    assert ok_del_fail is False


def test_autostart_handles_oserror() -> None:
    """Falhas de OSError ao chamar schtasks.exe retornam (False, msg) ou False sem crash."""
    mod = load_packaging_module("autostart")

    def broken_runner(cmd: list[str], **kwargs: Any) -> Any:
        raise FileNotFoundError("schtasks.exe não encontrado")

    ok, msg = mod.enable_autostart(runner=broken_runner)
    assert ok is False
    assert "schtasks.exe" in msg

    ok_del, _ = mod.disable_autostart(runner=broken_runner)
    assert ok_del is False
    assert mod.is_autostart_enabled(runner=broken_runner) is False


# ---------------------------------------------------------------------------
# Spec, Scripts e Hooks PyInstaller na .venv
# ---------------------------------------------------------------------------


def test_spec_syntax_and_required_directives() -> None:
    """Valida sintaxe Python do hwpanel.spec e diretivas obrigatórias."""
    spec_path = get_bundle_root() / "packaging" / "hwpanel.spec"
    content = spec_path.read_text(encoding="utf-8")

    compile(content, str(spec_path), "exec")

    assert "uac_admin=True" in content
    assert "exclude_binaries=True" in content
    assert "COLLECT(" in content
    assert "HWPANEL_BUILD_CONSOLE" in content
    assert 'collect_data_files("customtkinter")' in content
    assert 'collect_all("pythonnet")' in content
    assert 'collect_all("clr_loader")' in content
    assert "openrgb_launcher.py" in content
    assert "autostart.py" in content


def test_build_ps1_and_inno_setup_files_exist_with_expected_content() -> None:
    """Verifica presença e comandos essenciais de build.ps1 e hwpanel_setup.iss."""
    root = get_bundle_root()

    ps1 = (root / "packaging" / "build.ps1").read_text(encoding="utf-8")
    assert "DebugConsole" in ps1
    assert "Clean" in ps1
    assert "SHA256SUMS.txt" in ps1
    assert "Get-FileHash" in ps1
    assert "LibreHardwareMonitorLib.dll" in ps1

    iss = (root / "packaging" / "hwpanel_setup.iss").read_text(encoding="utf-8")
    assert "PrivilegesRequired=admin" in iss
    assert "{autopf}" in iss
    assert "[UninstallRun]" in iss
    assert "schtasks.exe" in iss
    assert "/Delete /TN" in iss


def test_pyinstaller_hooks_collect_real_artifacts_in_venv() -> None:
    """Confirma na .venv coleta real de customtkinter, pythonnet e clr_loader."""
    from PyInstaller.utils.hooks import collect_all, collect_data_files

    ctk_datas = collect_data_files("customtkinter")
    assert len(ctk_datas) > 0
    assert any(src.endswith(".json") for src, _ in ctk_datas)

    pnet_datas, pnet_bins, pnet_hidden = collect_all("pythonnet")
    assert len(pnet_datas) > 0
    assert any(src.endswith("Python.Runtime.dll") for src, _ in pnet_bins)
    assert "pythonnet" in pnet_hidden

    clr_datas, clr_bins, clr_hidden = collect_all("clr_loader")
    assert len(clr_datas) > 0
    assert any(src.endswith("ClrLoader.dll") for src, _ in clr_bins)
    assert "clr_loader" in clr_hidden
