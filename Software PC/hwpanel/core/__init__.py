"""Pacote core do HwPanel (contrato congelado, comandos, estado e caminhos)."""

from .commands import (
    Command,
    ResetConfig,
    SaveConfig,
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
from .interfaces import OsdBackend, RgbBackend, SensorBackend
from .models import BackendHealth, BackendStatus, Snapshot
from .osd_format import (
    OSD_METRIC_KEYS,
    format_osd_text,
    format_osd_text_from_metrics,
    get_enabled_osd_metrics,
)
from .paths import get_bundle_root, get_default_config_path, get_libs_dir, get_logs_dir
from .state import StateStore

__all__ = [
    "BackendHealth",
    "BackendStatus",
    "Command",
    "OSD_METRIC_KEYS",
    "OsdBackend",
    "ResetConfig",
    "RgbBackend",
    "SaveConfig",
    "SensorBackend",
    "SetBackendEnabled",
    "SetGradientRange",
    "SetOpenRgbSettings",
    "SetOsdEnabled",
    "SetOsdMetrics",
    "SetPollInterval",
    "SetRgbColor",
    "SetRgbMode",
    "SetUiSettings",
    "Snapshot",
    "StateStore",
    "format_osd_text",
    "format_osd_text_from_metrics",
    "get_bundle_root",
    "get_default_config_path",
    "get_enabled_osd_metrics",
    "get_libs_dir",
    "get_logs_dir",
]
