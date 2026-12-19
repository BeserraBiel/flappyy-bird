"""CLI de diagnóstico e teste manual para o backend RGB (OpenRGB) do HwPanel."""

import argparse
import logging
import sys
import time
from collections.abc import Sequence
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backends.rgb_openrgb import (  # noqa: E402
    TARGET_DEVICE_TYPE_NAMES,
    OpenRgbBackend,
    temp_to_color,
)
from core.models import BackendHealth, BackendStatus  # noqa: E402


def parse_hex_color(value: str) -> tuple[int, int, int]:
    """Converte string hexadecimal ``RRGGBB`` ou ``#RRGGBB`` em tupla ``(r, g, b)``."""
    cleaned = value.strip().removeprefix("#")
    if len(cleaned) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in cleaned):
        raise argparse.ArgumentTypeError(
            f"Cor hexadecimal inválida {value!r}. Use RRGGBB ou #RRGGBB (ex.: ff0000)."
        )
    return (
        int(cleaned[0:2], 16),
        int(cleaned[2:4], 16),
        int(cleaned[4:6], 16),
    )


def _print_offline_diagnostic(host: str, port: int, health: BackendHealth) -> None:
    """Exibe diagnóstico amigável quando o servidor OpenRGB SDK não está acessível."""
    print(f"[DIAGNÓSTICO] Não foi possível comunicar com o OpenRGB SDK em {host}:{port}.")
    print(f"  Status : {health.status.value}")
    print(f"  Detalhe: {health.message}")
    print("  Como resolver:")
    print("    1. Abra o OpenRGB como Administrador no Windows.")
    print("    2. Confirme na aba 'Devices' que RAM (XPG D35) e GPU (RX 7600) foram detectadas.")
    print(
        f"    3. Inicie o SDK Server na porta {port} "
        f"(aba 'SDK Server' ou `OpenRGB.exe --server --server-port {port}`)."
    )
    print("    4. Consulte docs/RGB.md para detalhes sobre conflitos SMBus.")


def _cmd_list(host: str, port: int) -> int:
    """Executa ``--list`` exibindo dispositivos, tipos e modos disponíveis no OpenRGB."""
    backend = OpenRgbBackend(host=host, port=port, restore_on_close=False)
    try:
        backend.connect()
        health = backend.health()
        if health.status != BackendStatus.OK:
            _print_offline_diagnostic(host, port, health)
            return 1

        devices = backend.list_devices()
        health = backend.health()
        if health.status != BackendStatus.OK:
            _print_offline_diagnostic(host, port, health)
            return 1

        if not devices:
            print("OpenRGB conectado, mas nenhum dispositivo foi retornado.")
            return 0

        print(f"Dispositivos detectados pelo OpenRGB ({len(devices)}):")
        target_found = 0
        for idx, dev in enumerate(devices):
            dev_type = str(dev.get("type", "UNKNOWN"))
            is_target = dev_type.upper() in TARGET_DEVICE_TYPE_NAMES
            if is_target:
                target_found += 1
            scope_tag = "[ALVO HwPanel]" if is_target else "[IGNORADO]"
            active_mode = dev.get("active_mode") or "N/D"
            modes_str = ", ".join(dev.get("modes", [])) or "(nenhum modo listado)"
            print(f"  [{idx}] {dev.get('name')} | Tipo: {dev_type} {scope_tag}")
            print(f"      Modo ativo : {active_mode}")
            print(f"      Modos disp.: {modes_str}")

        if target_found == 0:
            print(
                "\n[AVISO] Nenhum dispositivo DRAM ou GPU encontrado. "
                "Execute o OpenRGB como Administrador (veja docs/RGB.md)."
            )
        return 0
    finally:
        backend.close()


def _cmd_color(host: str, port: int, rgb: tuple[int, int, int]) -> int:
    """Executa ``--color`` aplicando cor sólida apenas em DRAM e GPU."""
    r, g, b = rgb
    backend = OpenRgbBackend(host=host, port=port, restore_on_close=False)
    try:
        backend.connect()
        health = backend.health()
        if health.status != BackendStatus.OK:
            _print_offline_diagnostic(host, port, health)
            return 1

        backend.set_color(r, g, b)
        health = backend.health()
        if health.status == BackendStatus.DISCONNECTED:
            _print_offline_diagnostic(host, port, health)
            return 1
        if health.status == BackendStatus.ERROR:
            print(f"[ERRO PARCIAL] {health.message}")
            return 1

        print(f"[OK] Cor #{r:02X}{g:02X}{b:02X} ({r}, {g}, {b}) aplicada: {health.message}")
        return 0
    finally:
        backend.close()


