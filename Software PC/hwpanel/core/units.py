"""Funções puras de conversão e formatação de unidades de temperatura (°C / °F).

Limites internos (como gradientes térmicos e configurações de controle) são
sempre mantidos em graus Celsius (°C); a conversão ocorre exclusivamente para
exibição na GUI, no overlay compacto e no OSD do RTSS.
"""

from __future__ import annotations

import math

PLACEHOLDER = "—"
VALID_TEMP_UNITS: tuple[str, ...] = ("C", "F")


def _is_valid_number(value: float | int | None) -> bool:
    """Retorna True se ``value`` for numérico finito (exclui None, bool, NaN e Inf)."""
    if value is None or isinstance(value, bool):
        return False
    if not isinstance(value, int | float):
        return False
    return math.isfinite(float(value))


def normalize_temp_unit(unit: str | None) -> str:
    """Normaliza uma string de unidade para ``'C'`` ou ``'F'`` (fallback seguro: ``'C'``)."""
    if not isinstance(unit, str):
        return "C"
    cleaned = unit.strip().upper().lstrip("°")
    if cleaned in VALID_TEMP_UNITS:
        return cleaned
    return "C"


def c_to_f(c: float) -> float:
    """Converte temperatura de graus Celsius para graus Fahrenheit."""
    return float(c) * 9.0 / 5.0 + 32.0


def f_to_c(f: float) -> float:
    """Converte temperatura de graus Fahrenheit para graus Celsius."""
    return (float(f) - 32.0) * 5.0 / 9.0


def convert_threshold(value_c: float, unit: str = "C") -> float:
    """Converte um limiar térmico em °C para exibição na unidade escolhida.

    Os limites internos do HwPanel permanecem sempre em °C.
    """
    resolved = normalize_temp_unit(unit)
    val = float(value_c)
    if resolved == "F":
        return c_to_f(val)
    return val


def format_temp(
    value_c: float | None,
    unit: str = "C",
    *,
    decimals: int = 1,
    ascii_only: bool = False,
) -> str:
    """Formata temperatura em °C ou °F, retornando ``'—'`` para valores ausentes/inválidos.

    Quando ``ascii_only=True``, usa sufixo ASCII compacto (``'C'``/``'F'`` sem espaço),
    compatível com o renderizador de texto puro do OSD do RTSS.
    """
    if not _is_valid_number(value_c):
        return PLACEHOLDER

    resolved = normalize_temp_unit(unit)
    numeric = float(value_c)  # type: ignore[arg-type]
    display_val = c_to_f(numeric) if resolved == "F" else numeric

    if ascii_only:
        return f"{display_val:.{decimals}f}{resolved}"
    return f"{display_val:.{decimals}f} °{resolved}"


__all__ = [
    "PLACEHOLDER",
    "VALID_TEMP_UNITS",
    "c_to_f",
    "convert_threshold",
    "f_to_c",
    "format_temp",
    "normalize_temp_unit",
]
