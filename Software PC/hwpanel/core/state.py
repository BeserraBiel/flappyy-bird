"""Armazenamento central thread-safe de telemetria, saúde, config e fila de comandos."""

from __future__ import annotations

import queue
import threading
from typing import Any

from .models import BackendHealth, HardwareNode, OverviewExtras, Snapshot


class StateStore:
    """Estado compartilhado thread-safe entre workers de backend e a GUI."""

    def __init__(self, max_queue_size: int = 0) -> None:
        self._lock = threading.RLock()
        self._snapshot: Snapshot | None = None
        self._health: dict[str, BackendHealth] = {}
        self._reconnect_counts: dict[str, int] = {}
        self._config: Any | None = None
        self._config_warning: str | None = None
        self._rgb_devices: list[dict[str, Any]] = []
        self._rgb_devices_by_target: dict[str, list[dict[str, Any]]] = {"gpu": [], "ram": []}
        self._rgb_color: tuple[int, int, int] | None = None
        self._rgb_target_colors: dict[str, tuple[int, int, int] | None] = {
            "gpu": None,
            "ram": None,
        }
        self._rgb_target_health: dict[str, BackendHealth] = {}
        self._hardware_tree: tuple[HardwareNode, ...] = ()
        self._overview_extras: OverviewExtras | None = None
        self._active_alerts: tuple[Any, ...] = ()
        self._alert_history: tuple[Any, ...] = ()
        self._hardware_focus_query: str | None = None
        self._is_admin: bool | None = None
        self.command_queue: queue.Queue[Any] = queue.Queue(maxsize=max_queue_size)

    def set_snapshot(self, snapshot: Snapshot) -> None:
        """Atualiza o último snapshot de telemetria."""
        with self._lock:
            self._snapshot = snapshot

    def get_snapshot(self) -> Snapshot | None:
        """Retorna o último snapshot registrado, ou None se ainda não houver leitura."""
        with self._lock:
            return self._snapshot

    def set_health(self, nome: str, health: BackendHealth) -> None:
        """Atualiza o estado de saúde de um backend identificado por ``nome``."""
        with self._lock:
            self._health[nome] = health

    def get_health(self, nome: str) -> BackendHealth | None:
        """Retorna o estado de saúde do backend ``nome``, ou None se não registrado."""
        with self._lock:
            return self._health.get(nome)

    def get_all_health(self) -> dict[str, BackendHealth]:
        """Retorna cópia rasa do mapa de saúde de todos os backends."""
        with self._lock:
            return dict(self._health)

    def set_reconnect_count(self, nome: str, count: int) -> None:
        """Atualiza o contador de reconexões bem-sucedidas de um backend."""
        with self._lock:
            self._reconnect_counts[nome] = max(0, int(count))

    def get_reconnect_count(self, nome: str) -> int:
        """Retorna o contador de reconexões de ``nome`` (0 se não registrado)."""
        with self._lock:
            return self._reconnect_counts.get(nome, 0)

    def get_all_reconnect_counts(self) -> dict[str, int]:
        """Retorna cópia do mapa de contadores de reconexão por backend."""
        with self._lock:
            return dict(self._reconnect_counts)

    def set_config(self, config: Any) -> None:
        """Publica o ``HwPanelConfig`` ativo (imutável) para leitura pela GUI."""
        with self._lock:
            self._config = config

    def get_config(self) -> Any | None:
        """Retorna o ``HwPanelConfig`` ativo, ou None se não publicado."""
        with self._lock:
            return self._config

    def set_config_warning(self, warning: str | None) -> None:
        """Registra aviso não-fatal de carregamento de config (ex.: fallback de JSON corrompido)."""
        with self._lock:
            self._config_warning = warning

    def get_config_warning(self) -> str | None:
        """Retorna eventual aviso de carregamento de configuração."""
        with self._lock:
            return self._config_warning

    def set_rgb_devices(self, devices: list[dict[str, Any]]) -> None:
        """Publica cópia da lista de dispositivos RGB detectados pelo backend."""
        with self._lock:
            self._rgb_devices = [dict(d) for d in devices]

    def get_rgb_devices(self) -> list[dict[str, Any]]:
        """Retorna cópia da lista de dispositivos RGB detectados."""
        with self._lock:
            return [dict(d) for d in self._rgb_devices]

    def set_rgb_color(self, color: tuple[int, int, int] | None) -> None:
        """Publica a última cor ``(r, g, b)`` aplicada nos LEDs (ou None se apagado/indefinido)."""
        with self._lock:
            self._rgb_color = color

    def get_rgb_color(self) -> tuple[int, int, int] | None:
        """Retorna a última cor ``(r, g, b)`` aplicada nos LEDs."""
        with self._lock:
            return self._rgb_color

    def set_rgb_devices_by_target(self, grouped: dict[str, list[dict[str, Any]]]) -> None:
        """Publica dispositivos RGB agrupados por alvo (``'gpu'`` e ``'ram'``)."""
        with self._lock:
            self._rgb_devices_by_target = {
                k: [dict(d) for d in v] for k, v in grouped.items()
            }

    def get_rgb_devices_by_target(self) -> dict[str, list[dict[str, Any]]]:
        """Retorna dispositivos RGB agrupados por alvo (``'gpu'`` e ``'ram'``)."""
        with self._lock:
            return {k: [dict(d) for d in v] for k, v in self._rgb_devices_by_target.items()}

    def set_rgb_target_color(self, target: str, color: tuple[int, int, int] | None) -> None:
        """Publica a última cor aplicada para o alvo ``target`` (``'gpu'`` ou ``'ram'``)."""
        with self._lock:
            self._rgb_target_colors[target] = color

    def get_rgb_target_colors(self) -> dict[str, tuple[int, int, int] | None]:
        """Retorna mapa da última cor aplicada por alvo."""
        with self._lock:
            return dict(self._rgb_target_colors)

    def set_rgb_target_health(self, target: str, health: BackendHealth) -> None:
        """Publica o estado de saúde isolado de um alvo RGB (``'gpu'`` ou ``'ram'``)."""
        with self._lock:
            self._rgb_target_health[target] = health

    def get_rgb_target_health(self) -> dict[str, BackendHealth]:
        """Retorna cópia do mapa de saúde isolada por alvo RGB."""
        with self._lock:
            return dict(self._rgb_target_health)

    def set_hardware_tree(self, nodes: list[HardwareNode] | tuple[HardwareNode, ...]) -> None:
        """Publica a árvore completa de dispositivos/sensores (aba Hardware)."""
        with self._lock:
            self._hardware_tree = tuple(nodes)

    def get_hardware_tree(self) -> tuple[HardwareNode, ...]:
        """Retorna a última árvore completa de hardware publicada."""
        with self._lock:
            return self._hardware_tree

    def set_overview_extras(self, extras: OverviewExtras) -> None:
        """Publica métricas complementares leves para os cartões do Overview."""
        with self._lock:
            self._overview_extras = extras

    def get_overview_extras(self) -> OverviewExtras | None:
        """Retorna as métricas complementares do Overview."""
        with self._lock:
            return self._overview_extras

    def set_alerts(self, active: list[Any], history: tuple[Any, ...] | list[Any]) -> None:
        """Publica lista de alertas ativos e histórico curto da sessão."""
        with self._lock:
            self._active_alerts = tuple(active)
            self._alert_history = tuple(history)

    def get_active_alerts(self) -> tuple[Any, ...]:
        """Retorna tupla de alertas ativos no momento."""
        with self._lock:
            return self._active_alerts

    def get_alert_history(self) -> tuple[Any, ...]:
        """Retorna tupla do histórico de alertas disparados na sessão."""
        with self._lock:
            return self._alert_history

    def request_hardware_focus(self, query: str) -> None:
        """Solicita que a aba Hardware filtre e expanda um dispositivo específico."""
        with self._lock:
            self._hardware_focus_query = query

    def pop_hardware_focus(self) -> str | None:
        """Consome e limpa eventual filtro solicitado por clique em cartão do Overview."""
        with self._lock:
            q = self._hardware_focus_query
            self._hardware_focus_query = None
            return q

    def set_is_admin(self, elevated: bool) -> None:
        """Publica se o processo atual está executando com privilégio de Administrador."""
        with self._lock:
            self._is_admin = bool(elevated)

    def get_is_admin(self) -> bool | None:
        """Retorna o status de elevação do processo (True/False/None)."""
        with self._lock:
            return self._is_admin

    def enqueue_command(self, command: Any) -> None:
        """Enfileira um comando imutável de ``core.commands`` para os workers."""
        self.command_queue.put(command)
