"""Testes de integração do orquestrador headless HwPanel com backends Fake."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from app import (
    BackoffTracker,
    HwPanelOrchestrator,
    default_temp_to_color,
    enforce_admin_policy,
    format_osd_text,
    get_process_rss_bytes,
    main,
    select_rgb_temperature,
)
from core.config import HwPanelConfig, load_config
from core.interfaces import OsdBackend, RgbBackend, SensorBackend
from core.models import BackendStatus, Snapshot
from core.state import StateStore
from tests.fakes import (
    FakeOsd,
    FakeRgb,
    FakeSensors,
    build_fake_suite,
    make_default_snapshot,
)


def _wait_until(
    predicate: Callable[[], bool],
    *,
    timeout_s: float = 3.0,
    poll_s: float = 0.01,
    msg: str = "Condição não atingida dentro do timeout",
) -> None:
    """Aguarda até ``predicate()`` retornar ``True`` ou falha com ``AssertionError``."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(poll_s)
    assert predicate(), msg


def _fast_config(**overrides: object) -> HwPanelConfig:
    """Cria configuração com intervalos curtos para testes rápidos e determinísticos."""
    base: dict[str, object] = {
        "sensor_interval_s": 0.03,
        "rgb_interval_s": 0.03,
        "osd_interval_s": 0.03,
        "status_log_interval_s": 0.2,
        "backoff_schedule_s": (0.04, 0.08, 0.12),
        "require_admin": False,
    }
    base.update(overrides)
    return HwPanelConfig(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 1. Conformidade dos Fakes com o contrato congelado
# ---------------------------------------------------------------------------


def test_fakes_implement_frozen_protocols() -> None:
    """Garante que FakeSensors, FakeRgb e FakeOsd cumprem 100% os Protocols."""
    sensors, rgb, osd, _ = build_fake_suite()
    assert isinstance(sensors, SensorBackend)
    assert isinstance(rgb, RgbBackend)
    assert isinstance(osd, OsdBackend)


def test_fake_sensors_read_never_raises_on_failure() -> None:
    """Cumpre regra global: SensorBackend.read() nunca levanta exceção."""
    sensors = FakeSensors(fail_operation=True)
    snap = sensors.read()
    assert snap.cpu_temp is None
    assert snap.gpu_temp is None
    assert snap.ram_used_gb is None
    assert sensors.health().status in (BackendStatus.DISCONNECTED, BackendStatus.ERROR)


# ---------------------------------------------------------------------------
# 2. Configuração tipada (TOML, JSON, defaults e validações)
# ---------------------------------------------------------------------------


def test_config_missing_file_returns_safe_defaults(tmp_path: Path) -> None:
    """Retorna defaults seguros quando path=None ou arquivo inexistente."""
    assert load_config(None) == HwPanelConfig()

    missing = tmp_path / "nao_existe.toml"
    cfg = load_config(missing)
    assert cfg == HwPanelConfig()

    with pytest.raises(FileNotFoundError):
        load_config(missing, strict=True)


def test_config_load_toml_sectioned_and_flat(tmp_path: Path) -> None:
    """Carrega arquivo TOML seccionado convertendo tipos e tupla de backoff."""
    toml_file = tmp_path / "hwpanel.toml"
    toml_file.write_text(
        """
[general]
require_admin = false
status_log_interval_s = 15.0
backoff_schedule_s = [0.5, 1.5, 3.0]

[intervals]
sensors = 0.5
rgb = 0.75
osd = 1.25

[backends]
sensors = true
rgb = true
osd = false

[rgb]
temp_min = 35.0
temp_max = 80.0
temp_source = "gpu"
off_on_exit = false

[osd]
show_cpu_temp = true
show_gpu_clock = true
show_ram = false
separator = " / "
""",
        encoding="utf-8",
    )

    cfg = load_config(toml_file)
    assert cfg.require_admin is False
    assert cfg.status_log_interval_s == 15.0
    assert cfg.backoff_schedule_s == (0.5, 1.5, 3.0)
    assert cfg.sensor_interval_s == 0.5
    assert cfg.rgb_interval_s == 0.75
    assert cfg.osd_interval_s == 1.25
    assert cfg.enable_osd is False
    assert cfg.rgb_temp_min == 35.0
    assert cfg.rgb_temp_max == 80.0
    assert cfg.rgb_temp_source == "gpu"
    assert cfg.rgb_off_on_exit is False
    assert cfg.osd_show_gpu_clock is True
    assert cfg.osd_show_ram is False
    assert cfg.osd_separator == " / "


def test_config_load_json(tmp_path: Path) -> None:
    """Carrega arquivo JSON plano com validação completa de tipos."""
    json_file = tmp_path / "hwpanel.json"
    payload = {
        "sensor_interval_s": 2.0,
        "rgb_temp_min": 42.0,
        "rgb_temp_max": 90.0,
        "rgb_temp_source": "cpu",
        "require_admin": False,
        "backoff_schedule_s": [1, 2, 4, 8],
    }
    json_file.write_text(json.dumps(payload), encoding="utf-8")

    cfg = load_config(json_file)
    assert cfg.sensor_interval_s == 2.0
    assert cfg.rgb_temp_min == 42.0
    assert cfg.rgb_temp_max == 90.0
    assert cfg.rgb_temp_source == "cpu"
    assert cfg.require_admin is False
    assert cfg.backoff_schedule_s == (1.0, 2.0, 4.0, 8.0)


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"sensor_interval_s": 0.0},
        {"rgb_interval_s": -1.0},
        {"rgb_temp_min": 85.0, "rgb_temp_max": 85.0},
        {"rgb_temp_min": 90.0, "rgb_temp_max": 50.0},
        {"rgb_temp_source": "vrm_invalido"},
        {"backoff_schedule_s": ()},
        {"backoff_schedule_s": (1.0, -2.0)},
        {"openrgb_port": 70000},
    ],
)
def test_config_rejects_invalid_values(bad_kwargs: dict[str, object]) -> None:
    """Rejeita parâmetros fora das faixas seguras."""
    with pytest.raises(ValueError):
        HwPanelConfig(**bad_kwargs)  # type: ignore[arg-type]


