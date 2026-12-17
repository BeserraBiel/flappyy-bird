"""Monitor de resistência (soak test) para o HwPanel via Win32 ctypes.

Amostra periodicamente memória RSS (Working Set em MB), contagem de Handles Win32
e eventos de erro/reconexão lidos incrementalmente do log rotacionado, gerando um
CSV detalhado e um resumo final de estabilidade (PASS/WARN).

Exemplo de uso (anexando a um PID já em execução):
    python tests/e2e/soak_monitor.py --pid 1234 --duration 7200 --interval 10 ^
        --log "%APPDATA%\\HwPanel\\logs\\hwpanel.log" --out soak_2h.csv

Exemplo de uso (iniciando o HwPanel automaticamente):
    python tests/e2e/soak_monitor.py --launch --duration 60 --interval 5 --out soak_60s.csv
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import logging
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger("hwpanel.soak_monitor")

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_VM_READ = 0x0010
STILL_ACTIVE = 259


class _ProcessMemoryCounters(ctypes.Structure):
    """Estrutura Win32 ``PROCESS_MEMORY_COUNTERS`` (psapi.h)."""

    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


@dataclass(frozen=True)
class SoakSample:
    """Uma amostra pontual do monitor de resistência."""

    elapsed_s: float
    timestamp_iso: str
    pid: int
    alive: bool
    rss_mb: float | None
    handles: int | None
    log_errors_total: int
    log_reconnects_total: int


@dataclass(frozen=True)
class SoakSummary:
    """Resumo agregado de estabilidade de uma execução de soak test."""

    samples_count: int
    duration_s: float
    initial_rss_mb: float | None
    final_rss_mb: float | None
    peak_rss_mb: float | None
    rss_delta_mb: float | None
    initial_handles: int | None
    final_handles: int | None
    peak_handles: int | None
    handles_delta: int | None
    total_errors: int
    total_reconnects: int
    process_exited_early: bool
    verdict: str
    reasons: tuple[str, ...]


def count_log_events(lines: Iterable[str]) -> tuple[int, int]:
    """Conta ocorrências de erros e reconexões em linhas de log do HwPanel.

    Retorna ``(errors, reconnects)``.
    """
    errors = 0
    reconnects = 0
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        lower = line.lower()
        if (
            "[error]" in lower
            or "[critical]" in lower
            or "traceback (most recent call last)" in lower
        ):
            errors += 1
        if "reconectado" in lower or "reconnected" in lower:
            reconnects += 1
    return errors, reconnects


def summarize_soak_samples(
    samples: Sequence[SoakSample],
    *,
    max_rss_delta_mb: float = 25.0,
    max_handles_delta: int = 100,
    max_errors: int = 0,
) -> SoakSummary:
    """Agrega amostras de soak test e calcula o veredito determinístico ``PASS``/``WARN``."""
    if not samples:
        return SoakSummary(
            samples_count=0,
            duration_s=0.0,
            initial_rss_mb=None,
            final_rss_mb=None,
            peak_rss_mb=None,
            rss_delta_mb=None,
            initial_handles=None,
            final_handles=None,
            peak_handles=None,
            handles_delta=None,
            total_errors=0,
            total_reconnects=0,
            process_exited_early=True,
            verdict="WARN",
            reasons=("Nenhuma amostra coletada.",),
        )

    duration_s = max(0.0, float(samples[-1].elapsed_s - samples[0].elapsed_s))
    rss_values = [s.rss_mb for s in samples if s.rss_mb is not None]
    handle_values = [s.handles for s in samples if s.handles is not None]

    initial_rss = rss_values[0] if rss_values else None
    final_rss = rss_values[-1] if rss_values else None
    peak_rss = max(rss_values) if rss_values else None
    rss_delta = (
        round(final_rss - initial_rss, 3)
        if initial_rss is not None and final_rss is not None
        else None
    )

    initial_handles = handle_values[0] if handle_values else None
    final_handles = handle_values[-1] if handle_values else None
    peak_handles = max(handle_values) if handle_values else None
    handles_delta = (
        int(final_handles - initial_handles)
        if initial_handles is not None and final_handles is not None
        else None
    )

    total_errors = int(samples[-1].log_errors_total)
    total_reconnects = int(samples[-1].log_reconnects_total)
    exited_early = any(not s.alive for s in samples)

    reasons: list[str] = []
    if exited_early:
        reasons.append("Processo monitorado encerrou antes do término da janela de soak.")
    if rss_delta is None:
        reasons.append("Não foi possível coletar memória RSS do processo.")
    elif rss_delta > max_rss_delta_mb:
        reasons.append(
            f"Crescimento de RSS ({rss_delta:+.2f} MB) excedeu limite ({max_rss_delta_mb:.2f} MB)."
        )
    if handles_delta is None:
        reasons.append("Não foi possível coletar contagem de Handles Win32 do processo.")
    elif handles_delta > max_handles_delta:
        reasons.append(
            f"Crescimento de Handles ({handles_delta:+d}) excedeu limite ({max_handles_delta})."
        )
    if total_errors > max_errors:
        reasons.append(
            f"Total de erros no log ({total_errors}) excedeu limite permitido ({max_errors})."
        )

    verdict = "PASS" if not reasons else "WARN"
    return SoakSummary(
        samples_count=len(samples),
        duration_s=duration_s,
        initial_rss_mb=initial_rss,
        final_rss_mb=final_rss,
        peak_rss_mb=peak_rss,
        rss_delta_mb=rss_delta,
        initial_handles=initial_handles,
        final_handles=final_handles,
        peak_handles=peak_handles,
        handles_delta=handles_delta,
        total_errors=total_errors,
        total_reconnects=total_reconnects,
        process_exited_early=exited_early,
        verdict=verdict,
        reasons=tuple(reasons),
    )


class LogTailer:
    """Leitor incremental de arquivo de log com tolerância a rotação e arquivo ausente."""

    def __init__(self, log_path: Path | None) -> None:
        self._path = log_path
        self._offset = 0
        self.total_errors = 0
        self.total_reconnects = 0

    def poll(self) -> tuple[int, int]:
        """Lê apenas bytes novos desde a última chamada e retorna totais acumulados."""
        if self._path is None or not self._path.is_file():
            return self.total_errors, self.total_reconnects
        try:
            size = self._path.stat().st_size
            if size < self._offset:
                # Arquivo rotacionado ou truncado
                self._offset = 0
            if size == self._offset:
                return self.total_errors, self.total_reconnects
            with self._path.open("r", encoding="utf-8", errors="replace") as fh:
                fh.seek(self._offset)
                new_lines = fh.readlines()
                self._offset = fh.tell()
            err_inc, rec_inc = count_log_events(new_lines)
            self.total_errors += err_inc
            self.total_reconnects += rec_inc
        except OSError as exc:
            logger.debug("Falha ao ler log '%s': %s", self._path, exc)
        return self.total_errors, self.total_reconnects


def _open_process_handle(pid: int) -> int | None:
    """Abre handle Win32 somente-leitura para consulta de memória e handles."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    open_proc = windll.kernel32.OpenProcess
    open_proc.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    open_proc.restype = ctypes.c_void_p

    access = PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ
    handle = open_proc(access, 0, int(pid))
    if not handle:
        # Fallback apenas com PROCESS_QUERY_LIMITED_INFORMATION
        handle = open_proc(PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
    return int(handle) if handle else None


def _close_handle(handle: int) -> None:
    """Fecha handle Win32 com segurança."""
    windll = getattr(ctypes, "windll", None)
    if windll is None or not handle:
        return
    close_fn = windll.kernel32.CloseHandle
    close_fn.argtypes = [ctypes.c_void_p]
    close_fn.restype = ctypes.c_int
    close_fn(ctypes.c_void_p(handle))


def query_process_metrics(pid: int) -> tuple[bool, float | None, int | None]:
    """Consulta ``(alive, rss_mb, handle_count)`` de ``pid`` via Win32 ``ctypes``."""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return False, None, None

    handle = _open_process_handle(pid)
    if handle is None:
        return False, None, None

    try:
        # 1. Verifica se o processo ainda está ativo
        exit_code = ctypes.c_ulong(0)
        get_exit = windll.kernel32.GetExitCodeProcess
        get_exit.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        get_exit.restype = ctypes.c_int
        alive = bool(get_exit(ctypes.c_void_p(handle), ctypes.byref(exit_code))) and (
            exit_code.value == STILL_ACTIVE
        )

        # 2. Memória RSS (WorkingSetSize em MB)
        rss_mb: float | None = None
        get_mem = getattr(windll.kernel32, "K32GetProcessMemoryInfo", None)
        if get_mem is None:
            get_mem = windll.psapi.GetProcessMemoryInfo
        get_mem.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_ProcessMemoryCounters),
            ctypes.c_ulong,
        ]
        get_mem.restype = ctypes.c_int
        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
        if get_mem(ctypes.c_void_p(handle), ctypes.byref(counters), counters.cb):
            rss_mb = round(counters.WorkingSetSize / (1024.0 * 1024.0), 3)

        # 3. Contagem de Handles Win32
        handles: int | None = None
        handle_count = ctypes.c_ulong(0)
        get_handles = windll.kernel32.GetProcessHandleCount
        get_handles.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        get_handles.restype = ctypes.c_int
        if get_handles(ctypes.c_void_p(handle), ctypes.byref(handle_count)):
            handles = int(handle_count.value)

        return alive, rss_mb, handles
    except Exception as exc:
        logger.debug("Erro ao consultar métricas Win32 do PID %d: %s", pid, exc)
        return False, None, None
    finally:
        _close_handle(handle)


