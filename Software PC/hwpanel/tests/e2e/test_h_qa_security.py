"""Testes de QA, cenários de falha, auditoria de segurança leve e soak_monitor (Agente H)."""

from __future__ import annotations

import ast
import logging
import re
from pathlib import Path

import pytest

import app as hwpanel_app
from core.commands import (
    SetBackendEnabled,
    SetGradientRange,
    SetOpenRgbSettings,
    SetOsdEnabled,
    SetOsdMetrics,
    SetPollInterval,
    SetRgbColor,
    SetRgbMode,
    SetUiSettings,
)
from core.config import HwPanelConfig, load_user_config
from tests.e2e.soak_monitor import (
    LogTailer,
    SoakSample,
    count_log_events,
    format_summary,
    summarize_soak_samples,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


# ---------------------------------------------------------------------------
# 1. Cenários de falha: config corrompida e log em diretório somente-leitura
# ---------------------------------------------------------------------------


def test_load_user_config_corrupted_json_falls_back_safely(tmp_path: Path) -> None:
    """Config JSON corrompida cai para defaults seguros com aviso legível sem exceção."""
    corrupted = tmp_path / "config.json"
    corrupted.write_text("{json invalido: [1, 2, ", encoding="utf-8")

    cfg, warning = load_user_config(corrupted)

    assert cfg == HwPanelConfig()
    assert isinstance(warning, str)
    assert len(warning) > 10
    assert "corrompida" in warning.lower() or "inválida" in warning.lower()


def test_load_user_config_invalid_values_falls_back_safely(tmp_path: Path) -> None:
    """Config JSON sintaticamente válida mas semanticamente inválida cai para defaults."""
    invalid = tmp_path / "config.json"
    invalid.write_text('{"rgb_temp_min": 90, "rgb_temp_max": 40}', encoding="utf-8")

    cfg, warning = load_user_config(invalid)

    assert cfg == HwPanelConfig()
    assert warning is not None
    assert "rgb_temp_max" in warning


def test_configure_logging_readonly_or_oserror_does_not_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Erro OSError/PermissionError ao criar arquivo de log não derruba a aplicação."""

    def _raise_oserror() -> Path:
        raise PermissionError("Diretório de logs somente-leitura simulado")

    monkeypatch.setattr(hwpanel_app, "get_logs_dir", _raise_oserror)

    # Não deve levantar exceção
    hwpanel_app._configure_logging("INFO")

    root_logger = logging.getLogger()
    assert any(isinstance(h, logging.StreamHandler) for h in root_logger.handlers)


# ---------------------------------------------------------------------------
# 2. Rejeição defensiva de comandos inválidos em HwPanelOrchestrator
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "invalid_cmd",
    [
        # Faixa de gradiente invertida, igual, negativa, acima do teto ou não finita
        SetGradientRange(85.0, 40.0),
        SetGradientRange(50.0, 50.0),
        SetGradientRange(-1.0, 80.0),
        SetGradientRange(40.0, 121.0),
        SetGradientRange(float("nan"), 80.0),
        SetGradientRange(40.0, float("inf")),
        SetGradientRange(True, 80.0),  # type: ignore[arg-type]
        # Canais RGB fora de 0..255 ou booleano
        SetRgbColor(256, 0, 0),
        SetRgbColor(-1, 10, 20),
        SetRgbColor(0, 999, 0),
        SetRgbColor(0, 0, True),  # type: ignore[arg-type]
        # Modo RGB desconhecido
        SetRgbMode("rainbow_invalid"),
        SetRgbMode(""),
        # Intervalo negativo, zero, muito alto ou não finito
        SetPollInterval(0.0),
        SetPollInterval(-2.0),
        SetPollInterval(0.05),
        SetPollInterval(61.0),
        SetPollInterval(float("inf")),
        SetPollInterval(True),  # type: ignore[arg-type]
        # Métrica OSD desconhecida ou tipo errado
        SetOsdMetrics(("cpu_temp", "metrica_inexistente")),
        SetOsdMetrics("cpu_temp"),  # type: ignore[arg-type]
        # Backend desconhecido / tipos incorretos
        SetBackendEnabled("audio", True),
        SetBackendEnabled("rgb", "sim"),  # type: ignore[arg-type]
        SetOsdEnabled("yes"),  # type: ignore[arg-type]
        SetOpenRgbSettings(123, True),  # type: ignore[arg-type]
        SetUiSettings(False, "nao", False),  # type: ignore[arg-type]
        # Comandos arbitrários desconhecidos
        object(),
        "SetRgbMode(off)",
        {"command": "rm -rf"},
        None,
    ],
)
def test_orchestrator_apply_command_rejects_invalid_commands(invalid_cmd: object) -> None:
    """Comandos inválidos ou malformados são rejeitados sem alterar a config ativa."""
    initial_cfg = HwPanelConfig()
    orch = hwpanel_app.HwPanelOrchestrator(config=initial_cfg)

    accepted = orch.apply_command(invalid_cmd)

    assert accepted is False
    assert orch.config == initial_cfg
    assert orch.state_store.get_config() == initial_cfg


# ---------------------------------------------------------------------------
# 3. Auditoria estática de segurança (core/, backends/, app.py)
# ---------------------------------------------------------------------------


def _iter_audited_python_files() -> list[Path]:
    files: list[Path] = [PROJECT_ROOT / "app.py"]
    for subdir in ("core", "backends"):
        base = PROJECT_ROOT / subdir
        if base.is_dir():
            files.extend(sorted(base.rglob("*.py")))
    return [f for f in files if f.is_file()]


def test_security_audit_no_dangerous_calls_or_shell_true() -> None:
    """Garante ausência de eval/exec/os.system/os.popen e subprocess com shell=True."""
    audited_files = _iter_audited_python_files()
    assert audited_files, "Nenhum arquivo Python encontrado para auditoria."

    violations: list[str] = []
    for py_file in audited_files:
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        rel = py_file.relative_to(PROJECT_ROOT)

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue

            # eval(...) / exec(...)
            if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                violations.append(f"{rel}:{node.lineno} chamada proibida {node.func.id}()")

            # os.system(...) / os.popen(...)
            if (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "os"
                and node.func.attr in {"system", "popen"}
            ):
                violations.append(f"{rel}:{node.lineno} chamada proibida os.{node.func.attr}()")

            # Qualquer chamada com keyword shell=True
            for kw in node.keywords:
                if (
                    kw.arg == "shell"
                    and isinstance(kw.value, ast.Constant)
                    and kw.value.value is True
                ):
                    violations.append(f"{rel}:{node.lineno} uso proibido de shell=True")

    assert not violations, "Violações de segurança detectadas:\n" + "\n".join(violations)


def test_security_audit_no_credentials_or_tokens_in_logs() -> None:
    """Garante ausência de credenciais/tokens em literais de log em core/, backends/ e app.py."""
    secret_pattern = re.compile(
        r"(password|passwd|api_key|apikey|secret_key|access_token|bearer\s+[a-z0-9\-_.]+)",
        re.IGNORECASE,
    )
    log_methods = {"debug", "info", "warning", "error", "critical", "exception"}
    violations: list[str] = []

    for py_file in _iter_audited_python_files():
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        rel = py_file.relative_to(PROJECT_ROOT)

        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in log_methods
            ):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        if secret_pattern.search(arg.value):
                            violations.append(
                                f"{rel}:{node.lineno} padrão sensível em log: {arg.value!r}"
                            )

    assert not violations, "Possível vazamento de segredo em logs:\n" + "\n".join(violations)


# ---------------------------------------------------------------------------
# 4. Testes das funções puras de soak_monitor.py
# ---------------------------------------------------------------------------


def test_count_log_events_counts_errors_and_reconnects() -> None:
    """Conta corretamente erros, tracebacks e reconexões no log."""
    lines = [
        "2026-01-01 10:00:00 [INFO] hwpanel.app: Status HwPanel | saúde=[sensors=ok]",
        "2026-01-01 10:00:10 [WARNING] hwpanel.app: Falha ao conectar 'rgb'; retry em 1.00s.",
        "2026-01-01 10:00:12 [INFO] hwpanel.app: Backend 'rgb' reconectado com sucesso.",
        "2026-01-01 10:01:00 [ERROR] hwpanel.app: Falha ao salvar configuração: disco cheio",
        "Traceback (most recent call last):",
        "2026-01-01 10:02:00 [INFO] hwpanel.app: Backend 'osd' reconnected.",
    ]
    errors, reconnects = count_log_events(lines)
    assert errors == 2
    assert reconnects == 2


def test_summarize_soak_samples_pass_when_stable() -> None:
    """Retorna PASS quando RSS, Handles, erros e ciclo de vida estão dentro dos limites."""
    samples = [
        SoakSample(0.0, "2026-01-01T00:00:00Z", 100, True, 80.0, 250, 0, 0),
        SoakSample(60.0, "2026-01-01T00:01:00Z", 100, True, 84.5, 260, 0, 1),
        SoakSample(120.0, "2026-01-01T00:02:00Z", 100, True, 82.0, 255, 0, 1),
    ]
    summary = summarize_soak_samples(samples)

    assert summary.verdict == "PASS"
    assert summary.samples_count == 3
    assert summary.duration_s == pytest.approx(120.0)
    assert summary.initial_rss_mb == 80.0
    assert summary.final_rss_mb == 82.0
    assert summary.peak_rss_mb == 84.5
    assert summary.rss_delta_mb == pytest.approx(2.0)
    assert summary.initial_handles == 250
    assert summary.final_handles == 255
    assert summary.peak_handles == 260
    assert summary.handles_delta == 5
    assert summary.total_errors == 0
    assert summary.total_reconnects == 1
    assert summary.process_exited_early is False
    assert summary.reasons == ()

    rendered = format_summary(summary)
    assert "Veredito          : PASS" in rendered


def test_summarize_soak_samples_warn_on_leaks_errors_and_early_exit() -> None:
    """Retorna WARN listando motivos quando há vazamento de RSS/Handles, erros ou saída precoce."""
    samples = [
        SoakSample(0.0, "2026-01-01T00:00:00Z", 100, True, 80.0, 250, 0, 0),
        SoakSample(30.0, "2026-01-01T00:00:30Z", 100, False, 140.0, 420, 3, 2),
    ]
    summary = summarize_soak_samples(
        samples,
        max_rss_delta_mb=25.0,
        max_handles_delta=100,
        max_errors=0,
    )

    assert summary.verdict == "WARN"
    assert summary.process_exited_early is True
    assert len(summary.reasons) == 4


def test_summarize_soak_samples_empty_returns_warn() -> None:
    """Lista vazia de amostras retorna WARN de forma segura."""
    summary = summarize_soak_samples([])
    assert summary.verdict == "WARN"
    assert summary.samples_count == 0
    assert summary.reasons


def test_log_tailer_incremental_and_rotation(tmp_path: Path) -> None:
    """LogTailer lê apenas novas linhas e reinicia offset ao detectar rotação/truncamento."""
    log_file = tmp_path / "hwpanel.log"
    tailer = LogTailer(log_file)

    assert tailer.poll() == (0, 0)

    log_file.write_text("2026 [ERROR] falha 1\n", encoding="utf-8")
    assert tailer.poll() == (1, 0)
    # Sem novas linhas, contagem não duplica
    assert tailer.poll() == (1, 0)

    with log_file.open("a", encoding="utf-8") as fh:
        fh.write("2026 [INFO] Backend 'rgb' reconectado com sucesso.\n")
    assert tailer.poll() == (1, 1)

    # Simula rotação (arquivo menor que offset anterior)
    log_file.write_text("[ERROR] novo\n", encoding="utf-8")
    assert tailer.poll() == (2, 1)