def test_config_rejects_non_bool_and_unknown_keys() -> None:
    """Evita armadilha bool('false') == True e chaves desconhecidas."""
    with pytest.raises(ValueError, match="Campo booleano"):
        HwPanelConfig.from_dict({"require_admin": "false"})

    with pytest.raises(ValueError, match="desconhecida"):
        HwPanelConfig.from_dict({"chave_inexistente": 123})


# ---------------------------------------------------------------------------
# 3. Verificação de privilégio Administrador e RSS Win32
# ---------------------------------------------------------------------------


def test_enforce_admin_policy_variants() -> None:
    """Valida bloqueio quando require_admin=True e degradação quando permitido."""
    strict_cfg = HwPanelConfig(require_admin=True)
    relaxed_cfg = HwPanelConfig(require_admin=False)

    with pytest.raises(PermissionError):
        enforce_admin_policy(strict_cfg, admin_checker=lambda: False)

    assert enforce_admin_policy(strict_cfg, admin_checker=lambda: True) is True
    assert (
        enforce_admin_policy(strict_cfg, allow_non_admin=True, admin_checker=lambda: False) is False
    )
    assert enforce_admin_policy(strict_cfg, use_fakes=True, admin_checker=lambda: False) is False
    assert enforce_admin_policy(relaxed_cfg, admin_checker=lambda: False) is False


def test_win32_process_rss_bytes_returns_positive_memory() -> None:
    """Valida leitura real do Working Set (RSS) no Windows via ctypes stdlib."""
    rss = get_process_rss_bytes()
    assert rss > 1024 * 1024  # > 1 MB


# ---------------------------------------------------------------------------
# 4. Lógica pura: Backoff, Gradiente Térmico e Formatação OSD resiliente
# ---------------------------------------------------------------------------


