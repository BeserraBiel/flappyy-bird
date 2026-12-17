"""Funções puras de rastreamento de mín/máx da sessão e filtro/busca da árvore Hardware."""

from __future__ import annotations

import math
from collections.abc import Sequence

from .models import HardwareNode, SensorItem


class SessionMinMaxTracker:
    """Calcula e mantém valores mínimo e máximo por ID de sensor durante a sessão."""

    def __init__(self) -> None:
        self._bounds: dict[str, tuple[float, float]] = {}

    def reset(self) -> None:
        """Limpa todo o histórico de mínimo e máximo da sessão."""
        self._bounds.clear()

    def observe(self, sensor_id: str, value: float | None) -> tuple[float | None, float | None]:
        """Registra leitura atual e retorna ``(min_sessao, max_sessao)``."""
        if value is None or isinstance(value, bool) or not math.isfinite(value):
            prev = self._bounds.get(sensor_id)
            return (prev[0], prev[1]) if prev is not None else (None, None)

        v = float(value)
        prev = self._bounds.get(sensor_id)
        if prev is None:
            bounds = (v, v)
        else:
            bounds = (min(prev[0], v), max(prev[1], v))
        self._bounds[sensor_id] = bounds
        return bounds

    def apply_to_tree(self, nodes: Sequence[HardwareNode]) -> list[HardwareNode]:
        """Retorna nova árvore com ``min`` e ``max`` calculados pela sessão."""
        return [self._apply_node(n) for n in nodes]

    def _apply_node(self, node: HardwareNode) -> HardwareNode:
        updated_sensors: list[SensorItem] = []
        for s in node.sensors:
            s_min, s_max = self.observe(s.id, s.value)
            updated_sensors.append(
                SensorItem(
                    id=s.id,
                    name=s.name,
                    kind=s.kind,
                    value=s.value,
                    min=s_min if s_min is not None else s.min,
                    max=s_max if s_max is not None else s.max,
                    unit=s.unit,
                )
            )
        updated_children = tuple(self._apply_node(c) for c in node.children)
        return HardwareNode(
            id=node.id,
            name=node.name,
            hw_type=node.hw_type,
            sensors=tuple(updated_sensors),
            children=updated_children,
        )


def filter_hardware_tree(
    nodes: Sequence[HardwareNode],
    *,
    search_query: str = "",
    kind_filter: str = "all",
    hidden_ids: set[str] | frozenset[str] = frozenset(),
    show_hidden: bool = False,
) -> list[HardwareNode]:
    """Filtra árvore recursivamente por texto de busca, tipo de sensor e itens ocultos."""
    q = search_query.strip().lower()
    k = kind_filter.strip().lower()

    def _filter_node(node: HardwareNode) -> HardwareNode | None:
        if not show_hidden and node.id in hidden_ids:
            return None

        node_name_matches = bool(q) and (q in node.name.lower() or q in node.hw_type.lower())

        kept_sensors: list[SensorItem] = []
        for s in node.sensors:
            if not show_hidden and s.id in hidden_ids:
                continue
            if k not in ("", "all") and s.kind.lower() != k:
                continue
            if q and not node_name_matches and q not in s.name.lower():
                continue
            kept_sensors.append(s)

        kept_children: list[HardwareNode] = []
        for child in node.children:
            fc = _filter_node(child)
            if fc is not None:
                kept_children.append(fc)

        if not kept_sensors and not kept_children:
            if not q and k in ("", "all") and not node.sensors and not node.children:
                return node
            return None

        return HardwareNode(
            id=node.id,
            name=node.name,
            hw_type=node.hw_type,
            sensors=tuple(kept_sensors),
            children=tuple(kept_children),
        )

    out: list[HardwareNode] = []
    for n in nodes:
        fn = _filter_node(n)
        if fn is not None:
            out.append(fn)
    return out


def count_tree_sensors(node: HardwareNode) -> int:
    """Conta total de sensores no nó e em seus sub-nós."""
    return len(node.sensors) + sum(count_tree_sensors(c) for c in node.children)


def primary_node_summary(node: HardwareNode, temp_unit: str = "C") -> str:
    """Extrai um valor principal curto para exibir à direita da linha do dispositivo."""
    from .units import format_temp

    for s in node.sensors:
        if s.kind == "temperature" and s.value is not None:
            return format_temp(s.value, unit=temp_unit)
    for s in node.sensors:
        if s.kind == "load" and s.value is not None:
            return f"{s.value:.0f}%"
    for child in node.children:
        sub = primary_node_summary(child, temp_unit=temp_unit)
        if sub != "—":
            return sub
    return "—"
