# Relatório de QA, Plano de Testes e Revisão de Segurança — HwPanel 1.0

Este documento consolida o plano de validação manual executável pelo usuário em hardware real, o protocolo de teste de resistência (*soak test*) de 2 horas, a matriz de cenários de falha, a revisão de segurança leve, a análise de coexistência SMBus (LHM × OpenRGB) com a GUI aberta e a lista priorizada de pendências/bugs antes da release 1.0.

---

## 1. Resumo do Status de Validação

| Categoria | Status Atual | Evidência |
| :--- | :--- | :--- |
| Testes unitários e integração com mocks/fakes (`core/`, `backends/`, `app.py`) | **VALIDADO COM MOCK** | `pytest` (incluindo `tests/e2e/test_h_qa_security.py`) |
| Cenários de falha de software (config corrompida, log somente-leitura, comandos inválidos) | **VALIDADO COM MOCK** | `tests/e2e/test_h_qa_security.py` |
| Auditoria estática de segurança (`core/`, `backends/`, `app.py`) | **VALIDADO COM MOCK** | `tests/e2e/test_h_qa_security.py` (AST sem `eval`/`exec`/`os.system`/`shell=True`/segredos) |
| Funções de análise do `soak_monitor.py` | **VALIDADO COM MOCK** | `tests/e2e/test_h_qa_security.py` |
| Validação em hardware real (Ryzen 7 5700G + RX 7600 + XPG D35 + MSI B450) | **PENDENTE (requer o usuário)** | Seção 2 e Seção 7 (S1) |
| Teste de resistência (Soak) de 2 horas com GUI + hardware real | **PENDENTE (requer o usuário)** | Seção 3 |
| Empacotamento `.exe` em máquina limpa sem Python instalado | **PENDENTE (requer o usuário)** | Seção 2.8 |

---

## 2. Plano de Testes Manuais (Executável pelo Usuário)

Marque `[x]` apenas após observar o comportamento esperado em hardware real.

### 2.1 Inicialização, UAC e Tempo de Abertura
- [ ] **UAC:** Ao abrir `HwPanel.exe` com duplo clique, o Windows exibe o prompt UAC solicitando elevação de Administrador (sem abrir janela preta de console).
- [ ] **Tempo de abertura:** A janela principal CustomTkinter aparece desenhada e responsiva em **≤ 3 segundos** após confirmar o UAC.
- [ ] **Modo sem Admin (`--allow-non-admin`):** Executado sem elevação no modo dev, exibe aviso de modo degradado sem travar ou fechar inesperadamente.
- [ ] **Verificação de processo:** No Gerenciador de Tarefas, apenas 1 processo `HwPanel.exe` ativo, sem janelas de console extras.

### 2.2 Navegação nas 5 Telas da GUI
- [ ] **1. Dashboard:** Exibe cards de CPU (temperatura, carga, potência), GPU RX 7600 (temperatura, hotspot, carga, clock, potência) e RAM física usada em GB, atualizando a ~1 Hz sem congelar a janela. Confirma que a iGPU Vega do 5700G **não** aparece no lugar da RX 7600.
- [ ] **2. RGB:** Lista dispositivos detectados pelo OpenRGB (apenas RAM XPG D35 e GPU Gigabyte RX 7600; placa-mãe MSI B450 ignorada).
  - [ ] Troca de modo `Off` apaga os LEDs imediatamente.
  - [ ] Troca de modo `Static` + seletor/sliders RGB aplica a cor escolhida na RAM e na GPU.
  - [ ] Troca de modo `Temp Gradient` + ajuste de `T_min` / `T_max` (ex.: 40 °C → 85 °C) muda a cor proporcionalmente à temperatura sem cintilação.
- [ ] **3. OSD:**
  - [ ] Toggle liga/desliga o texto do OSD no RTSS imediatamente.
  - [ ] Checkboxes individuais (CPU Temp, CPU Load, CPU Power, GPU Temp, GPU Hotspot, GPU Load, GPU Clock, GPU Power, RAM) refletem tanto na prévia da GUI quanto no overlay real do RTSS.
  - [ ] Confirma que o **slot 0 do MSI Afterburner** permanece intacto e não é sobrescrito.