def test_backoff_tracker_escalation_and_reset() -> None:
    """Escala 1s -> 2s -> 5s -> 10s (teto) e reseta após sucesso."""
    tracker = BackoffTracker((1.0, 2.0, 5.0, 10.0))
    assert tracker.next_delay() == 1.0
    assert tracker.next_delay() == 2.0
    assert tracker.next_delay() == 5.0
    assert tracker.next_delay() == 10.0
    assert tracker.next_delay() == 10.0
    tracker.reset()
    assert tracker.attempt == 0
    assert tracker.next_delay() == 1.0


def test_default_temp_to_color_and_source_selection() -> None:
    """Valida extremos frio/quente do gradiente térmico e seleção de fonte."""
    assert default_temp_to_color(30.0, 40.0, 85.0) == (0, 0, 255)
    assert default_temp_to_color(40.0, 40.0, 85.0) == (0, 0, 255)
    assert default_temp_to_color(85.0, 40.0, 85.0) == (255, 0, 0)
    assert default_temp_to_color(100.0, 40.0, 85.0) == (255, 0, 0)
    assert default_temp_to_color(math.nan, 40.0, 85.0) == (0, 0, 255)

    mid_r, mid_g, mid_b = default_temp_to_color(62.5, 40.0, 85.0)
    assert 126 <= mid_r <= 129
    assert mid_g == 0
    assert 126 <= mid_b <= 129

    snap = make_default_snapshot()
    assert select_rgb_temperature(snap, "max") == 62.0
    assert select_rgb_temperature(snap, "cpu") == 55.0
    assert select_rgb_temperature(snap, "gpu") == 62.0
    assert select_rgb_temperature(snap, "gpu_hotspot") == 74.0
    assert select_rgb_temperature(None, "max") is None


def test_format_osd_text_full_and_partial_none_snapshots() -> None:
    """Formata métricas completas e trata campos None/NaN como 'N/A' sem quebrar."""
    cfg = HwPanelConfig()
    full_snap = make_default_snapshot()
    assert format_osd_text(full_snap, cfg) == "CPU 55C 25% | GPU 62C (HS 74C) 80% | RAM 12.4GB"

    partial_snap = Snapshot(
        ts=1.0,
        cpu_temp=None,
        cpu_load=33.2,
        cpu_power=None,
        gpu_temp=68.4,
        gpu_hotspot=None,
        gpu_load=math.nan,
        gpu_clock=None,
        gpu_power=None,
        ram_used_gb=None,
    )
    assert format_osd_text(partial_snap, cfg) == "CPU N/A 33% | GPU 68C (HS N/A) N/A | RAM N/A"
    assert format_osd_text(None, cfg) == "CPU N/A N/A | GPU N/A (HS N/A) N/A | RAM N/A"


# ---------------------------------------------------------------------------
# 5. Integração do Orquestrador: Pipeline, Deduplicação, Shutdown e Resiliência
# ---------------------------------------------------------------------------


def test_orchestrator_reverse_shutdown_order_and_single_sensor_thread() -> None:
    """Prova ordem inversa ['osd', 'rgb', 'sensors'] e afinidade de thread única em sensores."""
    sensors, rgb, osd, shutdown_log = build_fake_suite()
    rgb.fail_set_off = True  # Prova que falha em set_off() não quebra close() nem a ordem!
    state = StateStore()
    orch = HwPanelOrchestrator(
        config=_fast_config(),
        state_store=state,
        sensor_backend=sensors,
        rgb_backend=rgb,
        osd_backend=osd,
    )

    orch.start()
    try:
        _wait_until(
            lambda: (
                state.get_health("sensors") is not None
                and state.get_health("sensors").status == BackendStatus.OK  # type: ignore[union-attr]
                and state.get_health("rgb") is not None
                and state.get_health("rgb").status == BackendStatus.OK  # type: ignore[union-attr]
                and state.get_health("osd") is not None
                and state.get_health("osd").status == BackendStatus.OK  # type: ignore[union-attr]
                and osd.update_calls >= 1
            ),
            msg="Todos os 3 workers deveriam atingir status OK",
        )
    finally:
        report = orch.stop()

    assert shutdown_log == ["osd", "rgb", "sensors"]
    assert len(sensors.thread_ids) == 1
    assert report.initial_rss_bytes > 0
    assert report.final_rss_bytes > 0


