"""CLI diagnóstico para listar todos os hardwares, sub-hardwares e sensores do LHM."""

from __future__ import annotations

import argparse
import ctypes
import sys
import time
from collections.abc import Sequence
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backends.sensors_lhm import (  # noqa: E402
    DEFAULT_GPU_NAME_FILTER,
    DEFAULT_LIBS_DIR,
    DOTNET_RUNTIME_ENV_VAR,
    HardwareNodeDump,
    LhmSensorBackend,
    SensorRecord,
    map_sensor_records_to_snapshot,
)
from core.models import BackendStatus  # noqa: E402


def is_user_admin() -> bool:
    """Verifica se o processo atual está rodando com privilégios de Administrador."""
    try:
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return False
        return bool(windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _format_num(value: float | None) -> str:
    """Formata float de sensor ou None para exibição legível."""
    if value is None:
        return "None"
    return f"{value:.3f}"


def format_hardware_tree_dump(
    nodes: Sequence[HardwareNodeDump],
    gpu_filter: str = DEFAULT_GPU_NAME_FILTER,
) -> str:
    """Formata a árvore completa de hardwares, sub-hardwares e sensores em texto estruturado."""
    lines: list[str] = []
    flat_records: list[SensorRecord] = []

    lines.append("=" * 88)
    lines.append("HWPANEL - DUMP COMPLETO DE SENSORES (LibreHardwareMonitor)")
    lines.append("=" * 88)

    if not nodes:
        lines.append("(Nenhum nó de hardware retornado pelo LibreHardwareMonitor.)")
    else:
        for node in nodes:
            indent = "  " * node.depth
            kind = "Hardware" if node.depth == 0 else "SubHardware"
            parent_suffix = (
                f" [pai: {node.parent_hardware_name}]"
                if node.parent_hardware_name is not None
                else ""
            )
            lines.append(
                f"{indent}[{kind}] type={node.hardware_type} | "
                f"name={node.hardware_name!r}{parent_suffix}"
            )
            if not node.sensors:
                lines.append(f"{indent}  (sem sensores expostos neste nó)")
            for sensor in node.sensors:
                flat_records.append(sensor)
                lines.append(
                    f"{indent}  - [{sensor.sensor_type:<11}] {sensor.sensor_name:<30} | "
                    f"val={_format_num(sensor.value):>10} | "
                    f"min={_format_num(sensor.min_value):>10} | "
                    f"max={_format_num(sensor.max_value):>10}"
                )

    snapshot = map_sensor_records_to_snapshot(
        flat_records,
        ts=time.time(),
        gpu_name_filter=gpu_filter,
    )
    lines.append("-" * 88)
    lines.append(f"PRÉVIA DO SNAPSHOT MAPEADO (gpu_name_filter={gpu_filter!r}):")
    lines.append(f"  cpu_temp    (°C) : {_format_num(snapshot.cpu_temp)}")
    lines.append(f"  cpu_load    (%)  : {_format_num(snapshot.cpu_load)}")
    lines.append(f"  cpu_power   (W)  : {_format_num(snapshot.cpu_power)}")
    lines.append(f"  gpu_temp    (°C) : {_format_num(snapshot.gpu_temp)}")
    lines.append(f"  gpu_hotspot (°C) : {_format_num(snapshot.gpu_hotspot)}")
    lines.append(f"  gpu_load    (%)  : {_format_num(snapshot.gpu_load)}")
    lines.append(f"  gpu_clock   (MHz): {_format_num(snapshot.gpu_clock)}")
    lines.append(f"  gpu_power   (W)  : {_format_num(snapshot.gpu_power)}")
    lines.append(f"  ram_used_gb (GB) : {_format_num(snapshot.ram_used_gb)}")
    lines.append("=" * 88)
    return "\n".join(lines)


def _print_missing_dll_instructions(libs_dir: Path) -> None:
    """Exibe instruções claras para instalação das DLLs do LibreHardwareMonitor."""
    resolved = libs_dir.resolve()
    print("=" * 88)
    print("[ERRO] DLLs do LibreHardwareMonitor não encontradas!")
    print("=" * 88)
    print(f"Pasta esperada : {resolved}")
    print("Arquivos exigidos:")
    print(f"  1. {resolved / 'LibreHardwareMonitorLib.dll'}")
    print(f"  2. {resolved / 'HidSharp.dll'} (recomendado)")
    print("")
    print("Como resolver:")
    print("  1. Baixe a release oficial em:")
    print("     https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases")
    print("     (Build recomendada: .NET Framework 4.7.2 / net472 para pythonnet no Windows)")
    print(f"  2. Copie LibreHardwareMonitorLib.dll e HidSharp.dll para '{resolved}'.")
    print("  3. No PowerShell, desbloqueie os binários baixados da internet:")
    print(f'     Unblock-File "{resolved}\\*.dll"')
    print("  4. Abra um PowerShell COMO ADMINISTRADOR e execute novamente:")
    print("     .\\.venv\\Scripts\\python.exe tools\\dump_sensors.py")
    print("=" * 88)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Lista todos os hardwares, sub-hardwares e sensores do LibreHardwareMonitor."
    )
    parser.add_argument(
        "--libs-dir",
        type=Path,
        default=DEFAULT_LIBS_DIR,
        help=(
            "Caminho para a pasta contendo LibreHardwareMonitorLib.dll "
            f"(padrão: {DEFAULT_LIBS_DIR})"
        ),
    )
    parser.add_argument(
        "--runtime",
        type=str,
        default=None,
        help=(
            "Runtime .NET para pythonnet ('netfx' padrão p/ .NET 4.7.2, ou 'coreclr' p/ .NET 8+). "
            f"Também configurável via {DOTNET_RUNTIME_ENV_VAR}."
        ),
    )
    parser.add_argument(
        "--gpu-filter",
        type=str,
        default=DEFAULT_GPU_NAME_FILTER,
        help=(
            "Substring para filtrar GPU dedicada na prévia "
            f"(padrão: {DEFAULT_GPU_NAME_FILTER!r})."
        ),
    )
    parser.add_argument(
        "--core-only",
        action="store_true",
        help="Habilita apenas CPU, GPU e Memória (omite placa-mãe/armazenamento/controladores).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada do CLI dump_sensors.py."""
    args = _build_parser().parse_args(argv)
    libs_dir: Path = args.libs_dir

    if not is_user_admin():
        print("!" * 88)
        print("[AVISO] Este terminal NÃO está rodando como Administrador!")
        print("        Sem privilégios elevados, o driver de kernel do LibreHardwareMonitor")
        print("        não conseguirá ler sensores MSR/SMBus/SuperIO (ex.: temperatura Tctl/Tdie")
        print("        e potência Package do Ryzen 7 5700G podem aparecer vazios ou None).")
        print("        Abra o PowerShell como Administrador para obter o dump completo.")
        print("!" * 88)
        print("")

    lhm_dll = libs_dir / "LibreHardwareMonitorLib.dll"
    if not lhm_dll.is_file():
        _print_missing_dll_instructions(libs_dir)
        return 2

    backend = LhmSensorBackend(
        libs_dir=libs_dir,
        gpu_name_filter=args.gpu_filter,
        dotnet_runtime=args.runtime,
        enable_all_hardware=not args.core_only,
    )

    try:
        backend.open()
        health = backend.health()
        if health.status != BackendStatus.OK:
            print("=" * 88)
            print("[ERRO] Não foi possível inicializar o LibreHardwareMonitor.")
            print(f"Detalhe: {health.message}")
            print("")
            print("Dicas de diagnóstico:")
            print(f'  - Execute: Unblock-File "{libs_dir.resolve()}\\*.dll"')
            print("  - Se baixou a build .NET 8+ em vez de .NET 4.7.2, passe '--runtime coreclr'.")
            print("=" * 88)
            return 1

        nodes = backend.dump_hardware_tree()
        print(format_hardware_tree_dump(nodes, gpu_filter=args.gpu_filter))
        return 0
    except Exception as exc:
        print(f"[ERRO] Falha durante coleta de sensores: {exc}")
        return 1
    finally:
        backend.close()


if __name__ == "__main__":
    raise SystemExit(main())
