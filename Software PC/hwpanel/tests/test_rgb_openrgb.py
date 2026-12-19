"""Testes unitários e com mocks para o backend RGB (OpenRGB) e CLI rgb_test."""

import argparse
import logging
import socket
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

import pytest
from openrgb.utils import DeviceType, ModeColors, OpenRGBDisconnected, RGBColor

from backends.rgb_openrgb import FALLBACK_COLD_COLOR, HOT_COLOR, OpenRgbBackend, temp_to_color
from core.interfaces import RgbBackend
from core.models import BackendStatus
from tools import rgb_test


@dataclass
class FakeMode:
    """Modo RGB simulado compatível com ``openrgb.utils.ModeData``."""

    id: int
    name: str
    color_mode: Any = ModeColors.PER_LED


@dataclass
class FakeDevice:
    """Dispositivo OpenRGB simulado para testes determinísticos sem rede."""

    name: str
    type: DeviceType
    modes: list[FakeMode] = field(default_factory=list)
    active_mode: int = 0
    id: int = 0
    colors: list[RGBColor] = field(default_factory=list)
    applied_colors: list[RGBColor] = field(default_factory=list)
    mode_history: list[str | int] = field(default_factory=list)
    restored_colors_history: list[list[RGBColor]] = field(default_factory=list)
    set_color_error: Exception | None = None
    set_mode_error: Exception | None = None

    def set_mode(self, mode: str | int) -> None:
        if self.set_mode_error is not None:
            raise self.set_mode_error
        self.mode_history.append(mode)
        if isinstance(mode, int):
            self.active_mode = mode
            return
        for idx, m in enumerate(self.modes):
            if m.name.lower() == mode.lower():
                self.active_mode = idx
                return
        raise ValueError(f"Modo {mode!r} inexistente em {self.name!r}")

    def set_color(self, color: RGBColor) -> None:
        if self.set_color_error is not None:
            raise self.set_color_error
        self.applied_colors.append(color)

    def set_colors(self, colors: list[RGBColor]) -> None:
        self.restored_colors_history.append(list(colors))


class FakeSocket:
    """Socket falso para inspecionar configuração local de timeout."""

    def __init__(self) -> None:
        self.timeout: float | None = None

    def settimeout(self, value: float | None) -> None:
        self.timeout = value


class FakeComms:
    """Camada de rede falsa do ``OpenRGBClient``."""

    def __init__(self) -> None:
        self.sock = FakeSocket()


class FakeOpenRGBClient:
    """Cliente OpenRGB falso injetável via ``client_factory``."""

    def __init__(self, devices: list[FakeDevice]) -> None:
        self.devices = devices
        self.comms = FakeComms()
        self.disconnected = False
        self.update_calls = 0
        self.update_error: Exception | None = None

    def update(self) -> None:
        self.update_calls += 1
        if self.update_error is not None:
            raise self.update_error

    def disconnect(self) -> None:
        self.disconnected = True