def test_rgb_worker_deduplicates_identical_colors() -> None:
    """Mesma temperatura por vários ciclos -> set_color() enviado apenas 1 vez."""
    sensors, rgb, osd, _ = build_fake_suite()
    sensors.set_temperatures(cpu_temp=40.0, gpu_temp=40.0)
    orch = HwPanelOrchestrator(
        config=_fast_config(sensor_interval_s=0.02, rgb_interval_s=0.02),
        sensor_backend=sensors,
        rgb_backend=rgb,
        osd_backend=osd,
    )

    orch.start()
    try:
        _wait_until(lambda: rgb.set_color_calls >= 1)
        # Deixa rodar múltiplos ciclos mantendo 40°C constantes
        time.sleep(0.15)
        assert rgb.set_color_calls == 1
        assert rgb.color_history == [(0, 0, 255)]

        # Muda temperatura para 85°C -> deve enviar nova cor 1 única vez
        sensors.set_temperatures(cpu_temp=85.0, gpu_temp=85.0)
        _wait_until(lambda: rgb.set_color_calls >= 2)
        time.sleep(0.15)
        assert rgb.set_color_calls == 2
        assert rgb.color_history == [(0, 0, 255), (255, 0, 0)]
    finally:
        orch.stop()


def test_osd_worker_resilient_with_partial_snapshot_in_pipeline() -> None:
    """Snapshot parcial vindo de FakeSensors gera texto com 'N/A' no FakeOsd sem erro."""
    partial = Snapshot(
        ts=time.time(),
        cpu_temp=None,
        cpu_load=50.0,
        cpu_power=None,
        gpu_temp=70.0,
        gpu_hotspot=None,
        gpu_load=95.0,
        gpu_clock=None,
        gpu_power=None,
        ram_used_gb=None,
    )
    sensors = FakeSensors(initial_snapshot=partial)
    rgb = FakeRgb()
    osd = FakeOsd()
    state = StateStore()

    orch = HwPanelOrchestrator(
        config=_fast_config(),
        state_store=state,
        sensor_backend=sensors,
        rgb_backend=rgb,
        osd_backend=osd,
    )
    orch.start()
    try:
        _wait_until(
            lambda: osd.last_text == "CPU N/A 50% | GPU 70C (HS N/A) 95% | RAM N/A",
            msg="OsdWorker deveria formatar campos None como N/A",
        )
        assert state.get_health("osd") is not None
        assert state.get_health("osd").status == BackendStatus.OK  # type: ignore[union-attr]
    finally:
        orch.stop()