def _cmd_off(host: str, port: int) -> int:
    """Executa ``--off`` apagando LEDs de DRAM e GPU."""
    backend = OpenRgbBackend(host=host, port=port, restore_on_close=False)
    try:
        backend.connect()
        health = backend.health()
        if health.status != BackendStatus.OK:
            _print_offline_diagnostic(host, port, health)
            return 1

        backend.set_off()
        health = backend.health()
        if health.status == BackendStatus.DISCONNECTED:
            _print_offline_diagnostic(host, port, health)
            return 1
        if health.status == BackendStatus.ERROR:
            print(f"[ERRO PARCIAL] {health.message}")
            return 1

        print(f"[OK] LEDs DRAM/GPU desligados: {health.message}")
        return 0
    finally:
        backend.close()


def _cmd_gradient_demo(host: str, port: int, step_delay: float) -> int:
    """Demonstra o gradiente ``temp_to_color`` de 40 °C a 85 °C no terminal e no hardware."""
    sample_temps = [40.0 + i * 5.0 for i in range(10)]  # 40.0 .. 85.0 °C
    print("Demonstração do gradiente térmico temp_to_color (40.0 °C → 85.0 °C):")
    for temp in sample_temps:
        r, g, b = temp_to_color(temp, t_min=40.0, t_max=85.0)
        print(f"  {temp:5.1f} °C  ->  RGB({r:3d}, {g:3d}, {b:3d})  #{r:02X}{g:02X}{b:02X}")

    backend = OpenRgbBackend(host=host, port=port, restore_on_close=True)
    try:
        backend.connect()
        health = backend.health()
        if health.status != BackendStatus.OK:
            print()
            _print_offline_diagnostic(host, port, health)
            return 1

        print("\nReproduzindo gradiente nos dispositivos DRAM e GPU...")
        for temp in sample_temps:
            r, g, b = temp_to_color(temp, t_min=40.0, t_max=85.0)
            backend.set_color(r, g, b)
            health = backend.health()
            if health.status == BackendStatus.DISCONNECTED:
                _print_offline_diagnostic(host, port, health)
                return 1
            if step_delay > 0:
                time.sleep(step_delay)

        print("[OK] Demonstração concluída. Restaurando modo original...")
        return 0
    except KeyboardInterrupt:
        print("\nDemonstração interrompida pelo usuário. Restaurando modo original...")
        return 130
    finally:
        backend.close()


def build_parser() -> argparse.ArgumentParser:
    """Constrói o parser de argumentos da CLI ``rgb_test.py``."""
    parser = argparse.ArgumentParser(
        description="Utilitário de diagnóstico e teste RGB (OpenRGB) do HwPanel."
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Endereço do servidor OpenRGB SDK (padrão: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=6742,
        help="Porta TCP do servidor OpenRGB SDK (padrão: 6742).",
    )
    parser.add_argument(
        "--step-delay",
        type=float,
        default=0.25,
        help="Intervalo em segundos entre passos de --gradient-demo (padrão: 0.25).",
    )

    actions = parser.add_mutually_exclusive_group()
    actions.add_argument(
        "--list",
        action="store_true",
        help="Lista dispositivos e modos detectados pelo servidor OpenRGB.",
    )
    actions.add_argument(
        "--color",
        type=parse_hex_color,
        metavar="HEX",
        help="Aplica cor hexadecimal RRGGBB ou #RRGGBB em DRAM e GPU (ex.: ff0000).",
    )
    actions.add_argument(
        "--off",
        action="store_true",
        help="Apaga os LEDs de DRAM e GPU (RGB 000000).",
    )
    actions.add_argument(
        "--gradient-demo",
        action="store_true",
        help="Demonstra o gradiente térmico temp_to_color de 40 °C a 85 °C.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada principal da CLI de teste RGB."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list:
        return _cmd_list(args.host, args.port)
    if args.color is not None:
        return _cmd_color(args.host, args.port, args.color)
    if args.off:
        return _cmd_off(args.host, args.port)
    if args.gradient_demo:
        return _cmd_gradient_demo(args.host, args.port, max(0.0, args.step_delay))

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