- [ ] **4. Status / Saúde:**
  - [ ] Exibe badges de estado (`OK` / `DISCONNECTED` / `ERROR` / `STARTING`) para `sensors`, `rgb` e `osd`, contadores de reconexão e status de privilégio Admin.
  - [ ] Exibe aviso claro sobre **Anti-Cheat de kernel** (Vanguard, EAC, BattlEye).
- [ ] **5. Configurações:**
  - [ ] Alteração do intervalo de atualização (ex.: `1.0s` → `2.0s`) passa a vigorar nos workers sem reiniciar o app.
  - [ ] Configuração do caminho do `OpenRGB.exe` e toggle de auto-inicialização funcionam conforme esperado.
  - [ ] Opções de UI (iniciar minimizado, bandeja do sistema / tray, autostart) salvam corretamente.
  - [ ] Botão **Salvar** persiste em `%APPDATA%\HwPanel\config.json` e botão **Restaurar Padrões** volta aos defaults.

### 2.3 Queda e Retorno Dinâmico de Serviços (Resiliência)
- [ ] **Queda do OpenRGB:** Com a GUI aberta, clicar em *Stop Server* no OpenRGB. Status `rgb` muda para `DISCONNECTED`; Dashboard e OSD continuam funcionando normalmente. Ao clicar em *Start Server*, `rgb` reconecta sozinho em até 10s, incrementa o contador de reconexões e reaplica a cor atual.
- [ ] **Queda do RTSS:** Fechar o RTSS pela bandeja. Status `osd` muda para `DISCONNECTED`; Dashboard e RGB continuam normais. Ao reabrir o RTSS, o texto do HwPanel reaparece automaticamente no overlay.
- [ ] **Simulação de falha LHM (DLL ausente):** Mover temporariamente `LibreHardwareMonitorLib.dll` fora de `libs/`. O HwPanel continua abrindo a GUI com `sensors=ERROR`, sem derrubar RGB ou OSD.

### 2.4 Persistência e Ciclo de Vida
- [ ] **Fechar e reabrir:** Alterar modo RGB, métricas do OSD e intervalo, clicar em **Salvar**, fechar o HwPanel e reabrir. Todas as preferências devem ser restauradas exatamente como salvas.
- [ ] **Encerramento limpo:** Ao fechar o app (botão X ou Sair no Tray), o texto some imediatamente do overlay do RTSS, os LEDs apagam (se `rgb_off_on_exit = true`) e o processo encerra em ≤ 5s sem travar.

### 2.5 Autostart no Windows
- [ ] Ativar "Iniciar com o Windows" nas Configurações, verificar a criação da tarefa no **Agendador de Tarefas** (`Task Scheduler` com *Run with highest privileges* — sem prompt UAC bloqueando o login), reiniciar o Windows e confirmar que o HwPanel inicia automaticamente.
- [ ] Desativar a opção e confirmar que a tarefa foi removida do Agendador de Tarefas.

### 2.6 DPI e Múltiplos Monitores
- [ ] Testar a janela em escala **100%**, **125%** e **150%** no Windows: textos nítidos (sem borrado), sem botões cortados ou sobrepostos.
- [ ] Arrastar a janela entre dois monitores com escalas diferentes (se aplicável) sem congelamento.

### 2.7 Desinstalação Limpa
- [ ] Desativar autostart, fechar o HwPanel, remover a pasta de instalação (e opcionalmente `%APPDATA%\HwPanel`) e confirmar que não restam processos órfãos, tarefas no Agendador de Tarefas nem texto residual no RTSS.

### 2.8 Máquina Limpa (Sem Python Instalado)
- [ ] Copiar o pacote `dist/HwPanel/` (ou rodar o instalador gerado) em um Windows 10/11 64 bits **sem Python instalado**, garantir as DLLs do LHM em `libs/` e confirmar execução completa da GUI e dos 3 backends.

---

## 3. Protocolo do Teste de Resistência (Soak Test — 2 Horas)

O script `tests/e2e/soak_monitor.py` amostra memória RSS (Working Set em MB), contagem de Handles Win32 e linhas de erro/reconexão no log rotacionado, gerando um CSV e um veredito automático (`PASS` / `WARN`).

