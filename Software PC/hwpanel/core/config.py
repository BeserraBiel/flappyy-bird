"""Carregamento, validação tipada e persistência da configuração do HwPanel (TOML/JSON)."""

from __future__ import annotations

import json
import logging
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from .alerts import default_alert_rules, sanitize_alert_rules
from .commands import VALID_RGB_MODES, VALID_RGB_TARGET_MODES, VALID_RGB_TARGETS, VALID_TEMP_UNITS
from .paths import get_default_config_path

logger = logging.getLogger(__name__)

VALID_RGB_TEMP_SOURCES: tuple[str, ...] = ("max", "gpu", "cpu", "gpu_hotspot")
VALID_THEMES: tuple[str, ...] = ("system", "light", "dark")


def default_rgb_config() -> dict[str, Any]:
    """Retorna a configuração padrão de iluminação independente por alvo (GPU/RAM)."""
    return {
        "linked": False,
        "gpu": {
            "mode": "static",
            "color": [0, 120, 255],
            "gradient": [40.0, 85.0],
            "effect": None,
        },
        "ram": {
            "mode": "static",
            "color": [255, 0, 80],
            "gradient": [30.0, 70.0],
            "effect": None,
        },
    }


def _sanitize_rgb_target_cfg(raw: Any, fallback: dict[str, Any], target_name: str) -> dict[str, Any]:
    """Valida e normaliza a configuração de um alvo RGB (``gpu`` ou ``ram``)."""
    result = {
        "mode": str(fallback["mode"]),
        "color": list(fallback["color"]),
        "gradient": [float(fallback["gradient"][0]), float(fallback["gradient"][1])],
        "effect": fallback["effect"],
    }
    if not isinstance(raw, Mapping):
        logger.warning("rgb.%s inválido (%r); usando padrão.", target_name, raw)
        return result

    if "mode" in raw:
        mode = raw["mode"]
        if isinstance(mode, str) and mode in VALID_RGB_TARGET_MODES:
            result["mode"] = mode
        else:
            logger.warning("rgb.%s.mode inválido (%r); usando padrão.", target_name, mode)

    if "color" in raw:
        col = raw["color"]
        if (
            isinstance(col, list | tuple)
            and len(col) == 3
            and all(not isinstance(c, bool) and isinstance(c, int) and 0 <= c <= 255 for c in col)
        ):
            result["color"] = [int(col[0]), int(col[1]), int(col[2])]
        else:
            logger.warning("rgb.%s.color inválido (%r); usando padrão.", target_name, col)

    if "gradient" in raw:
        grad = raw["gradient"]
        if (
            isinstance(grad, list | tuple)
            and len(grad) == 2
            and all(not isinstance(v, bool) and isinstance(v, int | float) for v in grad)
            and float(grad[1]) > float(grad[0])
        ):
            result["gradient"] = [float(grad[0]), float(grad[1])]
        else:
            logger.warning("rgb.%s.gradient inválido (%r); usando padrão.", target_name, grad)

    if "effect" in raw:
        eff = raw["effect"]
        if eff is None or (isinstance(eff, str) and eff.strip()):
            result["effect"] = eff.strip() if isinstance(eff, str) else None
        else:
            logger.warning("rgb.%s.effect inválido (%r); usando None.", target_name, eff)

    return result


def sanitize_rgb_config(raw: Any) -> dict[str, Any]:
    """Valida a seção ``rgb`` completa, caindo para padrões em campos inválidos."""
    defaults = default_rgb_config()
    if not isinstance(raw, Mapping):
        logger.warning("Seção rgb inválida (%r); usando padrão.", raw)
        return defaults

    linked = raw.get("linked", defaults["linked"])
    if not isinstance(linked, bool):
        logger.warning("rgb.linked inválido (%r); usando False.", linked)
        linked = False

    out: dict[str, Any] = {"linked": linked}
    for target in VALID_RGB_TARGETS:
        if target in raw:
            out[target] = _sanitize_rgb_target_cfg(raw[target], defaults[target], target)
        else:
            out[target] = dict(defaults[target])
    return out