def write_samples_csv(samples: Sequence[SoakSample], out_path: Path) -> None:
    """Grava amostras coletadas em arquivo CSV UTF-8."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "elapsed_s",
        "timestamp_iso",
        "pid",
        "alive",
        "rss_mb",
        "handles",
        "log_errors_total",
        "log_reconnects_total",
    ]
    with out_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for sample in samples:
            writer.writerow(asdict(sample))


def format_summary(summary: SoakSummary) -> str:
    """Formata o resumo final do soak test para exibição no console."""

    def _fmt_float(val: float | None, signed: bool = False) -> str:
        if val is None:
            return "N/A"
        return f"{val:+.2f} MB" if signed else f"{val:.2f} MB"

    def _fmt_int(val: int | None, signed: bool = False) -> str:
        if val is None:
            return "N/A"
        return f"{val:+d}" if signed else f"{val}"

    lines = [
        "=== RESUMO SOAK TEST HWPANEL ===",
        f"Veredito          : {summary.verdict}",
        f"Amostras          : {summary.samples_count}",
        f"Duração efetiva   : {summary.duration_s:.1f}s",
        f"RSS inicial       : {_fmt_float(summary.initial_rss_mb)}",
        f"RSS final         : {_fmt_float(summary.final_rss_mb)}",
        f"RSS pico          : {_fmt_float(summary.peak_rss_mb)}",
        f"RSS delta         : {_fmt_float(summary.rss_delta_mb, signed=True)}",
        f"Handles inicial   : {_fmt_int(summary.initial_handles)}",
        f"Handles final     : {_fmt_int(summary.final_handles)}",
        f"Handles pico      : {_fmt_int(summary.peak_handles)}",
        f"Handles delta     : {_fmt_int(summary.handles_delta, signed=True)}",
        f"Erros no log      : {summary.total_errors}",
        f"Reconexões no log : {summary.total_reconnects}",
    ]
    if summary.reasons:
        lines.append("Observações:")
        for reason in summary.reasons:
            lines.append(f"  - {reason}")
    return "\n".join(lines)


def _default_log_path() -> Path:
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        return Path(appdata) / "HwPanel" / "logs" / "hwpanel.log"
    return Path.home() / "AppData" / "Roaming" / "HwPanel" / "logs" / "hwpanel.log"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Analisa argumentos CLI do monitor de soak."""
    parser = argparse.ArgumentParser(
        prog="soak_monitor",
        description=(
            "Monitora memória RSS, Handles Win32 e logs do HwPanel em teste de resistência."
        ),
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--pid", type=int, help="PID do processo HwPanel já em execução.")
    target.add_argument(
        "--launch",
        action="store_true",
        help="Inicia o HwPanel automaticamente e encerra ao final da janela de soak.",
    )
    parser.add_argument(
        "--exe",
        type=str,
        default=None,
        help="Caminho para HwPanel.exe no modo --launch (padrão: app.py via sys.executable).",
    )
    parser.add_argument(
        "--launch-args",
        type=str,
        default="",
        help='Argumentos extras para o processo no modo --launch (ex.: "--headless --use-fakes").',
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=7200.0,
        help="Duração total da monitoração em segundos (padrão: 7200 = 2 horas).",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=10.0,
        help="Intervalo entre amostras em segundos (padrão: 10).",
    )
    parser.add_argument(
        "--log",
        type=str,
        default=str(_default_log_path()),
        help="Caminho do arquivo de log do HwPanel.",
    )
    parser.add_argument(
        "--out",
        type=str,
        default="soak_2h.csv",
        help="Caminho do CSV de saída (padrão: soak_2h.csv).",
    )
    parser.add_argument(
        "--max-rss-delta-mb",
        type=float,
        default=25.0,
        help="Delta máximo de RSS (MB) para veredito PASS (padrão: 25.0).",
    )
    parser.add_argument(
        "--max-handles-delta",
        type=int,
        default=100,
        help="Delta máximo de Handles Win32 para veredito PASS (padrão: 100).",
    )
    parser.add_argument(
        "--max-errors",
        type=int,
        default=0,
        help="Total máximo de erros no log para veredito PASS (padrão: 0).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada CLI do ``soak_monitor.py``."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    args = parse_args(argv)
    if args.duration <= 0 or args.interval <= 0:
        logger.error("--duration e --interval devem ser maiores que zero.")
        return 2

    launched_proc: subprocess.Popen[bytes] | None = None
    if args.launch:
        extra_args = shlex.split(args.launch_args, posix=False) if args.launch_args else []
        if args.exe:
            cmd = [args.exe, *extra_args]
        else:
            project_root = Path(__file__).resolve().parent.parent.parent
            cmd = [sys.executable, str(project_root / "app.py"), *extra_args]
        logger.info("Iniciando processo alvo: %s", cmd)
        launched_proc = subprocess.Popen(cmd)
        pid = launched_proc.pid
        time.sleep(min(1.0, args.interval))
    else:
        pid = int(args.pid)

    log_path = Path(os.path.expandvars(args.log)) if args.log else None
    out_path = Path(os.path.expandvars(args.out))
    tailer = LogTailer(log_path)
    samples: list[SoakSample] = []

    start_mono = time.monotonic()
    deadline = start_mono + args.duration

    logger.info(
        "Monitorando PID=%d por %.1fs (intervalo=%.1fs, log=%s, csv=%s)",
        pid,
        args.duration,
        args.interval,
        log_path,
        out_path,
    )

    try:
        while True:
            now_mono = time.monotonic()
            elapsed = round(now_mono - start_mono, 2)
            alive, rss_mb, handles = query_process_metrics(pid)
            errors_total, reconnects_total = tailer.poll()
            sample = SoakSample(
                elapsed_s=elapsed,
                timestamp_iso=datetime.now(UTC).isoformat(),
                pid=pid,
                alive=alive,
                rss_mb=rss_mb,
                handles=handles,
                log_errors_total=errors_total,
                log_reconnects_total=reconnects_total,
            )
            samples.append(sample)
            logger.info(
                "t=%.1fs | alive=%s | RSS=%s MB | handles=%s | erros=%d | reconexões=%d",
                sample.elapsed_s,
                sample.alive,
                f"{sample.rss_mb:.2f}" if sample.rss_mb is not None else "N/A",
                sample.handles if sample.handles is not None else "N/A",
                sample.log_errors_total,
                sample.log_reconnects_total,
            )
            if not alive or now_mono >= deadline:
                break
            sleep_s = min(args.interval, max(0.0, deadline - time.monotonic()))
            if sleep_s > 0:
                time.sleep(sleep_s)
    except KeyboardInterrupt:
        logger.info("Monitoramento interrompido pelo usuário (Ctrl+C).")
    finally:
        if launched_proc is not None and launched_proc.poll() is None:
            logger.info("Encerrando processo iniciado (PID=%d)...", launched_proc.pid)
            launched_proc.terminate()
            try:
                launched_proc.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                launched_proc.kill()

    write_samples_csv(samples, out_path)
    summary = summarize_soak_samples(
        samples,
        max_rss_delta_mb=args.max_rss_delta_mb,
        max_handles_delta=args.max_handles_delta,
        max_errors=args.max_errors,
    )
    sys.stdout.write("\n" + format_summary(summary) + "\n")
    return 0 if summary.verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