def test_fault_isolation_and_recovery_each_backend_individually() -> None:
    """Derruba FakeRgb, FakeOsd e FakeSensors um por vez; prova isolamento e auto-recuperação."""
    sensors, rgb, osd, shutdown_log = build_fake_suite()
    state = StateStore()
    orch = HwPanelOrchestrator(
        config=_fast_config(
            sensor_interval_s=0.025,
            rgb_interval_s=0.025,
            osd_interval_s=0.025,
            backoff_schedule_s=(0.03, 0.06, 0.10),
        ),
        state_store=state,
        sensor_backend=sensors,
        rgb_backend=rgb,
        osd_backend=osd,
    )

    orch.start()
    try:
        _wait_until(
            lambda: (sensors.read_calls >= 2 and rgb.set_color_calls >= 1 and osd.update_calls >= 2)
        )

        # ------------------------------------------------------------------
        # Caso 1: Derrubar APENAS FakeRgb
        # ------------------------------------------------------------------
        rgb.disconnect("Queda simulada do OpenRGB")
        _wait_until(
            lambda: (
                state.get_health("rgb") is not None
                and state.get_health("rgb").status != BackendStatus.OK  # type: ignore[union-attr]
            )
        )
        sensors_reads_before = sensors.read_calls
        osd_updates_before = osd.update_calls
        rgb_connects_before = rgb.connect_calls

        _wait_until(
            lambda: (
                sensors.read_calls >= sensors_reads_before + 3
                and osd.update_calls >= osd_updates_before + 3
                and rgb.connect_calls >= rgb_connects_before + 1
            ),
            msg="Sensores e OSD devem continuar operando enquanto RGB tenta reconectar",
        )
        assert state.get_health("sensors").status == BackendStatus.OK  # type: ignore[union-attr]
        assert state.get_health("osd").status == BackendStatus.OK  # type: ignore[union-attr]

        rgb.recover()
        _wait_until(
            lambda: (
                state.get_health("rgb").status == BackendStatus.OK  # type: ignore[union-attr]
                and orch.rgb_worker is not None
                and orch.rgb_worker.reconnect_count >= 1
                and len(rgb.color_history) >= 2
            ),
            msg="FakeRgb deveria reconectar sozinho com backoff e reaplicar a cor",
        )

        # ------------------------------------------------------------------
        # Caso 2: Derrubar APENAS FakeOsd
        # ------------------------------------------------------------------
        osd.disconnect("Queda simulada do RTSS")
        _wait_until(
            lambda: state.get_health("osd").status != BackendStatus.OK  # type: ignore[union-attr]
        )
        sensors_reads_before = sensors.read_calls
        osd_opens_before = osd.open_calls
        sensors.set_temperatures(gpu_temp=85.0)

        _wait_until(
            lambda: (
                sensors.read_calls >= sensors_reads_before + 3
                and rgb.last_color == (255, 0, 0)
                and osd.open_calls >= osd_opens_before + 1
            ),
            msg="Sensores e RGB devem continuar operando enquanto OSD tenta reconectar",
        )
        assert state.get_health("sensors").status == BackendStatus.OK  # type: ignore[union-attr]
        assert state.get_health("rgb").status == BackendStatus.OK  # type: ignore[union-attr]

        osd_updates_at_drop = len(osd.text_history)
        osd.recover()
        _wait_until(
            lambda: (
                state.get_health("osd").status == BackendStatus.OK  # type: ignore[union-attr]
                and orch.osd_worker is not None
                and orch.osd_worker.reconnect_count >= 1
                and len(osd.text_history) > osd_updates_at_drop
            ),
            msg="FakeOsd deveria reconectar sozinho com backoff e retomar updates",
        )

        # ------------------------------------------------------------------
        # Caso 3: Derrubar APENAS FakeSensors
        # ------------------------------------------------------------------
        sensors.disconnect("Queda simulada do LHM")
        _wait_until(
            lambda: (
                state.get_health("sensors").status != BackendStatus.OK  # type: ignore[union-attr]
            )
        )
        osd_updates_before = len(osd.text_history)
        sensor_opens_before = sensors.open_calls

        _wait_until(
            lambda: (
                len(osd.text_history) >= osd_updates_before + 2
                and sensors.open_calls >= sensor_opens_before + 1
            ),
            msg="OSD e RGB devem permanecer vivos enquanto Sensores tenta reconectar",
        )
        assert state.get_health("rgb").status == BackendStatus.OK  # type: ignore[union-attr]
        assert state.get_health("osd").status == BackendStatus.OK  # type: ignore[union-attr]
        assert "N/A" in (osd.last_text or "")

        sensors.set_temperatures(cpu_temp=50.0, gpu_temp=60.0)
        sensors.recover()
        _wait_until(
            lambda: (
                state.get_health("sensors").status == BackendStatus.OK  # type: ignore[union-attr]
                and orch.sensor_worker is not None
                and orch.sensor_worker.reconnect_count >= 1
                and osd.last_text is not None
                and "GPU 60C" in osd.last_text
            ),
            msg="FakeSensors deveria reconectar sozinho e restaurar telemetria válida",
        )
    finally:
        report = orch.stop()

    assert shutdown_log == ["osd", "rgb", "sensors"]
    assert report.reconnects_by_backend["rgb"] >= 1
    assert report.reconnects_by_backend["osd"] >= 1
    assert report.reconnects_by_backend["sensors"] >= 1
    assert report.total_errors >= 3