def default_hotkeys() -> dict[str, str]:
    """Retorna o mapa padrão de atalhos globais da Fase 7."""
    return {
        "toggle_osd": "Ctrl+Alt+O",
        "rgb_off": "",
        "toggle_compact": "Ctrl+Alt+C",
    }


def default_profiles() -> dict[str, dict[str, Any]]:
    """Retorna os perfis padrão de fábrica (Desktop e Jogo) com RGB por alvo."""
    return {
        "Desktop": {
            "rgb": {
                "linked": False,
                "gpu": {
                    "mode": "static",
                    "color": [0, 120, 255],
                    "gradient": [40.0, 85.0],
                    "effect": None,
                },
                "ram": {
                    "mode": "static",
                    "color": [255, 0, 80],
                    "gradient": [30.0, 70.0],
                    "effect": None,
                },
            },
            "rgb_mode": "static",
            "rgb_color": [0, 120, 255],
            "osd_enabled": False,
            "osd_metrics": [],
        },
        "Jogo": {
            "rgb": {
                "linked": False,
                "gpu": {
                    "mode": "temp_gradient",
                    "color": [0, 120, 255],
                    "gradient": [40.0, 85.0],
                    "effect": None,
                },
                "ram": {
                    "mode": "temp_gradient",
                    "color": [255, 0, 80],
                    "gradient": [30.0, 70.0],
                    "effect": None,
                },
            },
            "rgb_mode": "temp_gradient",
            "gradient": [40, 85],
            "osd_enabled": True,
            "osd_metrics": ["cpu_temp", "gpu_temp", "gpu_load"],
        },
    }


def default_compact() -> dict[str, Any]:
    """Retorna as preferências padrão do modo overlay compacto."""
    return {
        "enabled": False,
        "x": None,
        "y": None,
        "opacity": 0.9,
        "always_on_top": True,
        "click_through": False,
        "metrics": ["cpu_temp", "gpu_temp", "gpu_load"],
    }


_SECTION_ALIASES: dict[str, dict[str, str]] = {
    "general": {
        "status_log_interval_s": "status_log_interval_s",
        "require_admin": "require_admin",
        "backoff_schedule_s": "backoff_schedule_s",
    },
    "intervals": {
        "sensor_interval_s": "sensor_interval_s",
        "rgb_interval_s": "rgb_interval_s",
        "osd_interval_s": "osd_interval_s",
        "status_log_interval_s": "status_log_interval_s",
        "sensors": "sensor_interval_s",
        "rgb": "rgb_interval_s",
        "osd": "osd_interval_s",
        "status_log": "status_log_interval_s",
    },
    "backends": {
        "enable_sensors": "enable_sensors",
        "enable_rgb": "enable_rgb",
        "enable_osd": "enable_osd",
        "sensors": "enable_sensors",
        "rgb": "enable_rgb",
        "osd": "enable_osd",
    },
    "sensors": {
        "sensor_interval_s": "sensor_interval_s",
        "interval_s": "sensor_interval_s",
        "gpu_name_filter": "gpu_name_filter",
        "lhm_enable_storage": "lhm_enable_storage",
        "lhm_enable_network": "lhm_enable_network",
        "full_tree_interval_s": "full_tree_interval_s",
    },
    "rgb": {
        "rgb_interval_s": "rgb_interval_s",
        "interval_s": "rgb_interval_s",
        "rgb_mode": "rgb_mode",
        "mode": "rgb_mode",
        "rgb_static_color": "rgb_static_color",
        "static_color": "rgb_static_color",
        "rgb_temp_min": "rgb_temp_min",
        "temp_min": "rgb_temp_min",
        "rgb_temp_max": "rgb_temp_max",
        "temp_max": "rgb_temp_max",
        "rgb_temp_source": "rgb_temp_source",
        "temp_source": "rgb_temp_source",
        "rgb_off_on_exit": "rgb_off_on_exit",
        "off_on_exit": "rgb_off_on_exit",
        "openrgb_host": "openrgb_host",
        "host": "openrgb_host",
        "openrgb_port": "openrgb_port",
        "port": "openrgb_port",
        "openrgb_path": "openrgb_path",
        "path": "openrgb_path",
        "openrgb_auto_launch": "openrgb_auto_launch",
        "auto_launch": "openrgb_auto_launch",
    },
    "osd": {
        "osd_interval_s": "osd_interval_s",
        "interval_s": "osd_interval_s",
        "osd_show_cpu_temp": "osd_show_cpu_temp",
        "show_cpu_temp": "osd_show_cpu_temp",
        "osd_show_cpu_load": "osd_show_cpu_load",
        "show_cpu_load": "osd_show_cpu_load",
        "osd_show_cpu_power": "osd_show_cpu_power",
        "show_cpu_power": "osd_show_cpu_power",
        "osd_show_gpu_temp": "osd_show_gpu_temp",
        "show_gpu_temp": "osd_show_gpu_temp",
        "osd_show_gpu_hotspot": "osd_show_gpu_hotspot",
        "show_gpu_hotspot": "osd_show_gpu_hotspot",
        "osd_show_gpu_load": "osd_show_gpu_load",
        "show_gpu_load": "osd_show_gpu_load",
        "osd_show_gpu_clock": "osd_show_gpu_clock",
        "show_gpu_clock": "osd_show_gpu_clock",
        "osd_show_gpu_power": "osd_show_gpu_power",
        "show_gpu_power": "osd_show_gpu_power",
        "osd_show_ram": "osd_show_ram",
        "show_ram": "osd_show_ram",
        "osd_separator": "osd_separator",
        "separator": "osd_separator",
        "rtss_app_name": "rtss_app_name",
        "app_name": "rtss_app_name",
    },
    "ui": {
        "start_minimized": "start_minimized",
        "enable_tray": "enable_tray",
        "tray_enabled": "tray_enabled",
        "autostart_enabled": "autostart_enabled",
        "theme": "theme",
        "temp_unit": "temp_unit",
        "first_run_done": "first_run_done",
        "active_profile": "active_profile",
    },
}


