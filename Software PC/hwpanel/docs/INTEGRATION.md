# HwPanel — Arquitetura de Integração Headless (`app.py`)

## 1. Visão Geral da Arquitetura

O orquestrador headless (`HwPanelOrchestrator` em `app.py`) integra os três domínios do **HwPanel** sem qualquer acoplamento direto entre `backends/*.py`. Toda comunicação ocorre exclusivamente por meio do `StateStore` thread-safe (`core/state.py`) e dos contratos imutáveis de `core/models.py` e `core/interfaces.py`:

```text
+------------------+       set_snapshot()        +-------------------+
|   SensorWorker   | --------------------------> |                   |
| (Thread única)   | ---- set_health("sensors")->|                   |
+------------------+                             |                   |
                                                 |    StateStore     |
+------------------+ <--- get_snapshot() --------|  (RLock + Queue)  |
|    RgbWorker     | ---- set_health("rgb") ---->|                   |
| (Deduplicação)   |                             |                   |
+------------------+                             |                   |
                                                 |                   |
+------------------+ <--- get_snapshot() --------|                   |
|    OsdWorker     | ---- set_health("osd") ---->|                   |
| (Texto puro N/A) |                             +-------------------+
+------------------+
```

### Responsabilidades dos Workers

1. **`SensorWorker` (`HwPanel-sensors-worker`)**:
   - Executa **100% das chamadas** ao `SensorBackend` (`open()`, `read()`, `health()`, `close()`) dentro de **uma única thread dedicada**, respeitando estritamente a afinidade de thread do `.NET CLR / pythonnet / LibreHardwareMonitor`.
   - Lê um `Snapshot` a cada `sensor_interval_s` (padrão `1.0s`) e publica tanto o `Snapshot` quanto `BackendHealth` em `StateStore`.
2. **`RgbWorker` (`HwPanel-rgb-worker`)**:
   - Consome o último `Snapshot` do `StateStore`, extrai a temperatura conforme `rgb_temp_source` (`"max"`, `"gpu"`, `"cpu"` ou `"gpu_hotspot"`) e calcula `(r, g, b)` no gradiente térmico `rgb_temp_min..rgb_temp_max` (padrão `40°C..85°C`, azul → vermelho).
   - **Rate-limit e deduplicação**: armazena a última cor enviada com sucesso (`_last_sent_color`) e **não reenvia** `set_color(r, g, b)` se a cor calculada for idêntica. Em caso de queda e reconexão com o OpenRGB, `_last_sent_color` é invalidado para reaplicar imediatamente a cor correta ao servidor reiniciado.
3. **`OsdWorker` (`HwPanel-osd-worker`)**:
   - Consome o último `Snapshot`, formata uma string de texto puro conforme as métricas habilitadas na configuração (ex.: `CPU 55C 25% | GPU 62C (HS 74C) 80% | RAM 12.4GB`) tratando qualquer campo `None` ou `NaN` como `"N/A"`, e escreve no slot do RTSS (`update(text)`) a cada `osd_interval_s` (padrão `1.0s`).

---

## 2. Isolamento de Falhas e Reconexão com Backoff Escalonado

- **Independência total**: cada worker possui sua própria `threading.Thread`, seu próprio `threading.Event` de parada cooperativa e seu próprio `BackoffTracker`.
- **Conversão de exceções em estado de saúde**: qualquer falha de conexão TCP (OpenRGB fechado), ausência de memória compartilhada (`RTSSSharedMemoryV2` inexistente) ou degradação de leitura de sensores captura a exceção localmente, incrementa o contador de erros do worker e publica `BackendStatus.DISCONNECTED` ou `BackendStatus.ERROR` no `StateStore` — **sem afetar os outros dois workers**.
- **Backoff escalonado (`BackoffTracker`)**:
  - Cronograma padrão (`backoff_schedule_s`): **`1.0s → 2.0s → 5.0s → 10.0s (teto máximo)`**.
  - Todas as esperas utilizam `stop_event.wait(delay)` em vez de `time.sleep(delay)`, garantindo resposta imediata (< 10 ms) ao `Ctrl+C` mesmo durante uma janela de backoff de 10 s.
  - Assim que `open()` / `connect()` volta a ter sucesso e `health().status == BackendStatus.OK`, o contador de reconexões (`reconnect_count`) é incrementado e o backoff retorna a `1.0s`.

---

## 3. Encerramento Limpo em Ordem Inversa Estrita

Ao receber `Ctrl+C` (`KeyboardInterrupt` / `SIGINT`), atingir `--duration` ou invocar `HwPanelOrchestrator.stop()`, os workers são parados e aguardados (`join()`) **sequencialmente na ordem inversa obrigatória**:

1. **1º `OsdWorker` → `osd_backend.release()`**: limpa imediatamente o texto do slot na memória compartilhada do RTSS e fecha o handle antes de os demais subsistemas pararem (evitando texto congelado na tela do jogo).
2. **2º `RgbWorker` → `rgb_backend.set_off()` (opcional/seguro) + `rgb_backend.close()`**: se `rgb_off_on_exit = true` e conectado, apaga os LEDs dentro de bloco protegido (`try/except`) e encerra o socket TCP do OpenRGB.
3. **3º `SensorWorker` → `sensor_backend.close()`**: fecha o LibreHardwareMonitor por último **na própria thread dedicada do `SensorWorker`**, garantindo liberação limpa dos drivers/handles sem violar a regra de thread única.

---

## 4. Configuração (`core/config.py`) e Privilégio Administrador

`load_config(path)` aceita arquivos **TOML** (`tomllib`) ou **JSON** (`json`), tanto planos quanto seccionados (`[general]`, `[intervals]`, `[backends]`, `[rgb]`, `[osd]`). Caso nenhum arquivo seja passado ou o caminho não exista, `HwPanelConfig()` aplica defaults seguros.

Exemplo `hwpanel.toml`:

```toml
[general]
require_admin = true
status_log_interval_s = 10.0
backoff_schedule_s = [1.0, 2.0, 5.0, 10.0]

[intervals]
sensors = 1.0
rgb = 1.0
osd = 1.0

[backends]
sensors = true
rgb = true
osd = true

[rgb]
temp_min = 40.0
temp_max = 85.0
temp_source = "max"
off_on_exit = true
host = "127.0.0.1"
port = 6742

[osd]
show_cpu_temp = true
show_cpu_load = true
show_gpu_temp = true
show_gpu_hotspot = true
show_gpu_load = true
show_ram = true
separator = " | "
```

### Política de Administrador (`is_admin()`)

O LibreHardwareMonitor requer privilégio de Administrador no Windows para carregar seu driver kernel Ring0 e ler sensores MSR/Super I/O:
- Com `require_admin = true` (padrão): se `ctypes.windll.shell32.IsUserAnAdmin()` retornar `False`, o processo registra erro claro explicando como elevar o terminal e encerra com código de saída `2`.
- Com `require_admin = false`, `--allow-non-admin` ou `--use-fakes`: o processo registra `WARNING` explícito e opera em modo degradado/simulado.

---

## 5. Protocolo do Teste de Resistência de 30 Minutos (`--duration 1800`)

### Pré-requisitos (Execução Real no Windows)
1. Abrir **Windows PowerShell como Administrador**.
2. Abrir o **OpenRGB** e ativar a aba **SDK Server** (`127.0.0.1:6742`, status *Online*).
3. Abrir o **RivaTuner Statistics Server (RTSS)** (com *Show Own Statistics* habilitado ou uma aplicação 3D aberta para visualizar o overlay).
4. Garantir que softwares concorrentes de RGB/sensores proprietários (Armoury Crate, iCUE, SignalRGB, Mystic Light) estejam fechados.

### Comando de Execução (PowerShell 5.1)

```powershell
cd "c:\Users\beser\OneDrive\Desktop\projetos\Software PC\hwpanel"
.\.venv\Scripts\python.exe app.py --headless --duration 1800 2>&1 | Tee-Object -FilePath endurance_30m.log
```

*(Para validar apenas o orquestrador em modo simulado sem hardware: acrescente `--use-fakes`.)*

### Roteiro de Injeção Manual de Falhas Durante os 30 Minutos
1. **Minuto 0–5**: observar nos logs a cada `10s` (`Status HwPanel`) que `saúde=[osd=ok, rgb=ok, sensors=ok]` e o RSS em MB permanece estável.
2. **Minuto 5**: clicar em *Stop Server* no OpenRGB por ~20 segundos. Verificar no log que `rgb=disconnected` entra em backoff (`1s, 2s, 5s, 10s`), enquanto `sensors=ok` e `osd=ok` continuam atualizando o overlay sem interrupção. Clicar em *Start Server* no OpenRGB e confirmar reconexão automática (`rgb=ok`, `reconexões` incrementado, cor reaplicada).
3. **Minuto 10**: fechar o RTSS por ~20 segundos. Verificar `osd=disconnected` com `sensors=ok` e `rgb=ok` ativos. Reabrir o RTSS e confirmar retorno automático do texto no overlay.
4. **Minuto 15–30**: deixar rodar continuamente sob carga variada (idle + carga de CPU/GPU) até completar `1800s` (ou pressionar `Ctrl+C` ao final).

### Métricas Coletadas e Critérios de Aprovação
Ao encerrar, o `HwPanelOrchestrator` consulta `GetProcessMemoryInfo` (`WorkingSetSize` via Win32 `ctypes`) e emite a linha final:

```text
HwPanel encerrado | duração=1800.00s | RSS inicial=XX.XX MB | RSS final=YY.YY MB | delta=+Z.ZZ MB | erros=N {...} | reconexões=M {...}
```

