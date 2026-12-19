"""Gerenciamento puro de perfis nomeados e comandos de experiência (Fase 7)."""

from __future__ import annotations

import dataclasses
import logging
import math
from collections.abc import Callable, Mapping
from typing import Any

from .commands import (
    VALID_RGB_MODES,
    VALID_RGB_TARGET_MODES,
    VALID_RGB_TARGETS,
    Command,
    RgbOff,
    SaveConfig,
    SaveProfile,
    SetGradientRange,
    SetOsdEnabled,
    SetOsdMetrics,
    SetProfile,
    SetRgbColor,
    SetRgbLink,
    SetRgbMode,
    SetRgbTargetColor,
    SetRgbTargetEffect,
    SetRgbTargetGradient,
    SetRgbTargetMode,
    ToggleOsd,
)
from .config import HwPanelConfig
from .osd_format import OSD_METRIC_TO_CONFIG_ATTR, get_enabled_osd_metrics

logger = logging.getLogger("hwpanel.core.profiles")

PROFILE_VALID_KEYS: frozenset[str] = frozenset(
    {"rgb", "rgb_mode", "rgb_color", "gradient", "osd_enabled", "osd_metrics"}
)


def list_profiles(cfg: HwPanelConfig) -> list[str]:
    """Retorna a lista ordenada dos nomes de perfis configurados."""
    profiles = getattr(cfg, "profiles", None)
    if not isinstance(profiles, Mapping):
        return []
    return list(profiles.keys())


def get_profile(cfg: HwPanelConfig, name: str) -> dict[str, Any] | None:
    """Retorna uma cópia rasa do perfil ``name``, ou ``None`` se não existir."""
    if not isinstance(name, str) or not name:
        return None
    profiles = getattr(cfg, "profiles", None)
    if not isinstance(profiles, Mapping):
        return None
    raw = profiles.get(name)
    if not isinstance(raw, Mapping):
        return None
    return dict(raw)


