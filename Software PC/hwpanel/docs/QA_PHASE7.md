# Plano de QA, Checklist Manual e Soak Test — Fase 7 (HwPanel)

Este documento consolida a validação dos 5 novos recursos da **Fase 7** do HwPanel:
1. **Bandeja do sistema (System Tray)** com menu dinâmico e checkmarks;
2. **Atalhos globais (Hotkeys)** configuráveis;
3. **Perfis (Desktop / Jogo)**, **Tema (Claro / Escuro / Sistema)** e **Unidade de Temperatura (`°C` / `°F`)**;
4. **Overlay Compacto** (widget flutuante sempre visível com opacidade e *click-through*);
5. **Wizard de Primeira Execução** (verificação guiada de pré-requisitos e conflitos RGB).

---

## 1. Resumo do Status de Validação

| Categoria | Status Atual | Evidência |
| :--- | :--- | :--- |
| Resiliência da configuração da Fase 7 (`theme`, `temp_unit`, `hotkeys`, `profiles`, `active_profile`, `compact`, `tray_enabled`, `first_run_done`) | **VALIDADO COM MOCK** | `tests/e2e/phase7/test_l_phase7_qa.py` |
| Contrato de comandos da Fase 7 (`ToggleOsd`, `SetProfile`, `SaveProfile`, `RgbOff`, `SetTempUnit`) | **VALIDADO COM MOCK** | `tests/e2e/phase7/test_l_phase7_qa.py` |
| Regressão headless (`app.py --headless --use-fakes --duration 0.4`) sem threads presas | **VALIDADO COM MOCK** | `tests/e2e/phase7/test_l_phase7_qa.py` |
| Hooks de integração (`core.units`, `core.profiles`, `core.hotkeys`, `core.prereqs`) | **VALIDADO COM MOCK** | `tests/e2e/phase7/test_l_phase7_qa.py` (15/15 passando) |
| Checklist manual dos 5 recursos em Windows 10/11 com hardware real | **PENDENTE (requer o usuário)** | Seção 2 |
| Teste de resistência (*Soak Test*) de 1 hora com overlay compacto + bandeja ativos | **PENDENTE (requer o usuário)** | Seção 4 |

---

## 2. Checklist Manual Executável pelo Usuário

Marque `[x]` na coluna **OK** apenas após observar o comportamento esperado no Windows com a GUI aberta.

### 2.1 Bandeja do Sistema (System Tray) + Checkmarks

| OK | Caso de Teste | Passos | Resultado Esperado | Evidência |
| :---: | :--- | :--- | :--- | :--- |
| [ ] | **T1.1 — Minimizar para a bandeja** | Com *Minimizar para a bandeja* ativo nas Configurações, clique no botão `X` (fechar) da janela principal. | A janela oculta-se sem encerrar o processo; o ícone do HwPanel permanece visível na bandeja do Windows e os workers (Sensores/RGB/OSD) continuam ativos. | Print/registro da bandeja + status ativo |
| [ ] | **T1.2 — Checkmarks dinâmicos no menu** | Clique com o botão direito no ícone da bandeja, alterne **OSD**, troque o perfil (**Desktop** ↔ **Jogo**) e reabra o menu da bandeja. | Os checkmarks refletem imediatamente o estado atual (ex.: OSD marcado/desmarcado, perfil ativo destacado) sem precisar reiniciar o app. | Print do menu da bandeja antes/depois |
| [ ] | **T1.3 — Restaurar e Encerrar pela bandeja** | Clique em **Abrir HwPanel** (ou duplo clique no ícone) e depois teste **Sair** pelo menu da bandeja. | **Abrir** restaura a janela em primeiro plano; **Sair** limpa o slot do RTSS, apaga LEDs (se `rgb_off_on_exit=true`) e encerra o processo em `≤ 5s`. | Gerenciador de Tarefas sem processo órfão |

### 2.2 Atalhos Globais (Hotkeys) e Conflito de Atalho

