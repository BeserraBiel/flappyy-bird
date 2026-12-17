"""Paleta unificada claro/escuro, tipografia, unidades e buffer histórico da GUI do HwPanel."""

from __future__ import annotations

import logging
import math
import sys
from collections import deque
from dataclasses import dataclass
from datetime import datetime

from core.models import BackendStatus, Snapshot
from core.units import PLACEHOLDER as _UNITS_PLACEHOLDER
from core.units import format_temp as _core_format_temp
from core.units import normalize_temp_unit

logger = logging.getLogger(__name__)

VALID_THEME_MODES: tuple[str, ...] = ("system", "light", "dark")

# ---------------------------------------------------------------------------
# Paleta unificada (Dark e Light possuem exatamente o mesmo conjunto de chaves)
# ---------------------------------------------------------------------------
PALETTES: dict[str, dict[str, str]] = {
    "dark": {
        "bg_root": "#0F172A",
        "bg_sidebar": "#111827",
        "bg_surface": "#1E293B",
        "bg_card": "#1E293B",
        "bg_card_alt": "#263349",
        "bg_input": "#0F172A",
        "border": "#334155",
        "text_primary": "#F8FAFC",
        "text_secondary": "#CBD5E1",
        "text_muted": "#94A3B8",
        "accent": "#38BDF8",
        "accent_hover": "#0EA5E9",
        "nav_active": "#1D4ED8",
        "nav_hover": "#1E293B",
        "progress_track": "#334155",
        # Curvas do gráfico de histórico (Canvas)
        "chart_bg": "#0B1220",
        "chart_grid": "#1E293B",
        "chart_axis": "#64748B",
        "chart_cpu": "#38BDF8",
        "chart_gpu": "#F97316",
        # Banners e alertas
        "banner_warn_bg": "#422006",
        "banner_warn_border": "#D97706",
        "banner_warn_text": "#FDE68A",
        "banner_danger_bg": "#450A0A",
        "banner_danger_border": "#DC2626",
        "banner_danger_text": "#FECACA",
        "banner_ok_bg": "#052E16",
        "banner_ok_border": "#16A34A",
        "banner_ok_text": "#BBF7D0",
        # Estados de backend (OK / STARTING / DISCONNECTED / ERROR)
        "status_ok": "#22C55E",
        "status_starting": "#3B82F6",
        "status_disconnected": "#EAB308",
        "status_error": "#EF4444",
    },
    "light": {
        "bg_root": "#F1F5F9",
        "bg_sidebar": "#E2E8F0",
        "bg_surface": "#FFFFFF",
        "bg_card": "#FFFFFF",
        "bg_card_alt": "#F8FAFC",
        "bg_input": "#FFFFFF",
        "border": "#CBD5E1",
        "text_primary": "#0F172A",
        "text_secondary": "#334155",
        "text_muted": "#64748B",
        "accent": "#0284C7",
        "accent_hover": "#0369A1",
        "nav_active": "#2563EB",
        "nav_hover": "#CBD5E1",
        "progress_track": "#E2E8F0",
        # Curvas do gráfico de histórico (Canvas)
        "chart_bg": "#F8FAFC",
        "chart_grid": "#E2E8F0",
        "chart_axis": "#475569",
        "chart_cpu": "#0284C7",
        "chart_gpu": "#EA580C",
        # Banners e alertas
        "banner_warn_bg": "#FEF3C7",
        "banner_warn_border": "#D97706",
        "banner_warn_text": "#92400E",
        "banner_danger_bg": "#FEE2E2",
        "banner_danger_border": "#DC2626",
        "banner_danger_text": "#991B1B",
        "banner_ok_bg": "#DCFCE7",
        "banner_ok_border": "#16A34A",
        "banner_ok_text": "#166534",
        # Estados de backend (OK / STARTING / DISCONNECTED / ERROR)
        "status_ok": "#16A34A",
        "status_starting": "#2563EB",
        "status_disconnected": "#CA8A04",
        "status_error": "#DC2626",
    },
}