@dataclass(frozen=True)
class HwPanelConfig:
    """Configuração imutável e validada do HwPanel (headless e GUI)."""

    # Intervalos dos loops (segundos)
    sensor_interval_s: float = 1.0
    rgb_interval_s: float = 1.0
    osd_interval_s: float = 1.0
    status_log_interval_s: float = 10.0

    # Controle e gradiente térmico RGB (legado + independente por alvo GPU/RAM)
    rgb: dict[str, Any] = field(default_factory=default_rgb_config)
    rgb_mode: str = "temp_gradient"
    rgb_static_color: tuple[int, int, int] = (0, 128, 255)
    rgb_temp_min: float = 40.0
    rgb_temp_max: float = 85.0
    rgb_temp_source: str = "max"
    rgb_off_on_exit: bool = True

    # Métricas e formatação do OSD
    osd_show_cpu_temp: bool = True
    osd_show_cpu_load: bool = True
    osd_show_cpu_power: bool = False
    osd_show_gpu_temp: bool = True
    osd_show_gpu_hotspot: bool = True
    osd_show_gpu_load: bool = True
    osd_show_gpu_clock: bool = False
    osd_show_gpu_power: bool = False
    osd_show_ram: bool = True
    osd_separator: str = " | "

    # Habilitação individual de backends
    enable_sensors: bool = True
    enable_rgb: bool = True
    enable_osd: bool = True

    # Política de privilégio e resiliência
    require_admin: bool = True
    backoff_schedule_s: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0)

    # Parâmetros de integração com serviços locais e árvore Hardware/Alertas
    gpu_name_filter: str = "RX 7600"
    lhm_enable_storage: bool = False
    lhm_enable_network: bool = False
    full_tree_interval_s: float = 2.0
    hidden_hardware_ids: list[str] = field(default_factory=list)
    alert_rules: dict[str, dict[str, Any]] = field(default_factory=default_alert_rules)
    alert_notify_tray: bool = False
    alert_rgb_override: bool = False
    openrgb_host: str = "127.0.0.1"
    openrgb_port: int = 6742
    openrgb_path: str = ""
    openrgb_auto_launch: bool = False
    rtss_app_name: str = "HwPanel"

    # Preferências da GUI, experiência de uso (Fase 7) e sistema
    theme: str = "system"
    temp_unit: str = "C"
    tray_enabled: bool = True
    start_minimized: bool = False
    first_run_done: bool = False
    hotkeys: dict[str, str] = field(default_factory=default_hotkeys)
    active_profile: str = "Desktop"
    profiles: dict[str, dict[str, Any]] = field(default_factory=default_profiles)
    compact: dict[str, Any] = field(default_factory=default_compact)
    enable_tray: bool = False
    autostart_enabled: bool = False

    def __post_init__(self) -> None:
        for interval_name in (
            "sensor_interval_s",
            "rgb_interval_s",
            "osd_interval_s",
            "status_log_interval_s",
        ):
            val = getattr(self, interval_name)
            if isinstance(val, bool) or not isinstance(val, int | float) or val <= 0:
                raise ValueError(f"{interval_name} deve ser número positivo, recebido: {val!r}")
            object.__setattr__(self, interval_name, float(val))

        if self.rgb_mode not in VALID_RGB_MODES:
            raise ValueError(
                f"rgb_mode inválido ({self.rgb_mode!r}); esperado um de {VALID_RGB_MODES}"
            )

        raw_color = self.rgb_static_color
        if not isinstance(raw_color, list | tuple) or len(raw_color) != 3:
            raise ValueError(
                f"rgb_static_color deve ter 3 inteiros (0..255), recebido: {raw_color!r}"
            )
        normalized_color: list[int] = []
        for ch in raw_color:
            if isinstance(ch, bool) or not isinstance(ch, int) or not (0 <= ch <= 255):
                raise ValueError(
                    f"Canal inválido em rgb_static_color: {ch!r} (esperado int 0..255)"
                )
            normalized_color.append(int(ch))
        object.__setattr__(self, "rgb_static_color", tuple(normalized_color))

        for temp_name in ("rgb_temp_min", "rgb_temp_max"):
            t_val = getattr(self, temp_name)
            if isinstance(t_val, bool) or not isinstance(t_val, int | float):
                raise ValueError(f"{temp_name} deve ser numérico, recebido: {t_val!r}")
            object.__setattr__(self, temp_name, float(t_val))

        if self.rgb_temp_max <= self.rgb_temp_min:
            raise ValueError(
                f"rgb_temp_max ({self.rgb_temp_max}) deve ser maior que "
                f"rgb_temp_min ({self.rgb_temp_min})"
            )

        if self.rgb_temp_source not in VALID_RGB_TEMP_SOURCES:
            raise ValueError(
                f"rgb_temp_source inválido ({self.rgb_temp_source!r}); "
                f"esperado um de {VALID_RGB_TEMP_SOURCES}"
            )

        raw_schedule = self.backoff_schedule_s
        if not isinstance(raw_schedule, list | tuple) or len(raw_schedule) == 0:
            raise ValueError("backoff_schedule_s deve ser uma sequência não vazia de números > 0")
        normalized_schedule: list[float] = []
        for item in raw_schedule:
            if isinstance(item, bool) or not isinstance(item, int | float) or item <= 0:
                raise ValueError(
                    f"Elemento inválido em backoff_schedule_s ({item!r}); esperado número > 0"
                )
            normalized_schedule.append(float(item))
        object.__setattr__(self, "backoff_schedule_s", tuple(normalized_schedule))

        if (
            isinstance(self.openrgb_port, bool)
            or not isinstance(self.openrgb_port, int)
            or not (1 <= self.openrgb_port <= 65535)
        ):
            raise ValueError(f"openrgb_port inválido: {self.openrgb_port!r}")

        object.__setattr__(self, "rgb", sanitize_rgb_config(self.rgb))
        object.__setattr__(self, "alert_rules", sanitize_alert_rules(self.alert_rules))

        if not isinstance(self.lhm_enable_storage, bool):
            object.__setattr__(self, "lhm_enable_storage", False)
        if not isinstance(self.lhm_enable_network, bool):
            object.__setattr__(self, "lhm_enable_network", False)
        if not isinstance(self.alert_notify_tray, bool):
            object.__setattr__(self, "alert_notify_tray", False)
        if not isinstance(self.alert_rgb_override, bool):
            object.__setattr__(self, "alert_rgb_override", False)
        if (
            isinstance(self.full_tree_interval_s, bool)
            or not isinstance(self.full_tree_interval_s, int | float)
            or float(self.full_tree_interval_s) <= 0.2
        ):
            object.__setattr__(self, "full_tree_interval_s", 2.0)
        else:
            object.__setattr__(self, "full_tree_interval_s", float(self.full_tree_interval_s))
        if isinstance(self.hidden_hardware_ids, list | tuple):
            object.__setattr__(
                self,
                "hidden_hardware_ids",
                [str(x) for x in self.hidden_hardware_ids if isinstance(x, str) and x],
            )
        else:
            object.__setattr__(self, "hidden_hardware_ids", [])

        # Validação resiliente dos campos da Fase 7 (valor inválido cai no padrão com warning)
        if not isinstance(self.theme, str) or self.theme not in VALID_THEMES:
            logger.warning("Tema inválido (%r); usando padrão 'system'.", self.theme)
            object.__setattr__(self, "theme", "system")

        if not isinstance(self.temp_unit, str) or self.temp_unit not in VALID_TEMP_UNITS:
            logger.warning("Unidade inválida (%r); usando padrão 'C'.", self.temp_unit)
            object.__setattr__(self, "temp_unit", "C")

        if not isinstance(self.tray_enabled, bool):
            logger.warning("tray_enabled inválido (%r); usando padrão True.", self.tray_enabled)
            object.__setattr__(self, "tray_enabled", True)

        if not isinstance(self.first_run_done, bool):
            logger.warning(
                "first_run_done inválido (%r); usando padrão False.", self.first_run_done
            )
            object.__setattr__(self, "first_run_done", False)

        hk_default = default_hotkeys()
        if isinstance(self.hotkeys, Mapping):
            merged_hk = dict(hk_default)
            for k, v in self.hotkeys.items():
                if isinstance(k, str) and isinstance(v, str):
                    merged_hk[k] = v
                else:
                    logger.warning("Entrada de hotkey inválida (%r=%r); ignorada.", k, v)
            object.__setattr__(self, "hotkeys", merged_hk)
        else:
            logger.warning("hotkeys inválido (%r); usando padrão.", self.hotkeys)
            object.__setattr__(self, "hotkeys", hk_default)

        prof_default = default_profiles()
        if isinstance(self.profiles, Mapping) and self.profiles:
            clean_profiles: dict[str, dict[str, Any]] = {}
            for pname, pdata in self.profiles.items():
                if isinstance(pname, str) and pname.strip() and isinstance(pdata, Mapping):
                    clean_profiles[pname] = dict(pdata)
                else:
                    logger.warning("Perfil inválido (%r); ignorado.", pname)
            if not clean_profiles:
                clean_profiles = prof_default
            object.__setattr__(self, "profiles", clean_profiles)
        else:
            logger.warning("profiles inválido (%r); usando padrões.", self.profiles)
            object.__setattr__(self, "profiles", prof_default)

        if not isinstance(self.active_profile, str) or self.active_profile not in self.profiles:
            fallback_prof = next(iter(self.profiles))
            logger.warning(
                "active_profile inválido (%r); usando '%s'.",
                self.active_profile,
                fallback_prof,
            )
            object.__setattr__(self, "active_profile", fallback_prof)

        cmp_default = default_compact()
        if isinstance(self.compact, Mapping):
            merged_cmp = dict(cmp_default)
            for k, v in self.compact.items():
                if k == "opacity":
                    if (
                        isinstance(v, bool)
                        or not isinstance(v, int | float)
                        or not (0.2 <= v <= 1.0)
                    ):
                        logger.warning("compact.opacity inválido (%r); usando 0.9.", v)
                        continue
                    merged_cmp["opacity"] = float(v)
                elif k in ("enabled", "always_on_top", "click_through"):
                    if not isinstance(v, bool):
                        logger.warning("compact.%s inválido (%r); usando padrão.", k, v)
                        continue
                    merged_cmp[k] = v
                elif k in ("x", "y"):
                    if v is not None and (isinstance(v, bool) or not isinstance(v, int)):
                        logger.warning("compact.%s inválido (%r); usando None.", k, v)
                        continue
                    merged_cmp[k] = v
                elif k == "metrics":
                    if not isinstance(v, list | tuple) or not all(isinstance(m, str) for m in v):
                        logger.warning("compact.metrics inválido (%r); usando padrão.", v)
                        continue
                    merged_cmp["metrics"] = list(v)
                else:
                    merged_cmp[k] = v
            object.__setattr__(self, "compact", merged_cmp)
        else:
            logger.warning("compact inválido (%r); usando padrão.", self.compact)
            object.__setattr__(self, "compact", cmp_default)

    def to_dict(self) -> dict[str, Any]:
        """Serializa a configuração para dicionário plano compatível com JSON."""
        result: dict[str, Any] = {}
        for f in fields(self):
            val = getattr(self, f.name)
            if isinstance(val, tuple):
                result[f.name] = list(val)
            else:
                result[f.name] = val
        return result

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> HwPanelConfig:
        """Constrói ``HwPanelConfig`` a partir de dicionário plano ou seccionado."""
        if not isinstance(data, Mapping):
            raise ValueError("Dados de configuração devem representar um mapeamento chave-valor")

        valid_fields = {f.name: f for f in fields(cls)}
        flat: dict[str, Any] = {}

        for key, value in data.items():
            if key == "rgb" and isinstance(value, Mapping):
                if any(k in value for k in ("linked", "gpu", "ram")):
                    flat["rgb"] = dict(value)
                else:
                    section_map = _SECTION_ALIASES["rgb"]
                    for sub_key, sub_val in value.items():
                        mapped = section_map.get(sub_key, sub_key)
                        if mapped not in valid_fields:
                            raise ValueError(f"Chave de configuração desconhecida: [rgb].{sub_key}")
                        flat[mapped] = sub_val
            elif isinstance(value, Mapping) and key in _SECTION_ALIASES:
                section_map = _SECTION_ALIASES[key]
                for sub_key, sub_val in value.items():
                    mapped = section_map.get(sub_key, sub_key)
                    if mapped not in valid_fields:
                        raise ValueError(f"Chave de configuração desconhecida: [{key}].{sub_key}")
                    flat[mapped] = sub_val
            elif key == "rgb_color":
                # Migração de config antigo que usava rgb_color em vez de rgb_static_color
                flat["rgb_static_color"] = value
            elif key in valid_fields:
                flat[key] = value
            else:
                raise ValueError(f"Chave de configuração desconhecida: {key!r}")

        # Migração automática: config antigo com rgb_mode/rgb_static_color/rgb_temp_* -> rgb por alvo
        has_legacy_rgb = any(
            k in flat
            for k in ("rgb_mode", "rgb_static_color", "rgb_temp_min", "rgb_temp_max")
        )
        if "rgb" not in flat and has_legacy_rgb:
            migrated_mode = flat.get("rgb_mode", "temp_gradient")
            migrated_color = list(flat.get("rgb_static_color", (0, 128, 255)))
            migrated_grad = [
                float(flat.get("rgb_temp_min", 40.0)),
                float(flat.get("rgb_temp_max", 85.0)),
            ]
            target_blob = {
                "mode": migrated_mode,
                "color": migrated_color,
                "gradient": migrated_grad,
                "effect": None,
            }
            flat["rgb"] = {
                "linked": False,
                "gpu": dict(target_blob),
                "ram": dict(target_blob),
            }

        bool_fields = {
            "rgb_off_on_exit",
            "osd_show_cpu_temp",
            "osd_show_cpu_load",
            "osd_show_cpu_power",
            "osd_show_gpu_temp",
            "osd_show_gpu_hotspot",
            "osd_show_gpu_load",
            "osd_show_gpu_clock",
            "osd_show_gpu_power",
            "osd_show_ram",
            "enable_sensors",
            "enable_rgb",
            "enable_osd",
            "require_admin",
            "openrgb_auto_launch",
            "start_minimized",
            "enable_tray",
            "autostart_enabled",
        }
        str_fields = {
            "rgb_mode",
            "rgb_temp_source",
            "osd_separator",
            "gpu_name_filter",
            "openrgb_host",
            "openrgb_path",
            "rtss_app_name",
        }

        for k, v in flat.items():
            if k in bool_fields and not isinstance(v, bool):
                raise ValueError(f"Campo booleano {k!r} recebeu tipo inválido: {type(v).__name__}")
            if k in str_fields and not isinstance(v, str):
                raise ValueError(f"Campo textual {k!r} recebeu tipo inválido: {type(v).__name__}")

        return cls(**flat)