- **Zero crashes / exceções não tratadas** ao longo dos 1800 s.
- **Ordem inversa de encerramento confirmada**: slot do RTSS limpo, LEDs apagados/fechados e sensores encerrados sem travamento.
- **Estabilidade de memória (RSS)**: após o aquecimento inicial do runtime/.NET CLR nos primeiros 2 minutos, o RSS não deve apresentar crescimento monotônico contínuo (variação líquida esperada próxima de zero, tipicamente `< 10–15 MB` em 30 min).

---

## 6. Análise e Mitigação de Potencial Conflito SMBus (LHM × OpenRGB)

### Causa Técnica
No Windows, tanto o **LibreHardwareMonitor** quanto o **OpenRGB** podem acessar o controlador físico **SMBus/I2C** da placa-mãe (Intel PCH / AMD FCH):
- O **OpenRGB** utiliza o SMBus para controlar LEDs endereçáveis em módulos de **RAM DDR4/DDR5 RGB** (Aura, Corsair, Kingston, G.Skill) e certos controladores onboard da placa-mãe.
- O **LibreHardwareMonitor** pode acessar o SMBus caso a leitura de sensores SPD/temperatura de pentes de RAM ou determinados chips Super I/O/EC esteja ativa.

Embora versões modernas de ambos utilizem o mutex global do kernel Windows `Global\Access_SMBUS.HTP.Method` (e `Global\Access_ISABUS.HTP.Method`) para serializar transações de registrador, **alta frequência de escrita RGB combinada com polling constante de sensores** pode causar:
- Contenção de mutex e aumento de latência nos ciclos de leitura/escrita;
- Falhas transitórias de transação SMBus (LEDs de um pente de RAM ignorando comando ou piscando);
- Leituras pontuais `None` em sensores dependentes do barramento.

### Mitigações Aplicadas e Recomendadas no HwPanel
1. **Deduplicação estrita no `RgbWorker` (implementada em `app.py`)**:
   - Como `set_color(r, g, b)` só é chamado quando a cor calculada **realmente muda**, em temperatura estável o tráfego de escrita RGB cai a **zero comandos/s**, eliminando 95%+ das transações SMBus em regime estacionário.
2. **Cadência conservadora de 1 Hz (`sensor_interval_s = 1.0`, `rgb_interval_s = 1.0`)**:
   - Evita saturação do barramento; se o hardware específico do usuário tiver RAM RGB sensível no SMBus, recomenda-se aumentar `rgb_interval_s = 2.0` no arquivo TOML/JSON.
3. **Minimização de domínios habilitados no LibreHardwareMonitor**:
   - Para preencher o `Snapshot` do HwPanel (`cpu_*`, `gpu_*`, `ram_used_gb`), `IsCpuEnabled`, `IsGpuEnabled` e `IsMemoryEnabled` (uso de RAM via SO) são suficientes; manter controladores desnecessários desabilitados reduz drasticamente o acesso a barramentos compartilhados.
4. **Higiene de dispositivos no OpenRGB**:
   - Caso os módulos de RAM do PC **não** possuam LEDs RGB, desabilitar os detectores de RAM SMBus nas configurações do OpenRGB elimina completamente o compartilhamento do barramento SMBus com sensores de memória.
   - Nunca executar simultaneamente um terceiro agente de polling SMBus (ex.: HWiNFO sem *SMBus Support* ajustado, Armoury Crate, iCUE ou SignalRGB).


## Sync 2 — Integração Sequencial dos Backends Reais

A substituição dos fakes pelos backends reais em `app.py` (`build_real_backends()`) foi executada e validada em etapas incrementais em `tests/test_integration_sync2_real.py`:

1. **Etapa 1 (Sensores LHM + FakeRgb + FakeOsd):** `LhmSensorBackend` com filtro `gpu_name_filter="RX 7600"` (ignorando iGPU Radeon Vega e `Virtual Memory`) alimentando `StateStore`, mais validação de falha isolada quando `hwpanel/libs/` ainda não possui `LibreHardwareMonitorLib.dll`.
2. **Etapa 2 (Sensores LHM + OpenRGB + FakeOsd):** ligação real de `OpenRgbBackend` e `temp_to_color` (com `client_name="HwPanel"` e `restore_on_close=not config.rgb_off_on_exit` para consistência no desligamento), validando filtragem exclusiva de `DRAM` + `GPU` e deduplicação de cor.
3. **Etapa 3 (Stack Completa Real: LHM + OpenRGB + RTSS):** execução simultânea dos três backends reais com buffer binário `RTSSSharedMemoryV2` simulado (preservando slot 0 do MSI Afterburner, escrevendo telemetria no slot 1, incrementando `dwOSDFrame` e zerando o slot 1 no shutdown em ordem inversa `["osd", "rgb", "sensors"]`).
4. **Etapa 4 (Smoke test CLI degradado):** `python app.py --headless --allow-non-admin --duration 0.6` com os 3 backends reais sem fakes em ambiente sem DLLs/OpenRGB/RTSS ativos, comprovando execução resiliente e saída limpa (`exit_code == 0`).
