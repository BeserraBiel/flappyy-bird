# Backend de Sensores (`LibreHardwareMonitor`)

Este documento descreve a arquitetura, os pré-requisitos, o mapeamento de telemetria e o procedimento de diagnóstico do módulo `backends/sensors_lhm.py` do **HwPanel**.

---

## 1. Hardware Alvo e Regra Crítica de Filtragem de GPU

Configuração de referência do projeto:
- **Placa-mãe:** MSI B450
- **CPU:** AMD Ryzen 7 5700G *(APU Cezanne com gráficos integrados Radeon Vega)*
- **Memória RAM:** XPG D35
- **GPU Dedicada:** Gigabyte Radeon RX 7600

### Atenção Crítica: Duas GPUs AMD (`GpuAmd`)
Quando a iGPU Vega do Ryzen 7 5700G está habilitada na BIOS, o LibreHardwareMonitor enumera **duas** entradas com `HardwareType == GpuAmd`:
1. `AMD Radeon(TM) Graphics` (iGPU Vega integrada)
2. `AMD Radeon RX 7600` / `Gigabyte Radeon RX 7600` (GPU dedicada)

O mapeador puro `map_sensor_records_to_snapshot` filtra estritamente dispositivos de GPU cujo `hardware_name` contenha `"RX 7600"` (*case-insensitive*, configurável via `gpu_name_filter`). Caso a RX 7600 não esteja presente, todos os campos `gpu_*` do `Snapshot` permanecem `None` — **a Vega integrada nunca é usada como fallback**.

Da mesma forma, em `HardwareType == Memory`, nós contendo `"Virtual"` no nome do hardware (`Virtual Memory`) são ignorados para garantir que `ram_used_gb` reflita apenas a memória RAM física (`Total Memory` / `Generic Memory`).

---

## 2. Pré-requisitos e Instalação das DLLs (`hwpanel/libs/`)

Por política de segurança e licenciamento, binários de terceiros não são versionados no repositório.

1. Acesse a página oficial de Releases do projeto:
   `https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases`
2. Baixe o pacote oficial (preferencialmente a build **.NET Framework 4.7.2 / `net472`**) e extraia para `hwpanel/libs/`:
   - `hwpanel/libs/LibreHardwareMonitorLib.dll` *(obrigatória)*
   - `hwpanel/libs/HidSharp.dll` *(recomendada para controladores HID auxiliares)*
3. **Desbloqueie as DLLs no Windows (Mark of the Web / `Zone.Identifier`):**
   O CLR do .NET recusa carregar assemblies marcados como baixados da internet (`FileLoadException`). No PowerShell, dentro de `hwpanel/`:
   ```powershell
   Unblock-File .\libs\*.dll
   ```

---

## 3. Runtime .NET: `.NET Framework 4.7.2` vs `.NET 8+`

O `pythonnet` (`>= 3.0.3`) suporta dois runtimes no Windows:

| Build da DLL do LHM | Runtime `pythonnet` | Como usar no HwPanel | Observações |
| :--- | :--- | :--- | :--- |
| **.NET Framework 4.7.2** (`net472`) | `netfx` *(padrão)* | Nenhuma configuração extra necessária | **Recomendado.** Já incluso nativamente no Windows 10/11. |
| **.NET 8.0+** (`net8.0+`) | `coreclr` | Variável `$env:HWPANEL_DOTNET_RUNTIME = "coreclr"`, argumento `--runtime coreclr` no CLI, ou `LhmSensorBackend(dotnet_runtime="coreclr")` | Exige `.NET Desktop/Core Runtime 8+` instalado na máquina; deve ser definido **antes** da primeira importação de `clr` no processo. |

---

## 4. Execução como Administrador

O LibreHardwareMonitor utiliza um driver de modo kernel (`WinRing0` ou `PawnIO`, dependendo da versão da release) para acessar registradores MSR da CPU, barramentos SMBus e chips SuperIO da placa-mãe.

- **Com Administrador:** Todos os sensores de temperatura de CPU (`Core (Tctl/Tdie)`), consumo (`Package`) e sensores SuperIO da MSI B450 ficam disponíveis.
- **Sem Administrador:** O processo **não falha**, mas sensores dependentes de kernel podem não ser enumerados ou retornar `Value = None` (refletidos como `None` no `Snapshot`).

---

## 5. Coleta do Dump Real de Sensores (`tools/dump_sensors.py`)

Para inspecionar todos os sensores reais expostos no PC alvo e confirmar os nomes exatos antes de remover os `TODO`s de mapeamento:

1. Abra o **Windows PowerShell como Administrador**.
2. Execute:
   ```powershell
   cd "c:\Users\beser\OneDrive\Desktop\projetos\Software PC\hwpanel"
   .\.venv\Scripts\python.exe tools\dump_sensors.py
   ```
   *(Se estiver usando DLL compilada para .NET 8+, adicione `--runtime coreclr`.)*
