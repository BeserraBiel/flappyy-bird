# Bandeja do Sistema, Atalhos Globais e Perfis (Fase 7)

Este documento descreve a arquitetura, configuração e garantias de segurança dos módulos de experiência do usuário do **HwPanel**:

- `ui/tray.py` — Ícone na bandeja do sistema (*system tray*) via `pystray` + `Pillow`.
- `core/hotkeys.py` — Atalhos globais nativos via Win32 `RegisterHotKey` / `UnregisterHotKey`.
- `core/profiles.py` — Perfis nomeados de RGB/OSD e handlers de comandos de experiência.

---

## 1. Aviso de Anti-Cheat (Vanguard, EAC, BattlEye)

> **IMPORTANTE:** O HwPanel **NÃO utiliza hooks globais de teclado** (`SetWindowsHookEx` / `WH_KEYBOARD_LL`).
>
> Todos os atalhos globais são registrados exclusivamente com a API oficial do Windows `RegisterHotKey` / `UnregisterHotKey` (`user32.dll`), que não intercepta nem inspeciona o fluxo bruto de teclas digitadas pelo usuário.
>
> Ainda assim, lembre-se de que sensores de hardware Ring0 (LibreHardwareMonitor / `WinRing0`) e overlays (RTSS) podem entrar em conflito com sistemas anti-cheat de kernel (como **Riot Vanguard**, **Easy Anti-Cheat** e **BattlEye**). Caso algum jogo bloqueie ou alerte sobre drivers de monitoramento, desative o backend correspondente ou feche o HwPanel antes de iniciar o jogo.

---

## 2. Bandeja do Sistema (`ui/tray.py`)

### Ícone dinâmico por saúde dos backends
O ícone é gerado em memória via `Pillow` (`create_tray_image(size=64, health=...)`), sem depender de arquivos `.ico` externos. O contorno e o indicador circular no canto superior direito mudam conforme o status consolidado (`compute_overall_health`):

| Nível | Cor | Condição |
|---|---|---|
| `ok` | Verde (`#22c55e`) | Todos os backends em `BackendStatus.OK` |
| `warn` | Amarelo (`#eab308`) | Algum backend em `DISCONNECTED`/`STARTING` ou ainda sem dados |
| `error` | Vermelho (`#ef4444`) | Qualquer backend em `BackendStatus.ERROR` |

### Menu da bandeja
- **Abrir HwPanel** *(ação padrão / clique duplo)*: restaura a janela principal.
- **OSD** *(checkmark)*: enfileira `ToggleOsd()` no `StateStore`.
- **Perfil** *(submenu radio)*: lista os perfis de `cfg.profiles` marcando `cfg.active_profile` e enfileira `SetProfile(name)`.
- **RGB desligar**: enfileira `RgbOff()`.
- **Overlay compacto**: exibido quando `on_toggle_compact` é fornecido pela janela principal.
- **Sair**: solicita encerramento limpo da GUI, tray, hotkeys e orquestrador.

### Isolamento de threads e shutdown sem ícone fantasma
- O loop do `pystray` roda em thread dedicada (`HwPanel-tray`).
- Callbacks do menu **nunca** tocam widgets Tkinter nem hardware diretamente: apenas enfileiram comandos imutáveis em `StateStore` ou disparam callbacks agendados via `after(0, ...)`.
- Notificações curtas (`TrayController.notify`) ao alternar OSD vêm **desligadas por padrão** (`notify_on_osd_toggle=False`).
- No `stop()` (também registrado via `atexit`), o controlador define `icon.visible = False` antes de `icon.stop()` e aguarda o término da thread, evitando ícones fantasmas na bandeja do Windows.

---

## 3. Atalhos Globais (`core/hotkeys.py`)

### Regras de validação (`parse_hotkey`)
- Exige **ao menos um modificador** (`Ctrl`/`Control`, `Alt`, `Shift`, `Win`/`Super`/`Meta`) e **exatamente uma tecla principal** (`A-Z`, `0-9`, `F1-F24`, `Space`, `PageUp`, `Numpad0-9`, etc.).
- Rejeita combinações reservadas do Windows: `Alt+F4`, `Ctrl+Alt+Del`, `Win+L`, `Ctrl+Shift+Esc` e `Alt+Tab`.
- Usa `MOD_NOREPEAT` no `RegisterHotKey` para evitar disparos repetidos enquanto o usuário segura o atalho.

### Ciclo de vida (`HotkeyManager`)
- Executa um message loop Win32 (`GetMessageW`) em thread dedicada (`HwPanel-hotkeys`).
- `register_all(hotkeys_map, callback_map)` **nunca levanta exceção** em caso de conflito externo (outro app já usando o atalho), conflito interno ou sintaxe inválida; retorna `dict[str, str]` descrevendo os conflitos para a UI/logs.
- `reload(...)` desregistra os atalhos anteriores e aplica o novo mapa.
- `stop()` envia `PostThreadMessageW(tid, WM_QUIT, 0, 0)`, faz `UnregisterHotKey` de todos os IDs no encerramento da thread e é registrado em `atexit`.

---

## 4. Perfis (`core/profiles.py`)

Perfis permitem alternar rapidamente conjuntos de configurações de RGB e OSD sem tocar no hardware diretamente:

- `list_profiles(cfg)` / `get_profile(cfg, name)`: leitura segura dos perfis de `HwPanelConfig`.
- `validate_profile(profile)`: valida `rgb_mode`, `rgb_color` (`0..255`), `gradient` (`0 <= t_min < t_max <= 120`), `osd_enabled` (`bool`) e `osd_metrics` (chaves válidas de `OSD_METRIC_TO_CONFIG_ATTR`). Perfis inválidos são rejeitados com `WARNING` em log, sem exceção.
- `profile_to_commands(profile)`: converte um perfil válido em comandos imutáveis (`SetRgbMode`, `SetRgbColor`, `SetGradientRange`, `SetOsdEnabled`, `SetOsdMetrics`).
- `snapshot_to_profile(cfg)`: captura o estado atual de RGB/OSD em um dicionário serializável para `SaveProfile`.
- `handle_experience_command(cmd, cfg, put)`: trata `ToggleOsd`, `RgbOff`, `SetProfile` e `SaveProfile` de forma pura e defensiva para integração em `HwPanelOrchestrator.apply_command()`.

### Exemplo de configuração (`config.json`)

```json
{
  "tray_enabled": true,
  "start_minimized": false,
  "active_profile": "Desktop",
  "hotkeys": {
    "toggle_osd": "Ctrl+Alt+O",
    "rgb_off": "",
    "toggle_compact": "Ctrl+Alt+C"
  },
  "profiles": {
    "Desktop": {
      "rgb_mode": "static",
      "rgb_color": [0, 120, 255],
      "osd_enabled": false,
      "osd_metrics": []
    },
    "Jogo": {
      "rgb_mode": "temp_gradient",
      "gradient": [40, 85],
      "osd_enabled": true,
      "osd_metrics": ["cpu_temp", "gpu_temp", "gpu_load"]
    }
  }
}
```