# Dicionário mutável mantido por compatibilidade com módulos da Fase 6;
# atualizado in-place por apply_theme().
COLORS: dict[str, str] = dict(PALETTES["dark"])

STATUS_COLORS: dict[BackendStatus, str] = {
    BackendStatus.OK: PALETTES["dark"]["status_ok"],
    BackendStatus.STARTING: PALETTES["dark"]["status_starting"],
    BackendStatus.DISCONNECTED: PALETTES["dark"]["status_disconnected"],
    BackendStatus.ERROR: PALETTES["dark"]["status_error"],
}

STATUS_LABELS: dict[BackendStatus, str] = {
    BackendStatus.OK: "OK",
    BackendStatus.STARTING: "Iniciando",
    BackendStatus.DISCONNECTED: "Desconectado",
    BackendStatus.ERROR: "Erro",
}

# Estado global ativo de tema e unidade de temperatura
_ACTIVE_THEME_MODE: str = "dark"
_ACTIVE_THEME_RESOLVED: str = "dark"
_ACTIVE_UNIT: str = "C"

# ---------------------------------------------------------------------------
# Tipografia (tuplas compatíveis com CustomTkinter CTkFont)
# ---------------------------------------------------------------------------
FONTS: dict[str, tuple[str, int, str]] = {
    "app_title": ("Segoe UI", 20, "bold"),
    "page_title": ("Segoe UI", 22, "bold"),
    "section_title": ("Segoe UI", 15, "bold"),
    "card_title": ("Segoe UI", 14, "bold"),
    "metric_value": ("Segoe UI", 20, "bold"),
    "metric_sub": ("Segoe UI", 13, "normal"),
    "body": ("Segoe UI", 13, "normal"),
    "body_bold": ("Segoe UI", 13, "bold"),
    "small": ("Segoe UI", 11, "normal"),
    "badge": ("Segoe UI", 12, "bold"),
    "mono": ("Consolas", 12, "normal"),
    "compact_label": ("Segoe UI", 12, "bold"),
    "compact_value": ("Segoe UI", 22, "bold"),
}

PLACEHOLDER = _UNITS_PLACEHOLDER


# ---------------------------------------------------------------------------
# Detecção, resolução e aplicação de tema / unidade
# ---------------------------------------------------------------------------
def _detect_system_theme() -> str:
    """Detecta o tema do Windows via Registro ou CustomTkinter, com fallback ``'dark'``."""
    if sys.platform == "win32":
        try:
            import winreg

            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return "light" if int(value) == 1 else "dark"
        except Exception:
            pass

    try:
        import customtkinter as ctk

        ctk_mode = str(ctk.get_appearance_mode()).strip().lower()
        if ctk_mode in ("light", "dark"):
            return ctk_mode
    except Exception:
        pass

    return "dark"


def normalize_theme_mode(mode: str | None) -> str:
    """Normaliza ``mode`` para ``'system' | 'light' | 'dark'`` (fallback ``'system'``)."""
    if not isinstance(mode, str):
        return "system"
    cleaned = mode.strip().lower()
    if cleaned in VALID_THEME_MODES:
        return cleaned
    return "system"


def resolve_theme_mode(mode: str | None = None) -> str:
    """Resolve ``'system' | 'light' | 'dark'`` para ``'light'`` ou ``'dark'``."""
    if mode is None:
        return _ACTIVE_THEME_RESOLVED
    normalized = normalize_theme_mode(mode)
    if normalized == "system":
        return _detect_system_theme()
    return normalized


def get_active_theme_mode() -> str:
    """Retorna o modo configurado (``'system'``, ``'light'`` ou ``'dark'``)."""
    return _ACTIVE_THEME_MODE


def get_palette(mode: str | None = None) -> dict[str, str]:
    """Retorna cópia da paleta de cores para o modo informado (ou ativo)."""
    resolved = resolve_theme_mode(mode)
    return dict(PALETTES[resolved])