| OK | Caso de Teste | Passos | Resultado Esperado | Evidência |
| :---: | :--- | :--- | :--- | :--- |
| [ ] | **T2.1 — Atalhos padrão na área de trabalho** | Com o HwPanel minimizado na bandeja, pressione `Ctrl+Alt+O` (alternar OSD) e `Ctrl+Alt+C` (alternar overlay compacto). | O OSD alterna ligado/desligado no RTSS (e no checkmark da bandeja) e o overlay compacto abre/fecha imediatamente. | Observação visual + log `INFO` |
| [ ] | **T2.2 — Atalho global com jogo em foco** | Abra um jogo single-player offline (ou benchmark em modo janela sem bordas) em foco e pressione `Ctrl+Alt+O` e `Ctrl+Alt+C`. | O atalho responde mesmo com a janela do jogo em foco, sem minimizar o jogo nem travar a entrada. | Observação em jogo/benchmark |
| [ ] | **T2.3 — Personalização e persistência** | Nas **Configurações**, configure um atalho para **Desligar RGB** (ex.: `Ctrl+Alt+R`), salve, feche e reabra o HwPanel e acione o atalho. | O atalho é salvo em `%APPDATA%\HwPanel\config.json` e apaga os LEDs imediatamente após reabrir o app. | Conteúdo de `config.json` + LEDs apagados |
| [ ] | **T2.4 — Conflito de atalho já registrado** | Registre uma combinação já usada por outro programa (ou duplicada entre duas ações do próprio HwPanel) e salve. | O HwPanel **não trava**, exibe aviso claro informando qual atalho falhou/entrou em conflito e mantém os demais atalhos funcionando. | Print do aviso + entrada `WARNING` no log |

### 2.3 Tema (Claro / Escuro / Sistema) e Unidade de Temperatura (`°C` / `°F`)

| OK | Caso de Teste | Passos | Resultado Esperado | Evidência |
| :---: | :--- | :--- | :--- | :--- |
| [ ] | **T3.1 — Troca de tema em tempo real** | Em **Configurações**, alterne entre **Escuro (`dark`)**, **Claro (`light`)** e **Sistema (`system`)** com o Dashboard e gráficos ativos. | Toda a interface (barra lateral, cards, labels, botões e fundos de Canvas) atualiza sem contraste ilegível nem exceções no log. | Prints nos temas Claro e Escuro |
| [ ] | **T3.2 — Troca `°C` ↔ `°F` no Dashboard e Canvas** | Altere a unidade de temperatura para **`°F`**, volte ao Dashboard e observe os cards de CPU/GPU e os gráficos/medidores em Canvas. | Todos os valores mudam de `°C` para `°F` (`F = C * 9/5 + 32`, ex.: `50 °C` → `122 °F`), incluindo legendas/eixos do Canvas, mantendo limites internos do gradiente consistentes. | Print do Dashboard + Canvas em `°F` |
| [ ] | **T3.3 — Troca `°C` ↔ `°F` no OSD (RTSS) e Overlay Compacto** | Com unidade em **`°F`**, verifique a prévia na tela **OSD**, o texto no **RTSS** e o **Overlay Compacto**. | Prévia do OSD, texto enviado ao RTSS e overlay compacto exibem temperaturas em `°F` de forma consistente; ao voltar para `°C`, retornam imediatamente. | Print da prévia OSD + overlay |
| [ ] | **T3.4 — Perfis Desktop e Jogo** | Alterne entre os perfis **Desktop** e **Jogo** (pela UI ou bandeja) e depois salve um perfil personalizado. | **Desktop** aplica RGB estático azul e desliga OSD; **Jogo** ativa gradiente térmico e liga OSD (`cpu_temp`, `gpu_temp`, `gpu_load`); perfil customizado persiste após reiniciar. | `config.json` + comportamento RGB/OSD |

### 2.4 Overlay Compacto (2º Monitor, Click-Through e Desconexão de Monitor)