def validate_profile(profile: Mapping[str, Any]) -> tuple[bool, str]:
    """Valida um dicionário de perfil sem levantar exceções.

    Retorna ``(True, "")`` quando válido, ou ``(False, motivo)`` registrando
    um ``WARNING`` em log quando inválido.
    """
    if not isinstance(profile, Mapping):
        reason = f"Perfil deve ser um mapeamento, recebido: {type(profile).__name__}"
        logger.warning("Perfil rejeitado: %s", reason)
        return False, reason

    if not profile:
        reason = "Perfil vazio; informe ao menos um parâmetro válido."
        logger.warning("Perfil rejeitado: %s", reason)
        return False, reason

    unknown_keys = [k for k in profile if k not in PROFILE_VALID_KEYS]
    if unknown_keys:
        reason = f"Chaves desconhecidas no perfil: {unknown_keys!r}"
        logger.warning("Perfil rejeitado: %s", reason)
        return False, reason

    if "rgb" in profile:
        rgb_sec = profile["rgb"]
        if not isinstance(rgb_sec, Mapping):
            reason = f"Seção rgb do perfil deve ser um mapeamento, recebido: {type(rgb_sec).__name__}."
            logger.warning("Perfil rejeitado: %s", reason)
            return False, reason
        if "linked" in rgb_sec and not isinstance(rgb_sec["linked"], bool):
            reason = f"rgb.linked deve ser booleano, recebido: {rgb_sec['linked']!r}."
            logger.warning("Perfil rejeitado: %s", reason)
            return False, reason
        for target in VALID_RGB_TARGETS:
            if target not in rgb_sec:
                continue
            tcfg = rgb_sec[target]
            if not isinstance(tcfg, Mapping):
                reason = f"rgb.{target} deve ser um mapeamento."
                logger.warning("Perfil rejeitado: %s", reason)
                return False, reason
            if "mode" in tcfg and (
                not isinstance(tcfg["mode"], str) or tcfg["mode"] not in VALID_RGB_TARGET_MODES
            ):
                reason = f"rgb.{target}.mode inválido: {tcfg['mode']!r}."
                logger.warning("Perfil rejeitado: %s", reason)
                return False, reason
            if "color" in tcfg:
                col = tcfg["color"]
                if not isinstance(col, list | tuple) or len(col) != 3 or any(
                    isinstance(c, bool) or not isinstance(c, int) or not (0 <= c <= 255)
                    for c in col
                ):
                    reason = f"rgb.{target}.color inválido: {col!r}."
                    logger.warning("Perfil rejeitado: %s", reason)
                    return False, reason
            if "gradient" in tcfg:
                grad = tcfg["gradient"]
                if (
                    not isinstance(grad, list | tuple)
                    or len(grad) != 2
                    or any(isinstance(v, bool) or not isinstance(v, int | float) for v in grad)
                    or not (math.isfinite(grad[0]) and math.isfinite(grad[1]))
                    or float(grad[0]) < 0.0
                    or float(grad[1]) > 120.0
                    or float(grad[0]) >= float(grad[1])
                ):
                    reason = f"rgb.{target}.gradient inválido: {grad!r}."
                    logger.warning("Perfil rejeitado: %s", reason)
                    return False, reason

    if "rgb_mode" in profile:
        mode = profile["rgb_mode"]
        if not isinstance(mode, str) or mode not in VALID_RGB_MODES:
            reason = f"rgb_mode inválido ({mode!r}); esperado um de {VALID_RGB_MODES}."
            logger.warning("Perfil rejeitado: %s", reason)
            return False, reason

    if "rgb_color" in profile:
        color = profile["rgb_color"]
        if not isinstance(color, list | tuple) or len(color) != 3:
            reason = f"rgb_color deve ter 3 inteiros (0..255), recebido: {color!r}."
            logger.warning("Perfil rejeitado: %s", reason)
            return False, reason
        for ch in color:
            if isinstance(ch, bool) or not isinstance(ch, int) or not (0 <= ch <= 255):
                reason = f"Canal inválido em rgb_color ({ch!r}); esperado inteiro 0..255."
                logger.warning("Perfil rejeitado: %s", reason)
                return False, reason

    if "gradient" in profile:
        grad = profile["gradient"]
        if not isinstance(grad, list | tuple) or len(grad) != 2:
            reason = f"gradient deve ter 2 números [t_min, t_max], recebido: {grad!r}."
            logger.warning("Perfil rejeitado: %s", reason)
            return False, reason
        t_min, t_max = grad[0], grad[1]
        if (
            isinstance(t_min, bool)
            or isinstance(t_max, bool)
            or not isinstance(t_min, int | float)
            or not isinstance(t_max, int | float)
            or not (math.isfinite(t_min) and math.isfinite(t_max))
        ):
            reason = f"gradient deve conter números finitos, recebido: {grad!r}."
            logger.warning("Perfil rejeitado: %s", reason)
            return False, reason
        if float(t_min) < 0.0 or float(t_max) > 120.0 or float(t_min) >= float(t_max):
            reason = f"gradient inválido ({t_min!r}, {t_max!r}); exigido 0 <= t_min < t_max <= 120."
            logger.warning("Perfil rejeitado: %s", reason)
            return False, reason

    if "osd_enabled" in profile:
        if not isinstance(profile["osd_enabled"], bool):
            reason = f"osd_enabled deve ser booleano, recebido: {profile['osd_enabled']!r}."
            logger.warning("Perfil rejeitado: %s", reason)
            return False, reason

    if "osd_metrics" in profile:
        metrics = profile["osd_metrics"]
        if not isinstance(metrics, list | tuple):
            reason = f"osd_metrics deve ser lista/tupla de strings, recebido: {metrics!r}."
            logger.warning("Perfil rejeitado: %s", reason)
            return False, reason
        for item in metrics:
            if not isinstance(item, str) or item not in OSD_METRIC_TO_CONFIG_ATTR:
                reason = f"Métrica desconhecida em osd_metrics: {item!r}."
                logger.warning("Perfil rejeitado: %s", reason)
                return False, reason

    return True, ""


def profile_to_commands(profile: Mapping[str, Any]) -> list[Command]:
    """Converte um perfil válido na sequência de comandos imutáveis correspondentes.

    Retorna lista vazia se o perfil for inválido (sem levantar exceção).
    """
    ok, _reason = validate_profile(profile)
    if not ok:
        return []

    commands: list[Command] = []

    if "rgb" in profile and isinstance(profile["rgb"], Mapping):
        rgb_sec = profile["rgb"]
        if "linked" in rgb_sec:
            commands.append(SetRgbLink(linked=bool(rgb_sec["linked"])))
        for target in VALID_RGB_TARGETS:
            tcfg = rgb_sec.get(target)
            if not isinstance(tcfg, Mapping):
                continue
            if "color" in tcfg:
                r, g, b = tcfg["color"]
                commands.append(SetRgbTargetColor(target=target, r=int(r), g=int(g), b=int(b)))
            if "gradient" in tcfg:
                t_min, t_max = tcfg["gradient"]
                commands.append(
                    SetRgbTargetGradient(target=target, t_min=float(t_min), t_max=float(t_max))
                )
            if tcfg.get("effect"):
                commands.append(SetRgbTargetEffect(target=target, effect=str(tcfg["effect"])))
            if "mode" in tcfg:
                commands.append(SetRgbTargetMode(target=target, mode=str(tcfg["mode"])))
    else:
        if "rgb_mode" in profile:
            commands.append(SetRgbMode(mode=str(profile["rgb_mode"])))

        if "rgb_color" in profile:
            r, g, b = profile["rgb_color"]
            commands.append(SetRgbColor(r=int(r), g=int(g), b=int(b)))

        if "gradient" in profile:
            t_min, t_max = profile["gradient"]
            commands.append(SetGradientRange(t_min=float(t_min), t_max=float(t_max)))

    if "osd_enabled" in profile:
        commands.append(SetOsdEnabled(enabled=bool(profile["osd_enabled"])))

    if "osd_metrics" in profile:
        commands.append(SetOsdMetrics(metrics=tuple(str(m) for m in profile["osd_metrics"])))

    return commands