def apply_theme(mode: str) -> str:
    """Aplica o tema no CustomTkinter e atualiza ``COLORS`` e ``STATUS_COLORS`` in-place.

    Retorna o tema efetivamente resolvido (``'light'`` ou ``'dark'``).
    """
    global _ACTIVE_THEME_MODE, _ACTIVE_THEME_RESOLVED

    normalized = normalize_theme_mode(mode)
    if isinstance(mode, str) and mode.strip().lower() not in VALID_THEME_MODES:
        logger.warning("Modo de tema inválido (%r); usando 'system'.", mode)

    ctk_map = {"system": "System", "light": "Light", "dark": "Dark"}
    try:
        import customtkinter as ctk

        ctk.set_appearance_mode(ctk_map[normalized])
    except Exception as exc:
        logger.debug("Não foi possível aplicar appearance_mode no CustomTkinter: %s", exc)

    resolved = resolve_theme_mode(normalized)
    _ACTIVE_THEME_MODE = normalized
    _ACTIVE_THEME_RESOLVED = resolved

    palette = PALETTES[resolved]
    COLORS.update(palette)
    STATUS_COLORS[BackendStatus.OK] = palette["status_ok"]
    STATUS_COLORS[BackendStatus.STARTING] = palette["status_starting"]
    STATUS_COLORS[BackendStatus.DISCONNECTED] = palette["status_disconnected"]
    STATUS_COLORS[BackendStatus.ERROR] = palette["status_error"]

    return resolved


def get_active_unit() -> str:
    """Retorna a unidade de temperatura ativa na GUI (``'C'`` ou ``'F'``)."""
    return _ACTIVE_UNIT


def apply_unit(unit: str) -> str:
    """Atualiza a unidade de temperatura padrão usada por ``ui.theme.format_temp``."""
    global _ACTIVE_UNIT
    normalized = normalize_temp_unit(unit)
    _ACTIVE_UNIT = normalized
    return normalized


# ---------------------------------------------------------------------------
# Helpers puros de formatação e status (100% testáveis sem display)
# ---------------------------------------------------------------------------
def _is_valid_number(value: float | int | None) -> bool:
    """Retorna True se ``value`` for numérico finito (exclui None, bool, NaN e Inf)."""
    if value is None or isinstance(value, bool):
        return False
    if not isinstance(value, int | float):
        return False
    return math.isfinite(float(value))


def format_temp(
    value_c: float | None,
    unit: str | None = None,
    *,
    decimals: int = 1,
    ascii_only: bool = False,
) -> str:
    """Formata temperatura delegando para ``core.units.format_temp``.

    Quando ``unit`` é ``None``, usa a unidade ativa definida por ``apply_unit``
    (padrão ``'C'``), preservando compatibilidade com chamadas legadas como
    ``format_temp(62.34)`` e ``format_temp(75.0, decimals=0)``.
    """
    resolved_unit = _ACTIVE_UNIT if unit is None else unit
    return _core_format_temp(value_c, resolved_unit, decimals=decimals, ascii_only=ascii_only)


def format_percent(value: float | None, decimals: int = 0) -> str:
    """Formata percentual ou retorna ``'—'`` quando ausente/inválido."""
    if not _is_valid_number(value):
        return PLACEHOLDER
    return f"{float(value):.{decimals}f}%"


def format_watts(value: float | None, decimals: int = 1) -> str:
    """Formata potência em Watts ou retorna ``'—'`` quando ausente/inválida."""
    if not _is_valid_number(value):
        return PLACEHOLDER
    return f"{float(value):.{decimals}f} W"


def format_mhz(value: float | None, decimals: int = 0) -> str:
    """Formata frequência em MHz ou retorna ``'—'`` quando ausente/inválida."""
    if not _is_valid_number(value):
        return PLACEHOLDER
    return f"{float(value):.{decimals}f} MHz"


def format_gb(value: float | None, decimals: int = 1) -> str:
    """Formata capacidade em GB ou retorna ``'—'`` quando ausente/inválida."""
    if not _is_valid_number(value):
        return PLACEHOLDER
    return f"{float(value):.{decimals}f} GB"