3. Copie toda a saída impressa no terminal (incluindo a seção `PRÉVIA DO SNAPSHOT MAPEADO`) e envie para validação dos nomes exatos.

Opções adicionais do CLI:
- `--libs-dir <CAMINHO>`: especifica pasta alternativa para as DLLs.
- `--runtime <netfx|coreclr>`: força o runtime do `pythonnet`.
- `--gpu-filter "RX 7600"`: altera o filtro de nome da GPU dedicada na prévia.
- `--core-only`: consulta apenas CPU, GPU e Memória (omite placa-mãe, armazenamento e rede).

---

## 6. Mapeamento Atual para `Snapshot`

> **Nota:** Os aliases abaixo estão marcados com `TODO` em `backends/sensors_lhm.py` aguardando confirmação com o dump real do hardware (`Ryzen 7 5700G + RX 7600`). A busca respeita estritamente a ordem de prioridade da lista de candidatos.

| Campo `Snapshot` | `HardwareType` | Filtro de Hardware | `SensorType` | Candidatos por Ordem de Prioridade |
| :--- | :--- | :--- | :--- | :--- |
| `cpu_temp` | `Cpu` | — | `Temperature` | `"Core (Tctl/Tdie)"` → `"CPU Package"` → `"Core (Tdie)"` |
| `cpu_load` | `Cpu` | — | `Load` | `"CPU Total"` |
| `cpu_power` | `Cpu` | — | `Power` | `"Package"` → `"CPU Package"` |
| `gpu_temp` | `GpuAmd` | Nome contém `"RX 7600"` | `Temperature` | `"GPU Core"` → `"Core"` |
| `gpu_hotspot` | `GpuAmd` | Nome contém `"RX 7600"` | `Temperature` | `"GPU Hot Spot"` → `"Hot Spot"` → `"GPU Hotspot"` |
| `gpu_load` | `GpuAmd` | Nome contém `"RX 7600"` | `Load` | `"GPU Core"` → `"Core"` |
| `gpu_clock` | `GpuAmd` | Nome contém `"RX 7600"` | `Clock` | `"GPU Core"` → `"Core"` |
| `gpu_power` | `GpuAmd` | Nome contém `"RX 7600"` | `Power` | `"GPU Package"` → `"GPU Total"` → `"Package"` |
| `ram_used_gb` | `Memory` | Nome **não** contém `"Virtual"` | `Data` | `"Memory Used"` |

---

## 7. Thread-Safety, Resiliência e Riscos Conhecidos

### Thread Única e Backoff (`SensorWorker`)
- **Afinidade de thread:** Todas as chamadas ao objeto `.NET` `Computer` (`open()`, `read()`, `close()`) ocorrem exclusivamente dentro da `threading.Thread` dedicada do `SensorWorker` (`HwPanel-SensorWorker`), evitando condições de corrida em handles nativos/COM/CLR.
- **Isolamento de falhas:** Ausência de DLLs ou exceções durante `Update()` nunca derrubam o processo; `read()` captura qualquer falha, atualiza `BackendHealth(BackendStatus.ERROR, ...)` e retorna `Snapshot` com campos `None`.
- **Reconexão automática:** Em caso de erro em `open()` ou `read()`, o `SensorWorker` fecha a instância atual e agenda nova tentativa com backoff escalonado de **`1s → 2s → 5s → 10s` (máximo)** usando `stop_event.wait(...)`, permitindo encerramento imediato via `worker.stop()`.

### Riscos Operacionais Conhecidos
1. **Windows Defender / Anti-Cheat (`WinRing0` vs `PawnIO`):** Versões antigas do LibreHardwareMonitor baseadas em `WinRing0x64.sys` podem ser bloqueadas pelo Windows Defender (*Vulnerable Driver Blocklist*) ou softwares anti-cheat (Vanguard, EasyAntiCheat). Prefira releases recentes do LibreHardwareMonitor (`>= 0.9.4+` / `PawnIO`) caso a política HVCI/Blocklist esteja ativa no Windows 11.
2. **Contenção de barramento SMBus:** como o HwPanel também conversa com o **OpenRGB** (que acessa SMBus para controlar os módulos de RAM XPG D35 e a placa-mãe MSI B450), o `LhmSensorBackend` habilita em operação normal **apenas** `IsCpuEnabled`, `IsGpuEnabled` e `IsMemoryEnabled` (mantendo `IsMotherboardEnabled` e `IsStorageEnabled` desligados no loop contínuo de 1 Hz para minimizar contenção de SMBus e evitar despertar discos em standby).
3. **Encerramento limpo do driver:** `LhmSensorBackend.close()` é protegido com `try/finally`, idempotente e registrado em `atexit` para garantir que `computer.Close()` libere handles nativos ao encerrar o processo.