### 3.1 Preparação
1. Feche softwares RGB proprietários concorrentes (**XPG Prime**, **Gigabyte Control Center / RGB Fusion**, **MSI Center / Mystic Light**).
2. Abra o **OpenRGB** (como Administrador) e inicie o **SDK Server** na porta `6742`.
3. Abra o **RivaTuner Statistics Server (RTSS)**.
4. Abra o **HwPanel** (GUI) como Administrador e anote o PID do processo (`Get-Process HwPanel` ou `Get-Process python` no PowerShell).

### 3.2 Comando Exato de Execução (PowerShell 5.1)

**Opção A — Anexando ao HwPanel já aberto (recomendado para testar o `HwPanel.exe` / GUI):**
```powershell
cd "c:\Users\beser\OneDrive\Desktop\projetos\Software PC\hwpanel"
$HwPid = (Get-Process -Name "HwPanel" | Select-Object -First 1).Id
.\.venv\Scripts\python.exe tests\e2e\soak_monitor.py `
    --pid $HwPid `
    --duration 7200 `
    --interval 10 `
    --log "$env:APPDATA\HwPanel\logs\hwpanel.log" `
    --out "soak_2h.csv"
```

**Opção B — Modo `--launch` (inicia e encerra o processo automaticamente):**
```powershell
cd "c:\Users\beser\OneDrive\Desktop\projetos\Software PC\hwpanel"
.\.venv\Scripts\python.exe tests\e2e\soak_monitor.py `
    --launch `
    --launch-args "--headless --duration 7200" `
    --duration 7200 `
    --interval 10 `
    --log "$env:APPDATA\HwPanel\logs\hwpanel.log" `
    --out "soak_2h.csv"