def format_timestamp(ts: float | None) -> str:
    """Formata timestamp POSIX em ``HH:MM:SS`` local ou retorna ``'—'`` se ausente."""
    if not _is_valid_number(ts):
        return PLACEHOLDER
    ts_val = float(ts)  # type: ignore[arg-type]
    if ts_val <= 0:
        return PLACEHOLDER
    try:
        return datetime.fromtimestamp(ts_val).strftime("%H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return PLACEHOLDER


def normalize_ratio(value: float | None, min_val: float, max_val: float) -> float:
    """Normaliza ``value`` para ``[0.0, 1.0]`` (usado em barras de progresso)."""
    if not _is_valid_number(value) or max_val <= min_val:
        return 0.0
    ratio = (float(value) - min_val) / (max_val - min_val)  # type: ignore[arg-type]
    return max(0.0, min(1.0, ratio))


def status_color(status: BackendStatus | None) -> str:
    """Retorna a cor hexadecimal associada ao ``BackendStatus``."""
    if status is None:
        return COLORS["text_muted"]
    return STATUS_COLORS.get(status, COLORS["text_muted"])


def status_label(status: BackendStatus | None) -> str:
    """Retorna o rótulo legível em português para o ``BackendStatus``."""
    if status is None:
        return "Indisponível"
    return STATUS_LABELS.get(status, str(status.value))


# ---------------------------------------------------------------------------
# Buffer circular de histórico térmico (2-5 min)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class HistoryPoint:
    """Ponto temporal imutável de temperaturas CPU e GPU."""

    ts: float
    cpu_temp: float | None
    gpu_temp: float | None


class MetricHistoryBuffer:
    """Buffer circular de pontos térmicos (padrão 300 pontos = 2,5 a 5 min)."""

    def __init__(self, max_points: int = 300) -> None:
        if isinstance(max_points, bool) or not isinstance(max_points, int) or max_points < 1:
            raise ValueError(f"max_points deve ser inteiro >= 1, recebido: {max_points!r}")
        self._max_points = max_points
        self._buffer: deque[HistoryPoint] = deque(maxlen=max_points)
        self._last_snapshot_ts: float | None = None

    @property
    def max_points(self) -> int:
        """Capacidade máxima de pontos armazenados no buffer circular."""
        return self._max_points

    def __len__(self) -> int:
        return len(self._buffer)

    def append(
        self,
        ts: float,
        cpu_temp: float | None,
        gpu_temp: float | None,
    ) -> None:
        """Adiciona um ponto ao buffer, descartando o mais antigo ao atingir ``max_points``."""
        clean_cpu = float(cpu_temp) if _is_valid_number(cpu_temp) else None
        clean_gpu = float(gpu_temp) if _is_valid_number(gpu_temp) else None
        self._buffer.append(HistoryPoint(ts=float(ts), cpu_temp=clean_cpu, gpu_temp=clean_gpu))

    def append_snapshot(self, snapshot: Snapshot | None, *, deduplicate: bool = True) -> bool:
        """Registra temperaturas de um ``Snapshot`` no buffer.

        Quando ``deduplicate=True``, ignora snapshots repetidos com o mesmo ``ts``.
        Retorna True se um novo ponto foi adicionado.
        """
        if snapshot is None or not _is_valid_number(snapshot.ts):
            return False
        if deduplicate and self._last_snapshot_ts == snapshot.ts:
            return False
        self._last_snapshot_ts = snapshot.ts
        self.append(snapshot.ts, snapshot.cpu_temp, snapshot.gpu_temp)
        return True

    def points(self) -> list[HistoryPoint]:
        """Retorna cópia ordenada (do mais antigo ao mais recente) dos pontos."""
        return list(self._buffer)

    def cpu_series(self) -> list[float | None]:
        """Retorna a série de temperaturas da CPU."""
        return [p.cpu_temp for p in self._buffer]

    def gpu_series(self) -> list[float | None]:
        """Retorna a série de temperaturas da GPU."""
        return [p.gpu_temp for p in self._buffer]

    def clear(self) -> None:
        """Limpa todos os pontos do histórico."""
        self._buffer.clear()
        self._last_snapshot_ts = None
