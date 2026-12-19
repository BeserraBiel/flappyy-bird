"""CLI de teste e inspeção para o backend OSD do RTSS (RivaTuner Statistics Server)."""

from __future__ import annotations

import argparse
import atexit
import logging
import signal
import sys
import time
from pathlib import Path
from types import FrameType

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backends.osd_rtss import (  # noqa: E402
    DEFAULT_OSD_OWNER,
    RTSS_MAPPING_NAME,
    RtssOsdBackend,
    open_win32_rtss_mapping,
    parse_header,
    read_slot_owner,
    supports_extended_osd,
)
from core.models import BackendStatus  # noqa: E402


def _build_parser() -> argparse.ArgumentParser:
    """Constrói o parser de argumentos de linha de comando."""
    parser = argparse.ArgumentParser(
        description=(
            "Envia texto puro para o On-Screen Display (OSD) do RTSS via memória "
            "compartilhada e limpa o slot automaticamente ao encerrar."
        ),
    )
    parser.add_argument(
        "text",
        nargs="?",
        default="HwPanel OSD | CPU 55C | GPU 62C",
        help="Texto puro a exibir no OSD (default: 'HwPanel OSD | CPU 55C | GPU 62C').",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Duração em segundos antes de encerrar e limpar o slot (default: até Ctrl+C).",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=1.0,
        help="Intervalo entre atualizações em segundos (default: 1.0).",
    )
    parser.add_argument(
        "--owner",
        type=str,
        default=DEFAULT_OSD_OWNER,
        help=f"Identificador szOSDOwner do slot no RTSS (default: {DEFAULT_OSD_OWNER}).",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="Apenas inspeciona o cabeçalho e os owners dos slots de RTSSSharedMemoryV2.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Habilita logs detalhados (DEBUG).",
    )
    return parser


def _inspect_shared_memory() -> int:
    """Lê e imprime metadados do cabeçalho RTSSSharedMemoryV2 sem alterar nenhum slot."""
    try:
        mapping = open_win32_rtss_mapping(RTSS_MAPPING_NAME)
    except Exception as exc:  # noqa: BLE001
        print(f"[ERRO] Falha ao inspecionar '{RTSS_MAPPING_NAME}': {exc}")
        return 1

    if mapping is None:
        print(
            f"[DISCONNECTED] '{RTSS_MAPPING_NAME}' não encontrada. "
            "Verifique se o RivaTuner Statistics Server está aberto."
        )
        return 2

    try:
        header = parse_header(mapping.buffer)
        print(f"=== {RTSS_MAPPING_NAME} ===")
        print(f"dwSignature    : 0x{header.dwSignature:08X}")
        print(
            f"dwVersion      : 0x{header.dwVersion:08X} "
            f"(v{header.dwVersion >> 16}.{header.dwVersion & 0xFFFF})"
        )
        print(f"dwOSDEntrySize : {header.dwOSDEntrySize} bytes")
        print(f"dwOSDArrOffset : {header.dwOSDArrOffset} bytes")
        print(f"dwOSDArrSize   : {header.dwOSDArrSize} slots")
        print(f"dwOSDFrame     : {header.dwOSDFrame}")
        print(f"szOSDEx (4096B): {'sim' if supports_extended_osd(header) else 'não'}")
        print("--- Slots OSD ---")
        for slot_idx in range(int(header.dwOSDArrSize)):
            owner = read_slot_owner(mapping.buffer, header, slot_idx)
            label = f"'{owner}'" if owner else "<livre>"
            note = " (reservado Afterburner/RTSS)" if slot_idx == 0 else ""
            print(f"  Slot {slot_idx}: {label}{note}")
        return 0
    finally:
        mapping.close()


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada principal da CLI de teste do OSD."""
    args = _build_parser().parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    if args.inspect:
        return _inspect_shared_memory()

    if args.interval <= 0:
        print("[ERRO] --interval deve ser maior que zero.")
        return 1

    if args.duration is not None and args.duration < 0:
        print("[ERRO] --duration não pode ser negativo.")
        return 1

    backend = RtssOsdBackend(owner=args.owner)
    stop_requested = False

    def _request_stop(signum: int, _frame: FrameType | None) -> None:
        nonlocal stop_requested
        stop_requested = True
        print(f"\n[INFO] Sinal {signum} recebido; encerrando e limpando slot OSD...")

    atexit.register(backend.release)
    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _request_stop)

    start_mono = time.monotonic()
    try:
        backend.open()
        initial_health = backend.health()
        print(f"[{initial_health.status.value.upper()}] {initial_health.message}")
        print(
            f"[INFO] Enviando texto OSD a cada {args.interval:g}s "
            f"(owner='{args.owner}'). Pressione Ctrl+C para encerrar."
        )

        while not stop_requested:
            backend.update(args.text)
            current_health = backend.health()
            status_tag = current_health.status.value.upper()
            if current_health.status == BackendStatus.OK:
                print(f"[{status_tag}] {current_health.message} | Texto: {args.text!r}")
            else:
                print(f"[{status_tag}] {current_health.message}")

            if args.duration is not None:
                elapsed = time.monotonic() - start_mono
                remaining = args.duration - elapsed
                if remaining <= 0:
                    break
                sleep_step = min(args.interval, remaining)
            else:
                sleep_step = args.interval

            # Dorme em fatias curtas para responder rápido ao Ctrl+C no Windows
            deadline = time.monotonic() + sleep_step
            while not stop_requested and time.monotonic() < deadline:
                time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    except KeyboardInterrupt:
        print("\n[INFO] Interrompido via teclado (Ctrl+C).")
    finally:
        backend.release()
        final_health = backend.health()
        print(f"[CLEANUP] Slot liberado ({final_health.message})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
