"""Contrato congelado de comandos enviados da GUI para os workers via StateStore."""

from __future__ import annotations

from dataclasses import dataclass

VALID_RGB_MODES: tuple[str, ...] = ("off", "static", "temp_gradient")
VALID_RGB_TARGET_MODES: tuple[str, ...] = ("off", "static", "temp_gradient", "device_effect")
VALID_RGB_TARGETS: tuple[str, ...] = ("gpu", "ram")
VALID_BACKEND_NAMES: tuple[str, ...] = ("sensors", "rgb", "osd")
VALID_TEMP_UNITS: tuple[str, ...] = ("C", "F")


@dataclass(frozen=True)
class SetRgbMode:
    """Define o modo operacional do RGB: ``'off' | 'static' | 'temp_gradient'``."""

    mode: str


@dataclass(frozen=True)
class SetRgbColor:
    """Define a cor RGB fixa (cada canal inteiro entre 0 e 255)."""

    r: int
    g: int
    b: int


@dataclass(frozen=True)
class SetGradientRange:
    """Define os limites térmicos ``(t_min, t_max)`` em °C para o modo gradiente."""

    t_min: float
    t_max: float


@dataclass(frozen=True)
class SetOsdEnabled:
    """Habilita ou desabilita a escrita ativa no OSD do RTSS."""

    enabled: bool


@dataclass(frozen=True)
class SetOsdMetrics:
    """Define a tupla de métricas exibidas no OSD (ex.: ``('cpu_temp', 'gpu_temp')``)."""

    metrics: tuple[str, ...]


@dataclass(frozen=True)
class SetPollInterval:
    """Define o intervalo de leitura/atualização em segundos."""

    seconds: float


@dataclass(frozen=True)
class SaveConfig:
    """Persiste a configuração atual em ``%APPDATA%\\HwPanel\\config.json``."""


@dataclass(frozen=True)
class ResetConfig:
    """Restaura a configuração ativa para os valores padrão de fábrica."""


@dataclass(frozen=True)
class SetBackendEnabled:
    """Habilita ou desabilita individualmente um backend (``'sensors' | 'rgb' | 'osd'``)."""

    backend: str
    enabled: bool


@dataclass(frozen=True)
class SetOpenRgbSettings:
    """Atualiza o caminho do executável OpenRGB e a opção de inicialização conjunta."""

    path: str
    auto_launch: bool


@dataclass(frozen=True)
class SetUiSettings:
    """Atualiza preferências da interface (iniciar minimizado, bandeja, autostart)."""

    start_minimized: bool
    enable_tray: bool
    autostart_enabled: bool = False


@dataclass(frozen=True)
class ToggleOsd:
    """Alterna o estado ligado/desligado do OSD do RTSS."""


@dataclass(frozen=True)
class SetProfile:
    """Ativa um perfil salvo pelo nome (ex.: ``'Desktop'``, ``'Jogo'``)."""

    name: str


@dataclass(frozen=True)
class SaveProfile:
    """Grava o estado atual de RGB/OSD como perfil nomeado."""

    name: str


@dataclass(frozen=True)
class RgbOff:
    """Desliga imediatamente os LEDs RGB (modo ``'off'``)."""


@dataclass(frozen=True)
class SetTempUnit:
    """Define a unidade de exibição de temperatura: ``'C' | 'F'``."""

    unit: str


@dataclass(frozen=True)
class SetRgbTargetMode:
    """Define o modo RGB de um alvo específico (``'gpu' | 'ram'``)."""

    target: str
    mode: str  # "off" | "static" | "temp_gradient" | "device_effect"


@dataclass(frozen=True)
class SetRgbTargetColor:
    """Define a cor RGB fixa de um alvo específico (``'gpu' | 'ram'``)."""

    target: str
    r: int
    g: int
    b: int


@dataclass(frozen=True)
class SetRgbTargetGradient:
    """Define a faixa de gradiente térmico em °C para um alvo específico."""

    target: str
    t_min: float
    t_max: float


@dataclass(frozen=True)
class SetRgbTargetEffect:
    """Aplica um efeito nativo (vindo de ``list_devices()``) a um alvo específico."""

    target: str
    effect: str


@dataclass(frozen=True)
class SetRgbLink:
    """Liga ou desliga a sincronização GPU ↔ RAM (RAM espelha GPU)."""

    linked: bool


@dataclass(frozen=True)
class RefreshRgbDevices:
    """Solicita ao RgbWorker re-consultar dispositivos no OpenRGB SDK."""


@dataclass(frozen=True)
class SetFullTreeEnabled:
    """Ativa/desativa a coleta da árvore completa (somente enquanto a aba Hardware está aberta)."""

    enabled: bool


@dataclass(frozen=True)
class ResetMinMax:
    """Redefine os valores mínimos e máximos acumulados na sessão pelo SensorWorker."""


@dataclass(frozen=True)
class SetLhmExtraHardware:
    """Habilita ou desabilita coleta opcional de Armazenamento (Storage) e Rede (Network)."""

    enable_storage: bool
    enable_network: bool


@dataclass(frozen=True)
class SetHiddenHardwareIds:
    """Persiste a tupla de IDs de dispositivos/sensores ocultados na aba Hardware."""

    hidden_ids: tuple[str, ...]


@dataclass(frozen=True)
class SetAlertRules:
    """Atualiza regras de alertas (aviso/crítico) e opções de notificação."""

    rules: dict[str, dict[str, float | bool | str]]
    notify_tray: bool = False
    rgb_override: bool = False


@dataclass(frozen=True)
class SetTheme:
    """Define e persiste o tema visual: ``'system' | 'light' | 'dark'``."""

    theme: str


Command = (
    SetRgbMode
    | SetRgbColor
    | SetGradientRange
    | SetOsdEnabled
    | SetOsdMetrics
    | SetPollInterval
    | SaveConfig
    | ResetConfig
    | SetBackendEnabled
    | SetOpenRgbSettings
    | SetUiSettings
    | ToggleOsd
    | SetProfile
    | SaveProfile
    | RgbOff
    | SetTempUnit
    | SetRgbTargetMode
    | SetRgbTargetColor
    | SetRgbTargetGradient
    | SetRgbTargetEffect
    | SetRgbLink
    | RefreshRgbDevices
    | SetFullTreeEnabled
    | ResetMinMax
    | SetLhmExtraHardware
    | SetHiddenHardwareIds
    | SetAlertRules
    | SetTheme
)

__all__ = [
    "Command",
    "RefreshRgbDevices",
    "ResetConfig",
    "ResetMinMax",
    "RgbOff",
    "SaveConfig",
    "SaveProfile",
    "SetAlertRules",
    "SetBackendEnabled",
    "SetFullTreeEnabled",
    "SetGradientRange",
    "SetHiddenHardwareIds",
    "SetLhmExtraHardware",
    "SetOpenRgbSettings",
    "SetOsdEnabled",
    "SetOsdMetrics",
    "SetPollInterval",
    "SetProfile",
    "SetRgbColor",
    "SetRgbLink",
    "SetRgbMode",
    "SetRgbTargetColor",
    "SetRgbTargetEffect",
    "SetRgbTargetGradient",
    "SetRgbTargetMode",
    "SetTempUnit",
    "SetTheme",
    "SetUiSettings",
    "ToggleOsd",
    "VALID_BACKEND_NAMES",
    "VALID_RGB_MODES",
    "VALID_RGB_TARGETS",
    "VALID_RGB_TARGET_MODES",
    "VALID_TEMP_UNITS",
]