class FakeClock:
    """Relógio monotônico e epoch controlável para testes de backoff sem sleep."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now + 1_700_000_000.0

    def advance(self, seconds: float) -> None:
        self.now += seconds


# ---------------------------------------------------------------------------
# Testes de temp_to_color (função pura)
# ---------------------------------------------------------------------------


def test_temp_to_color_below_and_at_tmin() -> None:
    """Temperaturas <= t_min devem retornar azul puro (0, 0, 255)."""
    assert temp_to_color(-20.0) == (0, 0, 255)
    assert temp_to_color(0.0) == (0, 0, 255)
    assert temp_to_color(39.99) == (0, 0, 255)
    assert temp_to_color(40.0) == (0, 0, 255)
    assert temp_to_color(float("-inf")) == (0, 0, 255)


def test_temp_to_color_above_and_at_tmax() -> None:
    """Temperaturas >= t_max devem retornar vermelho puro (255, 0, 0)."""
    assert temp_to_color(85.0) == (255, 0, 0)
    assert temp_to_color(85.01) == (255, 0, 0)
    assert temp_to_color(110.0) == (255, 0, 0)
    assert temp_to_color(float("inf")) == HOT_COLOR


def test_temp_to_color_midpoint() -> None:
    """Ponto médio exato entre t_min e t_max deve equilibrar R e B em (128, 0, 128)."""
    assert temp_to_color(62.5, t_min=40.0, t_max=85.0) == (128, 0, 128)
    assert temp_to_color(50.0, t_min=0.0, t_max=100.0) == (128, 0, 128)


def test_temp_to_color_none_and_nan_fallback() -> None:
    """Valores ausentes (None ou NaN) devem retornar fallback seguro documentado."""
    assert temp_to_color(None) == FALLBACK_COLD_COLOR
    assert temp_to_color(float("nan")) == FALLBACK_COLD_COLOR


@pytest.mark.parametrize(
    ("t_min", "t_max"),
    [
        (85.0, 85.0),
        (90.0, 40.0),
        (float("nan"), 85.0),
        (40.0, float("nan")),
        (float("-inf"), 85.0),
        (40.0, float("inf")),
    ],
)
def test_temp_to_color_invalid_bounds_raise_value_error(t_min: float, t_max: float) -> None:
    """Limites térmicos inválidos (t_max <= t_min ou não finitos) levantam ValueError."""
    with pytest.raises(ValueError, match="Limites térmicos inválidos"):
        temp_to_color(50.0, t_min=t_min, t_max=t_max)


def test_temp_to_color_monotonicity_across_range() -> None:
    """Canal R deve crescer monotonicamente e canal B decrescer monotonicamente."""
    samples = [35.0 + i * 0.5 for i in range(111)]  # 35.0 .. 90.0 °C
    colors = [temp_to_color(t, t_min=40.0, t_max=85.0) for t in samples]

    for r, g, b in colors:
        assert isinstance(r, int) and 0 <= r <= 255
        assert g == 0
        assert isinstance(b, int) and 0 <= b <= 255

    reds = [c[0] for c in colors]
    blues = [c[2] for c in colors]
    assert reds == sorted(reds)
    assert blues == sorted(blues, reverse=True)
    assert reds[0] == 0 and reds[-1] == 255
    assert blues[0] == 255 and blues[-1] == 0


# ---------------------------------------------------------------------------
# Testes de OpenRgbBackend com mocks
# ---------------------------------------------------------------------------


def _build_standard_devices() -> tuple[FakeDevice, FakeDevice, FakeDevice]:
    """Cria trio padrão (MOTHERBOARD MSI B450, DRAM XPG D35, GPU Gigabyte RX 7600)."""
    mobo = FakeDevice(
        id=0,
        name="MSI B450 TOMAHAWK",
        type=DeviceType.MOTHERBOARD,
        modes=[FakeMode(0, "Rainbow", ModeColors.NONE), FakeMode(1, "Direct")],
        active_mode=0,
    )
    dram = FakeDevice(
        id=1,
        name="XPG SPECTRIX D35G",
        type=DeviceType.DRAM,
        modes=[FakeMode(0, "Rainbow", ModeColors.NONE), FakeMode(1, "Direct")],
        active_mode=0,
    )
    gpu = FakeDevice(
        id=2,
        name="Gigabyte Radeon RX 7600",
        type=DeviceType.GPU,
        modes=[
            FakeMode(0, "Breathing", ModeColors.NONE),
            FakeMode(1, "Static", ModeColors.MODE_SPECIFIC),
        ],
        active_mode=0,
    )
    return mobo, dram, gpu


def test_protocol_conformance_and_socket_timeout_isolation() -> None:
    """OpenRgbBackend satisfaz RgbBackend e configura timeout sem afetar o global."""
    mobo, dram, gpu = _build_standard_devices()
    fake_client = FakeOpenRGBClient([mobo, dram, gpu])

    prev_global_timeout = socket.getdefaulttimeout()
    backend = OpenRgbBackend(
        socket_timeout=3.25,
        register_atexit=False,
        client_factory=lambda **_: fake_client,
    )
    assert isinstance(backend, RgbBackend)
    assert backend.health().status == BackendStatus.STARTING

    backend.connect()

    assert socket.getdefaulttimeout() == prev_global_timeout
    assert fake_client.comms.sock.timeout == 3.25
    assert backend.health().status == BackendStatus.OK
    assert backend.health().last_ok_ts is not None
    backend.close()


def test_filters_only_dram_and_gpu_ignoring_motherboard(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """MOTHERBOARD nunca deve ser alterada; apenas DRAM e GPU recebem modo e cor."""
    mobo, dram, gpu = _build_standard_devices()
    mouse = FakeDevice(
        id=3,
        name="Gaming Mouse",
        type=DeviceType.MOUSE,
        modes=[FakeMode(0, "Direct")],
        active_mode=0,
    )
    fake_client = FakeOpenRGBClient([mobo, dram, gpu, mouse])

    backend = OpenRgbBackend(
        register_atexit=False,
        client_factory=lambda **_: fake_client,
    )

    with caplog.at_level(logging.WARNING):
        backend.connect()
        backend.set_color(300, -10, 128)  # testa clamp 0..255 simultaneamente

    expected_color = RGBColor(255, 0, 128)
    assert dram.applied_colors == [expected_color]
    assert gpu.applied_colors == [expected_color]
    assert dram.mode_history == ["Direct"]
    # GPU não possui modo Direct, portanto deve fazer fallback documentado para Static com warning
    assert gpu.mode_history == ["Static"]
    assert any("fallback" in rec.message.lower() for rec in caplog.records)

    # Placa-mãe e mouse intocados
    assert mobo.applied_colors == []
    assert mobo.mode_history == []
    assert mouse.applied_colors == []
    assert mouse.mode_history == []

    # Segunda chamada set_color não reenvia set_mode desnecessariamente
    backend.set_color(10, 20, 30)
    assert dram.mode_history == ["Direct"]
    assert gpu.mode_history == ["Static"]
    assert dram.applied_colors[-1] == RGBColor(10, 20, 30)
    assert gpu.applied_colors[-1] == RGBColor(10, 20, 30)

    backend.close()
    assert mobo.mode_history == []


def test_per_device_failure_isolation_on_set_color_and_set_off() -> None:
    """Exceção na GPU não impede atualização da DRAM e reporta BackendStatus.ERROR."""
    mobo, dram, gpu = _build_standard_devices()
    gpu.set_color_error = RuntimeError("Timeout de escrita I2C na GPU")
    fake_client = FakeOpenRGBClient([mobo, dram, gpu])

    backend = OpenRgbBackend(
        register_atexit=False,
        client_factory=lambda **_: fake_client,
    )
    backend.connect()

    # Não pode levantar exceção
    backend.set_color(255, 64, 0)

    assert dram.applied_colors == [RGBColor(255, 64, 0)]
    assert gpu.applied_colors == []
    assert mobo.applied_colors == []
    health = backend.health()
    assert health.status == BackendStatus.ERROR
    assert "Gigabyte Radeon RX 7600" in health.message
    assert health.last_ok_ts is not None

    # set_off também isola falha por dispositivo
    backend.set_off()
    assert dram.applied_colors[-1] == RGBColor(0, 0, 0)
    assert backend.health().status == BackendStatus.ERROR

    # Quando a GPU se recupera, health volta para OK
    gpu.set_color_error = None
    backend.set_off()
    assert gpu.applied_colors == [RGBColor(0, 0, 0)]
    assert backend.health().status == BackendStatus.OK

    backend.close()


def test_auto_reconnect_with_stepped_backoff_1_2_5_10s() -> None:
    """Valida backoff escalonado (1s, 2s, 5s, 10s) após queda e reconexão automática."""
    clock = FakeClock(start=500.0)
    mobo1, dram1, gpu1 = _build_standard_devices()
    client_v1 = FakeOpenRGBClient([mobo1, dram1, gpu1])

    mobo2, dram2, gpu2 = _build_standard_devices()
    client_v2 = FakeOpenRGBClient([mobo2, dram2, gpu2])

    server_online = True
    current_client = client_v1
    factory_attempts: list[float] = []

    def factory(**kwargs: Any) -> FakeOpenRGBClient:
        assert kwargs["name"] == "HwPanel"
        factory_attempts.append(clock.monotonic())
        if not server_online:
            raise ConnectionRefusedError("Servidor OpenRGB SDK offline")
        return current_client

    backend = OpenRgbBackend(
        register_atexit=False,
        client_factory=factory,
        monotonic_fn=clock.monotonic,
        time_fn=clock.time,
    )

    # 1. Conexão inicial em t=500.0 -> OK
    backend.connect()
    assert backend.health().status == BackendStatus.OK
    assert factory_attempts == [500.0]

    # 2. Servidor cai durante set_color em t=510.0 -> DISCONNECTED + backoff de 1s (511.0)
    clock.advance(10.0)  # t=510.0
    server_online = False
    dram1.set_color_error = OpenRGBDisconnected("Socket encerrado pelo servidor")
    gpu1.set_color_error = OpenRGBDisconnected("Socket encerrado pelo servidor")

    backend.set_color(255, 0, 0)
    assert backend.health().status == BackendStatus.DISCONNECTED
    assert client_v1.disconnected is True

    # Antes de 1.0s (t=510.5): respeita backoff, sem chamar factory
    clock.advance(0.5)  # t=510.5
    backend.set_color(255, 0, 0)
    assert len(factory_attempts) == 1

    # Em +1.0s (t=511.0): tenta reconectar e falha -> backoff escala para 2s (513.0)
    clock.advance(0.5)  # t=511.0
    backend.set_color(255, 0, 0)
    assert factory_attempts[-1] == 511.0
    assert backend.health().status == BackendStatus.DISCONNECTED

    # Antes de +2.0s (t=512.9): bloqueado pelo backoff de 2s
    clock.advance(1.9)  # t=512.9
    backend.set_off()
    assert len(factory_attempts) == 2

    # Em +2.0s (t=513.0): tenta e falha -> backoff escala para 5s (518.0)
    clock.advance(0.1)  # t=513.0
    assert backend.list_devices() == []
    assert factory_attempts[-1] == 513.0

    # Antes de +5.0s (t=517.9): bloqueado pelo backoff de 5s
    clock.advance(4.9)  # t=517.9
    backend.connect()
    assert len(factory_attempts) == 3

    # Em +5.0s (t=518.0): tenta e falha -> backoff escala para 10s (528.0)
    clock.advance(0.1)  # t=518.0
    backend.set_color(0, 0, 255)
    assert factory_attempts[-1] == 518.0

    # Antes de +10.0s (t=527.9): bloqueado pelo backoff de 10s
    clock.advance(9.9)  # t=527.9
    backend.set_color(0, 0, 255)
    assert len(factory_attempts) == 4

    # Em +10.0s (t=528.0): tenta e falha -> teto continua em 10s (538.0)
    clock.advance(0.1)  # t=528.0
    backend.set_color(0, 0, 255)
    assert factory_attempts[-1] == 528.0

    clock.advance(9.9)  # t=537.9 (ainda dentro do teto de 10s)
    backend.set_color(0, 0, 255)
    assert len(factory_attempts) == 5

    # 3. Servidor OpenRGB reabre antes de t=538.0!
    server_online = True
    current_client = client_v2
    clock.advance(0.1)  # t=538.0

    backend.set_color(0, 128, 255)
    assert factory_attempts[-1] == 538.0
    assert backend.health().status == BackendStatus.OK
    assert dram2.applied_colors == [RGBColor(0, 128, 255)]
    assert gpu2.applied_colors == [RGBColor(0, 128, 255)]
    assert mobo2.applied_colors == []

    backend.close()


def test_list_devices_set_off_and_safe_mode_restoration_on_close() -> None:
    """Valida contrato de list_devices(), set_off() e restauração idempotente no close()."""
    mobo, dram, gpu = _build_standard_devices()
    # Inicialmente DRAM está em Rainbow (idx 0) e GPU está em Breathing (idx 0)
    fake_client = FakeOpenRGBClient([mobo, dram, gpu])

    backend = OpenRgbBackend(
        restore_on_close=True,
        register_atexit=False,
        client_factory=lambda **_: fake_client,
    )
    backend.connect()

    listed = backend.list_devices()
    assert len(listed) == 3
    assert listed[0] == {
        "name": "MSI B450 TOMAHAWK",
        "type": "MOTHERBOARD",
        "modes": ["Rainbow", "Direct"],
        "active_mode": "Rainbow",
    }
    assert listed[1] == {
        "name": "XPG SPECTRIX D35G",
        "type": "DRAM",
        "modes": ["Rainbow", "Direct"],
        "active_mode": "Rainbow",
    }
    assert listed[2] == {
        "name": "Gigabyte Radeon RX 7600",
        "type": "GPU",
        "modes": ["Breathing", "Static"],
        "active_mode": "Breathing",
    }

    # Aplica cor e depois desliga LEDs
    backend.set_color(200, 50, 50)
    backend.set_off()

    assert dram.applied_colors == [RGBColor(200, 50, 50), RGBColor(0, 0, 0)]
    assert gpu.applied_colors == [RGBColor(200, 50, 50), RGBColor(0, 0, 0)]
    assert mobo.applied_colors == []

    # No close(), DRAM volta para Rainbow e GPU volta para Breathing; MOTHERBOARD intocada
    backend.close()
    assert dram.mode_history[-1] == "Rainbow"
    assert gpu.mode_history[-1] == "Breathing"
    assert mobo.mode_history == []
    assert fake_client.disconnected is True
    assert backend.health().status == BackendStatus.DISCONNECTED

    # Segunda chamada ao close() deve ser idempotente e não repetir comandos
    dram_modes_count = len(dram.mode_history)
    backend.close()
    assert len(dram.mode_history) == dram_modes_count


def test_close_tolerates_restoration_error_and_still_disconnects() -> None:
    """Se um dispositivo falhar ao restaurar modo no close(), o outro restaura e desconecta."""
    mobo, dram, gpu = _build_standard_devices()
    fake_client = FakeOpenRGBClient([mobo, dram, gpu])

    backend = OpenRgbBackend(
        restore_on_close=True,
        register_atexit=False,
        client_factory=lambda **_: fake_client,
    )
    backend.connect()
    backend.set_color(0, 0, 255)

    # Simula falha ao restaurar modo apenas na DRAM
    dram.set_mode_error = RuntimeError("Falha SMBus no close")
    backend.close()

    # GPU ainda foi restaurada e o cliente foi desconectado sem levantar exceção
    assert gpu.mode_history[-1] == "Breathing"
    assert fake_client.disconnected is True


# ---------------------------------------------------------------------------
# Testes da CLI tools/rgb_test.py
# ---------------------------------------------------------------------------


def test_cli_parse_hex_color() -> None:
    """Aceita formatos RRGGBB e #RRGGBB e rejeita entradas malformadas."""
    assert rgb_test.parse_hex_color("ff0000") == (255, 0, 0)
    assert rgb_test.parse_hex_color("#00ff80") == (0, 255, 128)
    assert rgb_test.parse_hex_color("  #123456 ") == (0x12, 0x34, 0x56)

    with pytest.raises(argparse.ArgumentTypeError):
        rgb_test.parse_hex_color("xyz123")
    with pytest.raises(argparse.ArgumentTypeError):
        rgb_test.parse_hex_color("fff")


def test_cli_handles_offline_server_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    """Quando o servidor OpenRGB está offline, a CLI exibe diagnóstico limpo sem traceback."""
    with patch.object(
        rgb_test,
        "OpenRgbBackend",
        side_effect=lambda **kw: OpenRgbBackend(
            register_atexit=False,
            client_factory=lambda **_: (_ for _ in ()).throw(
                ConnectionRefusedError("Conexão recusada")
            ),
            **kw,
        ),
    ):
        rc_list = rgb_test.main(["--list"])
        out_list = capsys.readouterr().out
        assert rc_list == 1
        assert "[DIAGNÓSTICO]" in out_list
        assert "Traceback" not in out_list

        rc_demo = rgb_test.main(["--gradient-demo", "--step-delay", "0"])
        out_demo = capsys.readouterr().out
        assert rc_demo == 1
        assert "40.0 °C" in out_demo
        assert "85.0 °C" in out_demo
        assert "[DIAGNÓSTICO]" in out_demo
