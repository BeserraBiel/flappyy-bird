"""Interfaces (Protocols) congeladas para os backends do HwPanel."""

from typing import Protocol, runtime_checkable

from .models import BackendHealth, HardwareNode, Snapshot


@runtime_checkable
class SensorBackend(Protocol):
    """Contrato para backend de sensores térmicos, carga, consumo e árvore completa."""

    def open(self) -> None: ...
    def read(self) -> Snapshot: ...  # nunca levanta; campos ausentes = None
    def read_all(self) -> list[HardwareNode]: ...  # árvore completa sob demanda
    def close(self) -> None: ...
    def health(self) -> BackendHealth: ...


@runtime_checkable
class RgbBackend(Protocol):
    """Contrato para backend de iluminação RGB."""

    def connect(self) -> None: ...
    def list_devices(self) -> list[dict]: ...  # {name, type, modes}
    def set_color(self, r: int, g: int, b: int) -> None: ...
    def set_off(self) -> None: ...
    def close(self) -> None: ...
    def health(self) -> BackendHealth: ...


@runtime_checkable
class OsdBackend(Protocol):
    """Contrato para backend de On-Screen Display (RTSS)."""

    def open(self) -> None: ...
    def update(self, text: str) -> None: ...
    def release(self) -> None: ...  # limpa o slot e libera handles
    def health(self) -> BackendHealth: ...