| OK | Caso de Teste | Passos | Resultado Esperado | Evidência |
| :---: | :--- | :--- | :--- | :--- |
| [ ] | **T4.1 — Posicionamento em 2º monitor e persistência** | Abra o overlay compacto (`Ctrl+Alt+C`), arraste-o para o **2º monitor**, ajuste a opacidade (ex.: `0.75`), feche e reabra o HwPanel. | O overlay reabre na posição `(x, y)` salva no 2º monitor com a opacidade configurada e atualizando métricas em tempo real. | Print no 2º monitor + `compact` em `config.json` |
| [ ] | **T4.2 — Modo Click-Through (atravessar cliques)** | Ative **Click-Through** nas opções do overlay compacto e clique sobre a área do widget sobre uma janela atrás dele. | Os cliques passam direto para a janela subjacente sem focar o overlay; desativar *Click-Through* (pela janela principal ou bandeja) devolve a possibilidade de arrastar. | Teste prático sobre navegador/bloco de notas |
| [ ] | **T4.3 — Desconexão do 2º monitor com overlay aberto** | Com o overlay posicionado no 2º monitor, desconecte o cabo/desative o 2º monitor nas configurações de vídeo do Windows (ou reinicie o app após desconectar). | O overlay **não fica preso fora da tela**: é reposicionado automaticamente dentro da área visível do monitor principal sem crash. | Overlay visível no monitor principal |
| [ ] | **T4.4 — Limitação conhecida em Tela Cheia Exclusiva** | Abra um jogo em modo **Tela Cheia Exclusiva (Exclusive Fullscreen)** e depois em **Janela sem Bordas (Borderless Windowed)**. | Em *Borderless Windowed*, o overlay compacto permanece visível sobre o jogo; em *Exclusive Fullscreen*, o Windows oculta janelas topmost comuns (comportamento esperado — usar OSD via RTSS nesse caso). | Observação confirmando comportamento documentado |

### 2.5 Wizard de Primeira Execução e Reabertura nas Configurações

| OK | Caso de Teste | Passos | Resultado Esperado | Evidência |
| :---: | :--- | :--- | :--- | :--- |
| [ ] | **T5.1 — Abertura automática na primeira execução** | Feche o HwPanel, renomeie/remova `%APPDATA%\HwPanel\config.json` (ou defina `"first_run_done": false`) e abra o HwPanel. | O Wizard de primeira execução abre automaticamente exibindo o diagnóstico de pré-requisitos (Admin, DLLs LHM, OpenRGB, RTSS e softwares RGB conflitantes). | Print do Wizard aberto |
| [ ] | **T5.2 — Detecção de software RGB conflitante** | Com um processo RGB proprietário em execução (ex.: XPG Prime, GCC/RGB Fusion ou MSI Center — se instalado), execute a verificação no Wizard. | O Wizard lista claramente o software conflitante detectado com orientação para fechá-lo antes de usar o OpenRGB. | Print do aviso no Wizard |
| [ ] | **T5.3 — Conclusão e não reabertura automática** | Conclua o Wizard (escolha perfil/tema/unidade se oferecido), feche e reabra o HwPanel. | `"first_run_done": true` é gravado em `config.json` e o Wizard **não** reabre automaticamente na próxima inicialização. | `config.json` com `"first_run_done": true` |
| [ ] | **T5.4 — Reabertura manual nas Configurações** | Na tela **Configurações**, clique no botão **Executar Assistente Inicial / Reabrir Wizard**. | O Wizard reabre sob demanda normalmente, permitindo revalidar pré-requisitos a qualquer momento. | Print do Wizard reaberto |

---

## 3. Matriz de Cenários de Falha da Fase 7