def test_cli_main_headless_with_fakes_and_admin_exit_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercita o entrypoint CLI main() com --use-fakes e política require_admin."""
    fast_cfg_path = tmp_path / "fast.json"
    fast_cfg_path.write_text(
        json.dumps(
            {
                "sensor_interval_s": 0.03,
                "rgb_interval_s": 0.03,
                "osd_interval_s": 0.03,
                "status_log_interval_s": 0.08,
            }
        ),
        encoding="utf-8",
    )
    exit_ok = main(
        [
            "--headless",
            "--use-fakes",
            "--config",
            str(fast_cfg_path),
            "--duration",
            "0.22",
            "--log-level",
            "INFO",
        ]
    )
    assert exit_ok == 0

    strict_cfg_path = tmp_path / "strict.json"
    strict_cfg_path.write_text(json.dumps({"require_admin": True}), encoding="utf-8")
    monkeypatch.setattr("app.is_admin", lambda: False)
    exit_denied = main(["--headless", "--config", str(strict_cfg_path), "--duration", "0.05"])
    assert exit_denied == 2


def test_disabled_backends_and_custom_color_fn() -> None:
    """Respeita flags enable_* e permite injetar color_fn customizada (preparação Sync 2)."""
    sensors, rgb, osd, shutdown_log = build_fake_suite()
    state = StateStore()

    def custom_green_fn(temp: float, t_min: float, t_max: float) -> tuple[int, int, int]:
        assert t_min == 40.0 and t_max == 85.0
        return (0, 200 if temp > 50.0 else 50, 0)

    orch = HwPanelOrchestrator(
        config=_fast_config(enable_osd=False),
        state_store=state,
        sensor_backend=sensors,
        rgb_backend=rgb,
        osd_backend=osd,
        color_fn=custom_green_fn,
    )
    orch.start()
    try:
        _wait_until(lambda: rgb.last_color == (0, 200, 0))
        assert osd.open_calls == 0
        assert state.get_health("osd") is not None
        assert state.get_health("osd").status == BackendStatus.DISCONNECTED  # type: ignore[union-attr]
    finally:
        orch.stop()

    assert osd.release_calls == 0
    assert shutdown_log == ["rgb", "sensors"]


def test_startup_when_backends_initially_offline_then_recover() -> None:
    """Inicia com todos os serviços offline (fail_open=True) e recupera via backoff."""
    sensors, rgb, osd, shutdown_log = build_fake_suite()
    sensors.disconnect("Offline no boot")
    rgb.disconnect("Offline no boot")
    osd.disconnect("Offline no boot")
    state = StateStore()

    orch = HwPanelOrchestrator(
        config=_fast_config(backoff_schedule_s=(0.03, 0.05)),
        state_store=state,
        sensor_backend=sensors,
        rgb_backend=rgb,
        osd_backend=osd,
    )
    orch.start()
    try:
        _wait_until(
            lambda: (sensors.open_calls >= 1 and rgb.connect_calls >= 1 and osd.open_calls >= 1)
        )
        sensors.recover()
        rgb.recover()
        osd.recover()

        _wait_until(
            lambda: (
                state.get_health("sensors") is not None
                and state.get_health("sensors").status == BackendStatus.OK  # type: ignore[union-attr]
                and state.get_health("rgb") is not None
                and state.get_health("rgb").status == BackendStatus.OK  # type: ignore[union-attr]
                and state.get_health("osd") is not None
                and state.get_health("osd").status == BackendStatus.OK  # type: ignore[union-attr]
            ),
            msg="Todos os backends deveriam se conectar assim que os serviços subissem",
        )
    finally:
        report = orch.stop()

    assert shutdown_log == ["osd", "rgb", "sensors"]
    assert report.reconnects_by_backend == {"sensors": 1, "rgb": 1, "osd": 1}
