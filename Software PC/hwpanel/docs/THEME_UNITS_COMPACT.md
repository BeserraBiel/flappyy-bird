# Tema, Unidades (°C / °F) e Overlay Compacto — HwPanel

Este documento descreve os módulos da Fase 7 responsáveis por unidades de temperatura, tema claro/escuro/sistema e modo overlay compacto.

---

## 1. Unidades de Temperatura (`core/units.py`)

- **Regra de ouro:** todos os cálculos internos, limites de gradiente RGB (`rgb_temp_min`, `rgb_temp_max`) e snapshots de sensores permanecem **sempre em graus Celsius (°C)**.
- A conversão para Fahrenheit (°F) ocorre **apenas na camada de exibição** (GUI, overlay compacto e OSD do RTSS).
- Funções públicas (100% puras, sem dependência de GUI ou hardware):
  - `c_to_f(c: float) -> float`: converte °C para °F (`c * 9.0 / 5.0 + 32.0`).
  - `f_to_c(f: float) -> float`: converte °F para °C.
  - `convert_threshold(value_c: float, unit: str = "C") -> float`: converte limiares salvos em °C para exibição na unidade ativa.
  - `format_temp(value_c, unit="C", *, decimals=1, ascii_only=False) -> str`:
    - Retorna `"—"` para `None`, `NaN`, `Inf` ou tipos inválidos.
    - Com `ascii_only=False` (padrão GUI): `"62.3 °C"` / `"144.1 °F"`.
    - Com `ascii_only=True` (compatível com texto puro do RTSS OSD): `"62C"` / `"144F"` (com `decimals=0`).

---

## 2. Tema Claro / Escuro / Sistema (`ui/theme.py` e `ui/prefs_widgets.py`)

- `PALETTES["dark"]` e `PALETTES["light"]` possuem **exatamente o mesmo conjunto de chaves**, cobrindo fundos, cards, bordas, textos, barras de progresso, gráfico Canvas, banners e estados de backend (`OK`, `STARTING`, `DISCONNECTED`, `ERROR`).
- `get_palette(mode=None)` resolve `"system"` consultando o Registro do Windows (`HKCU\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize\AppsUseLightTheme`) com fallback para `ctk.get_appearance_mode()` e `"dark"`.
- `apply_theme(mode)` aplica `ctk.set_appearance_mode(...)` e atualiza os dicionários `COLORS` e `STATUS_COLORS` **in-place**, preservando compatibilidade com todos os painéis existentes da Fase 6.
- `PreferencesSection` (`ui/prefs_widgets.py`) fornece seletores prontos de **Tema** (`Sistema / Claro / Escuro`) e **Unidade** (`°C / °F`) sincronizados com o `StateStore`, enfileirando `SetTempUnit` pela fila de comandos sem acessar hardware diretamente.

---

## 3. Overlay Compacto (`ui/compact_window.py`)

O `CompactOverlayWindow(ctk.CTkToplevel)` oferece uma janela flutuante sem bordas (`overrideredirect(True)`), arrastável pelo corpo, com fonte grande de alta legibilidade, opacidade configurável (`0.2` a `1.0`) e opção `always_on_top`.

### Limitação Importante — Jogos em Tela Cheia Exclusiva

> **Atenção:** O overlay compacto é uma janela Windows normal (`overrideredirect` + `-topmost`). Por arquitetura do compositor DWM do Windows, ele **NÃO aparece sobre jogos em tela cheia exclusiva (*Exclusive Fullscreen*)**.
>
> - **Uso indicado do overlay compacto:** segundo monitor, área de trabalho ou jogos em modo **Janela** / **Janela sem bordas (*Borderless Windowed*)**.
> - **Uso indicado dentro de jogos em tela cheia exclusiva:** utilize o **OSD do RTSS** (RivaTuner Statistics Server), integrado pelo backend `osd` do HwPanel.

### Click-Through (Transparente a Cliques)

- Implementado de forma isolada em `set_click_through(hwnd, enabled)` via Win32 `ctypes` (`GetWindowLongW` / `SetWindowLongW` com `GWL_EXSTYLE = -20`, `WS_EX_LAYERED = 0x00080000` e `WS_EX_TRANSPARENT = 0x00000020`).
- Ao desativar, apenas `WS_EX_TRANSPARENT` é removido, preservando `WS_EX_LAYERED` para manter a opacidade (`-alpha`).
- **Como desligar com segurança:** enquanto `click_through` está ativo, a janela não recebe cliques do mouse. Utilize o atalho global configurado (padrão `Ctrl+Alt+C`) ou o menu da bandeja do sistema (*tray*) para desativar o click-through ou restaurar a janela principal.

### Validação de Posição Multi-Monitor

- `enumerate_monitors()` consulta `EnumDisplayMonitors` + `GetMonitorInfoW` (Win32) para obter os retângulos ativos.
- `validate_window_position(x, y, width, height, monitors)` verifica se a posição salva possui interseção visível em algum monitor conectado.
- Caso o usuário tenha salvado a janela em um **segundo monitor que foi desconectado**, o HwPanel reposiciona automaticamente o overlay no monitor principal com margem segura.

### Loop de Atualização

- `CompactOverlayWindow.refresh()` é chamado pelo loop principal de refresh da aplicação, sem criar timers pesados adicionais.

---

## 4. Aviso de Anti-Cheat

Jogos com sistemas anti-cheat de kernel (**Vanguard**, **Easy Anti-Cheat / EAC**, **BattlEye**, **Ricochet**) podem conflitar com drivers Ring0 (LibreHardwareMonitor) ou injeção de overlay (RTSS). Embora o overlay compacto do HwPanel seja apenas uma janela comum do Windows (sem injeção em processos de jogo), recomenda-se desativar os backends afetados ou fechar o HwPanel ao executar títulos com políticas restritivas.