| Cenário de Falha | Comportamento Esperado | Status de Validação |
| :--- | :--- | :--- |
| **Atalho global em conflito** (já registrado por outro app ou duplicado) | Registro falha apenas para a combinação em conflito, emite `WARNING` no log e exibe aviso não-bloqueante ao usuário; os demais atalhos e a GUI continuam funcionando. | **PENDENTE (requer o usuário / pós-Sync 1)** |
| **`pystray` indisponível ou falha ao criar ícone na bandeja** | O HwPanel captura `ImportError`/exceção de criação do tray, registra `WARNING` e faz fallback limpo para janela normal (botão `X` encerra normalmente, sem janela fantasma). | **PENDENTE (pós-Sync 1/2)** |
| **Monitor desconectado com overlay compacto salvo nele** | Coordenadas `(x, y)` fora do retângulo virtual dos monitores ativos são detectadas e o overlay é clampado/reposicionado no monitor principal. | **PENDENTE (requer o usuário)** |
| **Config com valores inválidos da Fase 7** (`theme="neon"`, `temp_unit="K"`, `hotkeys="invalido"`, `active_profile="Inexistente"`, `profiles={}`, `compact={"opacity": 99.0}`) | `HwPanelConfig` sanitiza cada campo para o respectivo padrão seguro, emite `WARNING` no log e **não** levanta exceção nem quebra a inicialização. | **VALIDADO COM MOCK** (`tests/e2e/phase7/test_l_phase7_qa.py`) |
| **Config JSON corrompida** (sintaxe quebrada) | `load_user_config()` retorna `(HwPanelConfig(), warning_msg)` com todos os padrões seguros da Fase 7 ativos. | **VALIDADO COM MOCK** (`test_h_qa_security.py`, `test_l_phase7_qa.py`) |
| **Troca rápida de tema (`light`/`dark`/`system`) e unidade (`C`/`F`) sob carga** | Atualização executada na thread da UI sem race condition com workers (`StateStore` thread-safe), sem vazamento de widgets/handles GDI e sem `Traceback`. | **PENDENTE (requer o usuário / pós-Sync 2)** |

---

## 4. Protocolo do Soak Test de 1 Hora (Overlay Compacto + Bandeja Ativos)

O objetivo deste soak test é garantir que os novos recursos visuais e de sistema da Fase 7 (**overlay compacto atualizando a 1 Hz**, **ícone na bandeja ativo**, **listener de atalhos globais** e **workers de hardware**) não introduzam vazamento de memória RAM, Handles Win32 ou objetos GDI/USER ao longo de **1 hora (3600 s)**.

### 4.1 Preparação
1. Feche softwares RGB proprietários concorrentes (*XPG Prime*, *Gigabyte Control Center / RGB Fusion*, *MSI Center / Mystic Light*).
2. Inicie o **OpenRGB** (como Administrador, SDK Server na porta `6742`) e o **RTSS**.
3. Abra o **HwPanel** como Administrador, ative o **Overlay Compacto** (`Ctrl+Alt+C`), mantenha a janela principal minimizada na **bandeja do sistema** (ou alternando periodicamente) e certifique-se de que os sensores, RGB e OSD estejam ativos.

### 4.2 Comando Exato de Execução (PowerShell 5.1)

**Opção A — Anexando ao `HwPanel.exe` já aberto (recomendado para validar GUI + Overlay + Bandeja):**
```powershell
cd "c:\Users\beser\OneDrive\Desktop\projetos\Software PC\hwpanel"
$HwPid = (Get-Process -Name "HwPanel" | Select-Object -First 1).Id
.\.venv\Scripts\python.exe tests\e2e\soak_monitor.py `
    --pid $HwPid `
    --duration 3600 `
    --interval 10 `
    --log "$env:APPDATA\HwPanel\logs\hwpanel.log" `
    --out "soak_phase7_1h.csv"
```

**Opção B — Anexando ao processo Python em modo desenvolvimento (`python app.py`):**
```powershell
cd "c:\Users\beser\OneDrive\Desktop\projetos\Software PC\hwpanel"
$HwPid = (Get-Process -Name "python" | Sort-Object StartTime -Descending | Select-Object -First 1).Id
.\.venv\Scripts\python.exe tests\e2e\soak_monitor.py `
    --pid $HwPid `
    --duration 3600 `
    --interval 10 `
    --log "$env:APPDATA\HwPanel\logs\hwpanel.log" `
    --out "soak_phase7_1h.csv"
```