def snapshot_to_profile(cfg: HwPanelConfig) -> dict[str, Any]:
    """Captura o estado atual de RGB (por alvo) e OSD de ``HwPanelConfig`` como perfil."""
    rgb_copy: dict[str, Any] = {"linked": bool(cfg.rgb.get("linked", False))}
    for target in VALID_RGB_TARGETS:
        tcfg = cfg.rgb.get(target, {})
        rgb_copy[target] = {
            "mode": str(tcfg.get("mode", "static")),
            "color": [int(c) for c in tcfg.get("color", [0, 120, 255])],
            "gradient": [float(v) for v in tcfg.get("gradient", [40.0, 85.0])],
            "effect": tcfg.get("effect"),
        }
    return {
        "rgb": rgb_copy,
        "rgb_mode": cfg.rgb_mode,
        "rgb_color": [int(c) for c in cfg.rgb_static_color],
        "gradient": [float(cfg.rgb_temp_min), float(cfg.rgb_temp_max)],
        "osd_enabled": bool(cfg.enable_osd),
        "osd_metrics": list(get_enabled_osd_metrics(cfg)),
    }


def handle_experience_command(
    cmd: Any,
    cfg: HwPanelConfig,
    put: Callable[[Command], None],
) -> tuple[bool, HwPanelConfig | None]:
    """Processa comandos de experiência (ToggleOsd, RgbOff, SetProfile, SaveProfile).

    Função pura e defensiva projetada para integração em ``HwPanelOrchestrator.apply_command()``.
    Retorna ``(sucesso, novo_config_ou_None)``.
    """
    try:
        if isinstance(cmd, ToggleOsd):
            next_enabled = not bool(cfg.enable_osd)
            put(SetOsdEnabled(enabled=next_enabled))
            return True, dataclasses.replace(cfg, enable_osd=next_enabled)

        if isinstance(cmd, RgbOff):
            put(SetRgbMode(mode="off"))
            updated_rgb = {
                "linked": bool(cfg.rgb.get("linked", False)),
                "gpu": {**dict(cfg.rgb.get("gpu", {})), "mode": "off"},
                "ram": {**dict(cfg.rgb.get("ram", {})), "mode": "off"},
            }
            return True, dataclasses.replace(cfg, rgb_mode="off", rgb=updated_rgb)

        if isinstance(cmd, SetProfile):
            name = cmd.name
            if not isinstance(name, str) or not name.strip():
                logger.warning("Comando SetProfile rejeitado: nome inválido (%r).", name)
                return False, None
            profile = get_profile(cfg, name)
            if profile is None:
                logger.warning("Comando SetProfile rejeitado: perfil '%s' não encontrado.", name)
                return False, None
            ok, _reason = validate_profile(profile)
            if not ok:
                return False, None
            for sub_cmd in profile_to_commands(profile):
                put(sub_cmd)
            return True, dataclasses.replace(cfg, active_profile=name)

        if isinstance(cmd, SaveProfile):
            raw_name = cmd.name
            if not isinstance(raw_name, str) or not raw_name.strip():
                logger.warning("Comando SaveProfile rejeitado: nome vazio/inválido (%r).", raw_name)
                return False, None
            name = raw_name.strip()
            new_profile = snapshot_to_profile(cfg)
            updated_profiles = {k: dict(v) for k, v in cfg.profiles.items()}
            updated_profiles[name] = new_profile
            new_cfg = dataclasses.replace(
                cfg,
                profiles=updated_profiles,
                active_profile=name,
            )
            put(SaveConfig())
            return True, new_cfg

        return False, None
    except Exception as exc:
        logger.error("Erro defensivo ao processar comando de experiência %r: %s", cmd, exc)
        return False, None


__all__ = [
    "PROFILE_VALID_KEYS",
    "get_profile",
    "handle_experience_command",
    "list_profiles",
    "profile_to_commands",
    "snapshot_to_profile",
    "validate_profile",
]