def _parse_config_bytes(raw: bytes, suffix: str) -> dict[str, Any]:
    """Faz parse de bytes TOML ou JSON conforme extensão do arquivo."""
    ext = suffix.lower()
    if ext == ".toml":
        parsed = tomllib.loads(raw.decode("utf-8-sig"))
    elif ext == ".json":
        parsed = json.loads(raw.decode("utf-8-sig"))
    else:
        text = raw.decode("utf-8-sig")
        try:
            parsed = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Formato de configuração não suportado para extensão {suffix!r}"
                ) from exc

    if not isinstance(parsed, dict):
        raise ValueError("Raiz do arquivo de configuração deve ser um objeto/tabela")
    return parsed


def load_config(path: str | Path | None = None, *, strict: bool = False) -> HwPanelConfig:
    """Carrega configuração TOML/JSON ou retorna defaults seguros se ausente."""
    if path is None:
        logger.debug("Nenhum caminho de configuração informado; usando defaults seguros.")
        return HwPanelConfig()

    cfg_path = Path(path)
    if not cfg_path.exists():
        if strict:
            raise FileNotFoundError(f"Arquivo de configuração não encontrado: {cfg_path}")
        logger.warning(
            "Arquivo de configuração '%s' não encontrado; usando valores default seguros.",
            cfg_path,
        )
        return HwPanelConfig()

    raw = cfg_path.read_bytes()
    parsed = _parse_config_bytes(raw, cfg_path.suffix)
    config = HwPanelConfig.from_dict(parsed)
    logger.info("Configuração carregada com sucesso de '%s'.", cfg_path)
    return config