> **Ações sugeridas durante o soak (nos minutos 15, 30 e 45):** acione `Ctrl+Alt+O` duas vezes, alterne o perfil `Desktop` → `Jogo` → `Desktop` pela bandeja e alterne `°C` → `°F` → `°C` nas Configurações para exercitar os caminhos de escrita da Fase 7 sob carga.

### 4.3 Critérios de Aprovação do Soak da Fase 7
- **Veredito automático do `soak_monitor.py`:** `PASS` (código de saída `0`).
- **Estabilidade:** `alive = True` em 100% das 360 amostras (zero crashes ou travamentos do overlay/bandeja).
- **Memória RSS:** Crescimento líquido (`rss_delta_mb`) **≤ 25 MB** após os 2 minutos iniciais de aquecimento.
- **Handles Win32:** Crescimento líquido (`handles_delta`) **≤ 100** (sem vazamento de handles de hook de teclado, tray ou janela overlay).
- **Logs:** Zero `[ERROR]` / `[CRITICAL]` / `Traceback` em `%APPDATA%\HwPanel\logs\hwpanel.log`.

---

## 5. Lista Priorizada de Bugs e Pendências — Fase 7

### S1 — Bloqueadores (Devem estar 100% resolvidos antes de liberar a Fase 7)
1. **[PENDENTE — Pós-Sync 1/2] Integração completa dos módulos de backend/UI da Fase 7:** Validar que `core.units`, `core.profiles`, `core.hotkeys`, `core.prereqs` e as integrações de GUI (bandeja, overlay compacto, wizard, tema/unidade) passam sem `skip` na suíte `tests/e2e/phase7/test_l_phase7_qa.py`.
2. **[PENDENTE — Hardware Real] Validação manual dos 5 recursos no Windows (Seção 2):** Confirmar funcionamento real de `pystray` + checkmarks, `RegisterHotKey` com jogo em foco, troca `°C`/`°F` no RTSS e Canvas, reposicionamento do overlay ao desconectar monitor e fluxo completo do Wizard.
3. **[PENDENTE — Hardware Real] Soak test de 1 hora com overlay compacto + bandeja ativos (Seção 4):** Confirmar ausência de vazamento de memória RSS e Handles Win32 sob atualização contínua do overlay.

### S2 — Importantes (Alta prioridade para qualidade de uso)
1. **[MONITORAR] Limitação de sobreposição em jogos Tela Cheia Exclusiva:** Garantir que a UI e a documentação deixem claro que o overlay compacto funciona em área de trabalho e *Borderless Windowed*, enquanto jogos em *Exclusive Fullscreen* devem usar o OSD via RTSS.
2. **[MONITORAR] Conflito de atalhos globais com drivers de GPU (AMD Adrenalin / NVIDIA App):** Validar que os padrões `Ctrl+Alt+O` e `Ctrl+Alt+C` não colidem no ambiente do usuário e que o aviso de conflito orienta a troca nas Configurações.
3. **[MONITORAR] Escala DPI mista em 2 monitores no Overlay Compacto:** Verificar legibilidade e bordas do widget ao arrastar entre monitores com escalas diferentes (ex.: 100% e 125%/150%).

### S3 — Melhorias Futuras (Pós-Fase 7)
1. **Atalho global configurável por perfil:** Permitir associar um atalho direto para alternar entre `Desktop` e `Jogo`.
2. **Exportação/importação de perfis:** Permitir compartilhar ou fazer backup apenas da seção `profiles` do `config.json`.
3. **Pré-visualização ao vivo de opacidade do overlay nas Configurações:** Slider com atualização instantânea sem precisar fechar o diálogo.
