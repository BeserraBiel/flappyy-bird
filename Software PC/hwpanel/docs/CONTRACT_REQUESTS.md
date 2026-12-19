# Pedidos de Mudança no Contrato (`core/`)

Registre abaixo eventuais solicitações de alteração nas interfaces/modelos congelados em `core/models.py`, `core/interfaces.py` ou `core/state.py`. Nenhum agente deve editar esses arquivos diretamente sem aprovação do Orquestrador.

---

## Extensão Overview + Hardware + Alertas (Aplicada pelo Orquestrador)

- **`core/models.py`**: adicionados `SensorItem`, `HardwareNode` e `OverviewExtras` (dataclasses congeladas).
- **`core/interfaces.py`**: adicionado `SensorBackend.read_all() -> list[HardwareNode]` (coletado apenas sob demanda quando a aba Hardware está ativa).
- **`core/commands.py`**: adicionados `SetFullTreeEnabled(enabled)`, `ResetMinMax()`, `SetLhmExtraHardware(enable_storage, enable_network)`, `SetHiddenHardwareIds(hidden_ids)`, `SetAlertRules(...)` e `SetTheme(theme)`.