def load_user_config(
    path: str | Path | None = None,
) -> tuple[HwPanelConfig, str | None]:
    """Carrega config do usuário (padrão ``%APPDATA%\\HwPanel\\config.json``) com fallback seguro.

    Se o arquivo estiver corrompido ou inválido, retorna ``(HwPanelConfig(), warning_msg)``
    em vez de derrubar a inicialização da aplicação.
    """
    target = Path(path) if path is not None else get_default_config_path()
    if not target.exists():
        logger.info("Configuração de usuário ausente em '%s'; usando padrões.", target)
        return HwPanelConfig(), None

    try:
        return load_config(target, strict=True), None
    except Exception as exc:
        warning = (
            f"Configuração corrompida ou inválida em '{target}' ({exc}). "
            "Usando valores padrão de segurança."
        )
        logger.warning("%s", warning)
        return HwPanelConfig(), warning


def save_config(config: HwPanelConfig, path: str | Path | None = None) -> Path:
    """Salva ``HwPanelConfig`` atomicamente em JSON (padrão ``%APPDATA%\\HwPanel\\config.json``)."""
    target = Path(path) if path is not None else get_default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    payload = json.dumps(config.to_dict(), indent=2, ensure_ascii=False) + "\n"
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(tmp_path, target)
    logger.info("Configuração salva com sucesso em '%s'.", target)
    return target
