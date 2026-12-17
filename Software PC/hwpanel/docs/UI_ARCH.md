# Arquitetura da Interface Gráfica (GUI) — HwPanel

Este documento descreve a arquitetura da casca GUI em CustomTkinter do **HwPanel**, o isolamento de telas, o ciclo de atualização e as garantias de estabilidade e segurança.

## 1. Princípios Fundamentais

1. **A GUI nunca toca hardware diretamente:** nenhum módulo em `ui/` importa `backends/*`.
2. **Fluxo unidirecional via `StateStore`:**
   - **Leitura:** os painéis leem snapshots, saúde dos backends, contadores de reconexão, status de elevação Administrador, configuração ativa e avisos exclusivamente de `core.state.StateStore`.
   - **Ação:** alterações do usuário são enviadas como comandos imutáveis (`core.commands`) para `StateStore.enqueue_command(...)`.
3. **Headless preservado:** `app.py --headless` não depende de CustomTkinter nem da camada `ui/`.
4. **Valores ausentes nunca viram `0`:** qualquer métrica `None`, `NaN` ou `Inf` é formatada como `"—"` pelos helpers puros em `ui/theme.py`.

## 2. Estrutura de Módulos (Agente E)

| Módulo | Responsabilidade |
| --- | --- |
| `ui/theme.py` | Paleta dark mode, cores/rótulos por `BackendStatus`, tipografia, helpers puros de formatação (`format_temp`, `format_percent`, `format_watts`, `format_mhz`, `format_gb`, `format_timestamp`) e buffer circular `MetricHistoryBuffer(max_points=300)`. |
| `ui/tray.py` | Integração opcional com `pystray` + `PIL.Image` controlada por `config.enable_tray`. Gera ícone em memória (sem `.ico` externo) e degrada silenciosamente se `pystray` falhar. |
| `ui/app_window.py` | Casca principal (`HwPanelWindow`), DPI awareness (`set_dpi_awareness`), instância única Win32 (`SingleInstanceMutex`), registro dinâmico `PANEL_REGISTRY`, fallback `ErrorPlaceholderPanel`, loop `after(500)` monitorado e encerramento limpo (`run_gui`). |
| `ui/panels/dashboard.py` | `DashboardPanel(Panel)`: cards de CPU (Ryzen 7 5700G), GPU (Radeon RX 7600) e RAM com `CTkProgressBar` + gráfico térmico histórico (2–5 min) em `tkinter.Canvas` puro (sem `matplotlib`). |
| `ui/panels/status.py` | `StatusPanel(Panel)`: saúde de Sensores, RGB e OSD (badge colorido, mensagem, último OK, reconexões), indicador de Administrador, banner de aviso de configuração e aviso destacado de anti-cheat de kernel. |

## 3. Registro Dinâmico e Isolamento de Painéis

Os painéis são registrados declarativamente em `ui.app_window.PANEL_REGISTRY`:

- `dashboard` → `ui.panels.dashboard.DashboardPanel`
- `rgb` → `ui.panels.rgb.RgbPanel`
- `osd` → `ui.panels.osd.OsdPanel`
- `status` → `ui.panels.status.StatusPanel`
- `settings` → `ui.panels.settings.SettingsPanel`

O carregamento é feito sob demanda por `load_panel_class(module_path, class_name)` e `instantiate_panel(...)`. Caso um painel falhe ao importar ou ao instanciar, a casca substitui apenas aquela tela por `ErrorPlaceholderPanel`, preservando a janela e todos os demais painéis em funcionamento.

## 4. Loop de Atualização (`after(500)`) e Monitoramento

- A janela agenda `self.after(500, self._on_refresh_tick)` na thread principal do Tkinter.
- Apenas o painel ativo tem `refresh()` invocado por tick, por meio de `execute_panel_refresh(...)`.
- Qualquer exceção levantada por `refresh()` é capturada e registrada no log sem interromper o loop `after()`.
- A duração de cada `refresh()` é medida com `time.perf_counter()`; caso exceda **30 ms**, é registrado um `WARNING` no log para diagnóstico de responsividade.

## 5. DPI Awareness, Instância Única e Encerramento Limpo

- **DPI Awareness:** `set_dpi_awareness()` tenta `shcore.SetProcessDpiAwareness(2)` (Per-Monitor) com fallback para `user32.SetProcessDPIAware()`, protegido contra falhas.
- **Instância Única:** `SingleInstanceMutex("Local\\HwPanel_SingleInstance_Mutex")` usa `CreateMutexW` + `GetLastError() == 183 (ERROR_ALREADY_EXISTS)`. Ao detectar uma segunda instância, localiza a janela `"HwPanel"` via `FindWindowW`, restaura com `ShowWindow(SW_RESTORE)` e traz ao primeiro plano com `SetForegroundWindow`, encerrando a segunda instância sem iniciar novos workers.
- **Encerramento Limpo:** `WM_DELETE_WINDOW` ou "Sair" no tray executa `shutdown()`, que cancela o timer `after()`, encerra o ícone de tray (se ativo), destrói a janela e chama `orchestrator.stop()` (ordem inversa: **OSD → RGB → Sensores**).

## 6. Aviso de Segurança — Jogos com Anti-Cheat de Kernel

O **HwPanel** utiliza o driver Ring0 do **LibreHardwareMonitor** para leitura de sensores e integra-se ao **RTSS** para exibição de OSD. Sistemas anti-cheat de kernel — incluindo **Riot Vanguard**, **Easy Anti-Cheat (EAC)**, **BattlEye** e **Ricochet** — podem bloquear ou sinalizar drivers Ring0 e overlays.

> Recomenda-se testar o HwPanel fora de jogos online competitivos e desativar o OSD (ou fechar o aplicativo) antes de iniciar títulos protegidos por anti-cheat de kernel. Este aviso também é exibido em destaque na tela **Status** da GUI.