```

### 3.3 Critérios de Aprovação do Soak de 2 Horas
- **Estabilidade de processo:** Zero crashes, zero encerramentos prematuros (`alive = True` em 100% das amostras).
- **Memória RSS:** Após aquecimento inicial (primeiros 2–5 min), crescimento líquido (`rss_delta_mb`) **≤ 25 MB** (sem rampa monotônica contínua).
- **Handles Win32:** Crescimento líquido (`handles_delta`) **≤ 100** (sem vazamento de handles de arquivo, socket ou seção de memória compartilhada).
- **Logs:** Zero `[ERROR]` inesperados ou `Traceback`; reconexões injetadas manualmente (ex.: reiniciar OpenRGB/RTSS durante o teste) devem se recuperar automaticamente.

---

## 4. Matriz de Cenários de Falha

| Cenário | Comportamento Esperado | Status de Validação |
| :--- | :--- | :--- |
| **Execução sem privilégio Admin** | Com `require_admin=True`: encerra com mensagem clara e código `2` (ou MessageBox quando congelado). Com `--allow-non-admin`: entra em modo degradado com aviso `WARNING`. | **VALIDADO COM MOCK** (`test_integration_app.py`) |
| **OpenRGB ausente ou fechado** | `RgbWorker` reporta `DISCONNECTED`, entra em backoff `1s→2s→5s→10s` e reconecta automaticamente ao subir o servidor; Sensores e OSD seguem operando. | **VALIDADO COM MOCK** (`test_integration_app.py`) |
| **RTSS ausente ou fechado** | `OsdWorker` reporta `DISCONNECTED`, entra em backoff `1s→2s→5s→10s` e reconecta ao abrir o RTSS; Sensores e RGB seguem operando. | **VALIDADO COM MOCK** (`test_osd_rtss.py`, `test_integration_app.py`) |
| **DLL do LHM faltando em `libs/`** | `LhmSensorBackend` reporta `ERROR` com instrução clara sem derrubar o app; RGB e OSD continuam ativos. | **VALIDADO COM MOCK** (`test_sensors_lhm.py`, `test_integration_sync2_real.py`) |
| **Config JSON corrompida (`config.json`)** | `load_user_config()` faz fallback seguro para `HwPanelConfig()` padrão e publica `config_warning` no `StateStore` sem levantar exceção. | **VALIDADO COM MOCK** (`test_h_qa_security.py`) |
| **Disco cheio / pasta de logs somente-leitura** | `_configure_logging()` captura `OSError`, emite aviso e mantém logging em console sem derrubar a aplicação. | **VALIDADO COM MOCK** (`test_h_qa_security.py`) |
| **Comandos inválidos enviados à fila** | `HwPanelOrchestrator.apply_command()` valida tipos, faixas e finitude (`NaN`/`Inf`), rejeita defensivamente retornando `False` e preserva a config anterior. | **VALIDADO COM MOCK** (`test_h_qa_security.py`) |
| **Mudança de DPI / múltiplos monitores** | Interface CustomTkinter reescala sem corte de texto ou congelamento. | **PENDENTE (requer o usuário)** |

---

## 5. Revisão de Segurança Leve

Como o HwPanel executa como **Administrador** (exigido pelo driver de modo kernel do LibreHardwareMonitor), aplicam-se cuidados adicionais de superfície de ataque:

1. **Privilégios e ACLs de Instalação (`Program Files`):**
   - O executável `HwPanel.exe` e a pasta `libs/` **devem** ser instalados em `C:\Program Files\HwPanel` (onde apenas Administradores têm permissão de escrita) e **nunca** em pastas graváveis por usuários comuns como `C:\Users\<user>\Downloads` quando configurado para autostart elevado.
   - Dados mutáveis do usuário (`config.json` e `logs\hwpanel.log`) ficam isolados em `%APPDATA%\HwPanel` (via `core/paths.py`), nunca ao lado do executável.
2. **Integridade de DLLs (`libs/`):**
   - `LibreHardwareMonitorLib.dll` e `HidSharp.dll` **não** são versionadas no repositório e devem ser obtidas exclusivamente das Releases oficiais do GitHub (`LibreHardwareMonitor/LibreHardwareMonitor`).
   - Antes de copiar para `C:\Program Files\HwPanel\libs\`, recomenda-se conferir o hash SHA-256 oficial da release (`Get-FileHash .\libs\LibreHardwareMonitorLib.dll -Algorithm SHA256`) e remover o atributo *Mark of the Web* (`Unblock-File`).
   - Como o processo é elevado, qualquer DLL maliciosa colocada em `libs/` executaria com privilégio de Administrador; daí a importância das ACLs de `Program Files`.
3. **Validação Estrita de Configuração e Comandos:**
   - `HwPanelConfig` rejeita chaves desconhecidas, tipos incorretos, portas fora de `1..65535`, intervalos ≤ 0 e faixas térmicas invertidas.
   - `HwPanelOrchestrator.apply_command()` rejeita qualquer comando desconhecido ou fora de faixa.
4. **Ausência de Injeção de Comandos e Execução Dinâmica:**
   - Auditoria estática AST em `core/`, `backends/` e `app.py` (`tests/e2e/test_h_qa_security.py`) confirma **zero** ocorrências de `eval()`, `exec()`, `os.system()`, `os.popen()` e `shell=True`.
   - `soak_monitor.py` e `openrgb_launcher.py` utilizam lista de argumentos (`subprocess.Popen([...])`, sem `shell=True`).
5. **Higiene de Logs e Privacidade:**
   - O HwPanel não coleta telemetria externa, não faz conexões de rede fora de `127.0.0.1` (OpenRGB SDK local) e não armazena credenciais ou tokens.
   - Auditoria estática confirma ausência de padrões de credenciais/tokens nas chamadas de log.
6. **Superfície de Memória Compartilhada (RTSS):**
   - O backend `osd_rtss.py` usa apenas `ctypes` stdlib com `restype = ctypes.c_void_p` (seguro em 64 bits), valida assinatura (`'RTSS'`), versão e limites antes de escrever, nunca aloca o slot `0` e zera buffers residuais (`\x00`).

---

## 6. Coexistência LHM × OpenRGB (SMBus) com a GUI Aberta

Quando o HwPanel roda em modo GUI com os 3 workers ativos simultaneamente:
- **Separação de threads:** A GUI CustomTkinter roda na thread principal e faz apenas leituras em memória (`StateStore`), sem tocar em `LHM`, `OpenRGB` ou `RTSS`. Os workers continuam isolados (`SensorWorker`, `RgbWorker`, `OsdWorker`).
- **Mitigação de contenção SMBus:**
  1. `LhmSensorBackend` habilita apenas `CPU`, `GPU` e `Memory` (mantendo `Motherboard` e `Storage` desabilitados no loop de 1 Hz).
  2. `RgbWorker` deduplica cores — se a temperatura não alterar o RGB calculado, **zero** comandos são enviados ao OpenRGB.
  3. O intervalo padrão é conservador (`1.0s`), podendo ser elevado para `2.0s` na aba *Configurações* caso a RAM XPG D35 apresente sensibilidade no barramento SMBus.
- **Requisito operacional:** Softwares proprietários concorrentes (**XPG Prime**, **GCC/RGB Fusion**, **MSI Center/Mystic Light**) devem permanecer fechados e com serviços desativados.

---

## 7. Lista Priorizada de Bugs e Pendências para a Release 1.0

> **Transparência:** Nenhum item dependente de hardware real foi marcado como validado. Todos os itens **S1** abaixo precisam ser executados pelo usuário na máquina alvo antes de declarar a versão 1.0 pronta para uso diário.

### S1 — Bloqueia Release 1.0 (Obrigatório antes do lançamento)
1. **[S1-01] Confirmação do dump real de sensores LHM (`Ryzen 7 5700G + RX 7600`):**
   - *Motivo:* Os nomes de sensores em `backends/sensors_lhm.py` possuem `TODO`s aguardando confirmação via `tools/dump_sensors.py` no PC real (especialmente `Core (Tctl/Tdie)`, `GPU Hot Spot`, `GPU Package` e filtragem da iGPU Vega).
   - *Ação:* Executar `python tools/dump_sensors.py` como Admin e ajustar eventuais aliases divergentes.
2. **[S1-02] Conferência do header oficial `RTSSSharedMemory.h` e teste visual do OSD:**
   - *Motivo:* `backends/osd_rtss.py` tem `TODO`s para confirmar endianness de `dwSignature` (`'RTSS'`) e offsets exatos de `szOSD` / `szOSDOwner` / `szOSDEx` contra o `RTSSSharedMemory.h` instalado na máquina do usuário, além do teste visual via `tools/osd_test.py`.
3. **[S1-03] Validação real do OpenRGB na RAM XPG D35 e GPU Gigabyte RX 7600:**
   - *Motivo:* Confirmar detecção na aba *Devices* do OpenRGB e validar modos (`Direct` / `Static`) via `tools/rgb_test.py --list` e `--gradient-demo`.
4. **[S1-04] Teste de resistência (Soak) de 2 horas com a GUI e hardware real:**
   - *Motivo:* Comprovar ausência de vazamento de memória/handles, estabilidade da coexistência LHM × OpenRGB (SMBus) e zero crashes em uso contínuo usando `tests/e2e/soak_monitor.py`.
5. **[S1-05] Validação do pacote `.exe` (PyInstaller one-folder) + UAC + máquina limpa:**
   - *Motivo:* Garantir que `pythonnet`/`.NET`, `customtkinter`, `pystray` e `libs/*.dll` carreguem corretamente no bundle congelado sem Python instalado.

### S2 — Importante (Recomendado para 1.0 ou patch 1.0.1)
1. **[S2-01] Verificação de compatibilidade com Windows Defender / HVCI (`WinRing0` vs `PawnIO`):**
   - *Motivo:* Builds antigas do LHM usando `WinRing0x64.sys` podem ser bloqueadas pela *Vulnerable Driver Blocklist* do Windows 11; documentar e testar com release recente do LHM (`PawnIO`).
2. **[S2-02] Validação de DPI (100% / 125% / 150%) e múltiplos monitores na GUI CustomTkinter.**
3. **[S2-03] Validação de Autostart elevado via Agendador de Tarefas após reinicialização real do Windows.**
4. **[S2-04] Assinatura de código (Code Signing) / SmartScreen:**
   - *Motivo:* Executáveis não assinados geram aviso do Windows SmartScreen em máquinas de terceiros (aceitável para uso pessoal, importante se distribuído publicamente).

### S3 — Cosmético / Evolução Futura
1. **[S3-01] Suporte opcional a tags inline de cor/tamanho no OSD do RTSS (`<C=RRGGBB>`, `<S=...>`):**
   - *Motivo:* Atualmente o HwPanel adota política "texto puro primeiro" por máxima compatibilidade; tags inline exigem validação visual prévia no perfil do RTSS do usuário.
2. **[S3-02] Gráficos históricos de tendência térmica no Dashboard** (ex.: últimos 60 segundos de CPU/GPU).
3. **[S3-03] Perfis salvos múltiplos de RGB/OSD** (ex.: perfil "Silencioso/Noite" com RGB desligado vs perfil "Jogo").
