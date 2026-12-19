# Controles da Interface Gráfica (RGB, OSD e Configurações)

Este documento descreve os painéis de controle implementados pelo **Agente F** na interface gráfica do **HwPanel**:

- `ui/panels/rgb.py` (`RgbPanel`)
- `ui/panels/osd.py` (`OsdPanel`)
- `ui/panels/settings.py` (`SettingsPanel`)

Todos os painéis herdam de `ui.panel_base.Panel`, leem exclusivamente de `core.state.StateStore` e enviam ações exclusivamente como comandos imutáveis de `core.commands` via `store.enqueue_command(...)`. Nenhum módulo em `ui/panels/` importa `backends/*`.

---

## 1. Painel RGB (`RgbPanel`, título `"RGB"`)

### Controles e Comandos
| Controle | Comando emitido | Observações |
|---|---|---|
| Seletor de modo (`Desligado`, `Cor fixa`, `Gradiente por temperatura`) | `SetRgbMode(mode)` | `mode ∈ {"off", "static", "temp_gradient"}`. |
| Sliders R / G / B (0..255) | `SetRgbColor(r, g, b)` | Limitado por `Debouncer(min_interval_ms=150.0)` durante o arraste; envia a cor final no evento `<ButtonRelease-1>`. |
| Campo Hex (`#RRGGBB` ou `RRGGBB`) + botão `Aplicar Hex` | `SetRgbColor(r, g, b)` | Validado por `validate_rgb_hex(...)`; entradas inválidas exibem mensagem amigável sem levantar exceção. |
| Campos `t_min` / `t_max` (°C) + botão `Aplicar faixa` | `SetGradientRange(t_min, t_max)` | Validado por `validate_gradient_range(...)` (`0..120 °C`, `t_min < t_max`, numérico finito). |

### Pré-visualização e Telemetria
- **Barra de gradiente térmico:** desenhada em `tkinter.Canvas` usando `compute_gradient_preview_colors(steps=48)` (gradiente linear azul `#0000FF` → vermelho `#FF0000`), sem importar `backends/`.
- **Cor ativa e dispositivos:** sincronizados a cada `refresh()` via `store.get_rgb_color()` e `store.get_rgb_devices()`.

---

## 2. Painel OSD (`OsdPanel`, título `"OSD"`)

### Controles e Comandos
| Controle | Comando emitido | Observações |
|---|---|---|
| Switch `Ativar exibição do OSD no RTSS` | `SetOsdEnabled(enabled)` | Liga/desliga a escrita ativa no RTSS. |
| 9 checkboxes de métricas (`OSD_METRIC_KEYS`) | `SetOsdMetrics(metrics)` | `cpu_temp`, `cpu_load`, `cpu_power`, `gpu_temp`, `gpu_hotspot`, `gpu_load`, `gpu_clock`, `gpu_power`, `ram_used_gb`. |

### Pré-visualização Exata e Saúde do RTSS
- **Pré-visualização exata:** usa diretamente `core.osd_format.format_osd_text_from_metrics(snapshot, selected_metrics, separator=...)` — a mesma função pura utilizada pelo `OsdWorker` ao escrever no RTSS.
- **Banner de indisponibilidade:** exibido automaticamente sempre que `store.get_health("osd")` é `None` ou diferente de `BackendStatus.OK` (ex.: RTSS fechado ou não detectado).

---

## 3. Painel Configurações (`SettingsPanel`, título `"Configurações"`)

### Controles e Comandos
| Controle | Comando emitido | Observações |
|---|---|---|
| Intervalo de leitura (s) + `Aplicar intervalo` | `SetPollInterval(seconds)` | Validado por `validate_poll_interval(...)` (`0.1..60.0 s`). |
| Switches de backends (`Sensores`, `RGB`, `OSD`) | `SetBackendEnabled(backend, enabled)` | `backend ∈ {"sensors", "rgb", "osd"}`. |
| Caminho do `OpenRGB.exe` (com `filedialog`) + switch `Iniciar o OpenRGB junto` | `SetOpenRgbSettings(path, auto_launch)` | Permite escolher o executável local do OpenRGB. |
| Switches `Iniciar minimizado`, `Minimizar para bandeja (tray)` e `Iniciar com o Windows` | `SetUiSettings(start_minimized, enable_tray, autostart_enabled)` | Ao alterar autostart, tenta chamar `load_packaging_module("autostart").enable_autostart()/disable_autostart()` com fallback gracioso caso o módulo não esteja presente ou falte elevação. |
| Botão `Salvar` | `SaveConfig()` | Persiste em `%APPDATA%\HwPanel\config.json`. |
| Botão `Restaurar padrões` | `ResetConfig()` | Restaura `HwPanelConfig()` padrão. |

---

## 4. Prevenção de Loops de Feedback e Validação Defensiva

1. **Flag `_syncing` + assinatura de config:** durante `refresh()`, cada painel compara a chave dos campos relevantes de `store.get_config()` com a última chave sincronizada. Os widgets só são atualizados quando a configuração realmente mudou, sempre com `self._syncing = True` dentro de `try/finally`, impedindo que a sincronização re-enfileire comandos.
2. **Validação dupla:** os painéis validam entradas antes de enfileirar comandos (dando feedback imediato sem exceções) e `HwPanelOrchestrator.apply_command(...)` valida defensivamente todos os comandos recebidos na fila.

---

## 5. Aviso sobre Anti-Cheat de Kernel

> **Atenção:** Jogos protegidos por sistemas anti-cheat em nível de kernel (**Vanguard**, **Easy Anti-Cheat / EAC**, **BattlEye**) podem bloquear, sinalizar ou apresentar incompatibilidade com overlays em tela (RTSS) e drivers Ring0 de leitura de sensores (LibreHardwareMonitor). Caso algum jogo reporte restrição, desative os backends afetados ou feche o HwPanel antes de iniciar a partida.
