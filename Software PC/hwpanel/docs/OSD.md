# Backend OSD (RivaTuner Statistics Server — RTSS)

## 1. Visão Geral e Arquitetura (`RTSSSharedMemoryV2`)

O módulo `backends/osd_rtss.py` implementa o contrato `OsdBackend` (`core/interfaces.py`) comunicando-se com o **RivaTuner Statistics Server (RTSS)** via memória compartilhada nomeada do Windows (`File Mapping` `RTSSSharedMemoryV2`), utilizando exclusivamente `ctypes` da biblioteca padrão do Python (64 bits).

### 1.1 Cabeçalho Auto-Descritivo (`RTSS_SHARED_MEMORY`)

A memória compartilhada `RTSSSharedMemoryV2` inicia com um cabeçalho auto-descritivo de 9 campos `DWORD` (`uint32` little-endian, 36 bytes na base v2.0):

| Offset | Campo | Tipo | Papel |
|---|---|---|---|
| `0` | `dwSignature` | `uint32` | Assinatura ativa `'RTSS'` (`0x52545353`) ou em encerramento `'DEAD'` (`0x44414544`) |
| `4` | `dwVersion` | `uint32` | Versão `(major << 16) + minor` (mínimo `0x00020000` = v2.0; `0x00020007` = v2.7) |
| `8` | `dwAppEntrySize` | `uint32` | Tamanho em bytes de cada entrada no array de aplicações |
| `12` | `dwAppArrOffset` | `uint32` | Offset em bytes para o início do array de aplicações |
| `16` | `dwAppArrSize` | `uint32` | Quantidade de entradas no array de aplicações |
| `20` | `dwOSDEntrySize` | `uint32` | Tamanho em bytes de cada slot OSD (`RTSS_SHARED_MEMORY_OSD_ENTRY`) |
| `24` | `dwOSDArrOffset` | `uint32` | Offset em bytes para o início do array de slots OSD |
| `28` | `dwOSDArrSize` | `uint32` | Quantidade total de slots OSD disponíveis (tipicamente `8`) |
| `32` | `dwOSDFrame` | `uint32` | Contador de quadros OSD; incrementado a cada escrita/limpeza para forçar redraw |

> **Nota sobre endianness de `dwSignature`:** No compilador MSVC (C/C++), o literal multi-caractere `'RTSS'` avalia para o inteiro `('R' << 24) | ('T' << 16) | ('S' << 8) | 'S' = 0x52545353`. Armazenado como `DWORD` little-endian em x86/x64, os 4 primeiros bytes brutos na RAM são `53 53 54 52` (`b"SSTR"`). Ao encerrar, o RTSS grava `'DEAD'` (`0x44414544`). **Este detalhe está marcado com `TODO` explícito no código para conferência contra o `RTSSSharedMemory.h` instalado na máquina do usuário.**

### 1.2 Cálculo Dinâmico de Slots (Zero Offsets Mágicos para o Array)

Novas versões do RTSS podem adicionar campos ao cabeçalho após `dwOSDFrame` ou expandir `RTSS_SHARED_MEMORY_OSD_ENTRY`. Por isso, o HwPanel **nunca** fixa um offset mágico para o início dos slots:

```text
slot_offset = dwOSDArrOffset + (slot_index * dwOSDEntrySize)
total_required_bytes = dwOSDArrOffset + (dwOSDArrSize * dwOSDEntrySize)
```

O mapeamento Win32 (`open_win32_rtss_mapping`) ocorre em **duas etapas**:
1. Mapeia apenas os primeiros `36` bytes (`sizeof(RtssSharedMemoryHeader)`), valida `dwSignature`, `dwVersion` e limites de sanidade, e desmapeia a view inicial.
2. Mapeia exatamente `total_required_bytes` via `MapViewOfFile`, delegando ao kernel do Windows a garantia de que toda a região de slots existe fisicamente na seção antes de qualquer escrita.

### 1.3 Layout Interno do Slot (`RTSS_SHARED_MEMORY_OSD_ENTRY`)

> **PENDENTE DE CONFERÊNCIA COM `RTSSSharedMemory.h` DO USUÁRIO:** Os offsets relativos abaixo seguem a especificação pública v2.0/v2.7 do SDK do RTSS e estão marcados com `# TODO` em `backends/osd_rtss.py`:

- `+0` (`256` bytes): `szOSD` — Texto ANSI/CP1252 terminado em `\x00` (máx. **255 bytes úteis**).
- `+256` (`256` bytes): `szOSDOwner` — Nome do processo/cliente dono do slot terminado em `\x00` (máx. **255 bytes úteis**; o HwPanel utiliza `"HwPanel"`).
- `+512` (`4096` bytes, apenas quando `dwVersion >= 0x00020007` **e** `dwOSDEntrySize >= 4608`): `szOSDEx` — Buffer estendido terminado em `\x00` (máx. **4095 bytes úteis**).

Toda escrita reserva obrigatoriamente o último byte para `\x00` e preenche todo o espaço residual do campo com zeros (`\x00`), impedindo vazamento de lixo de strings anteriores ou invasão de campos vizinhos.

### 1.4 Algoritmo de Alocação de Slot e Preservação do Slot 0

1. Varre os `dwOSDArrSize` slots procurando um slot cujo `szOSDOwner` já seja `"HwPanel"` para reutilizá-lo.
2. Se não houver, procura o primeiro slot livre (`szOSDOwner == ""`) **a partir do índice `1`** (`1 .. dwOSDArrSize - 1`).
3. **O slot `0` jamais é alocado como slot livre**, preservando-o integralmente para o **MSI Afterburner** / OSD interno do RTSS.
4. Se todos os slots `1 .. N-1` estiverem ocupados por outras ferramentas (ex.: HWiNFO, CapFrameX, AIDA64), o backend reporta `BackendHealth(BackendStatus.ERROR, ...)` sem corromper o buffer e sem derrubar o processo.

### 1.5 Ciclo de Vida, Limpeza (`release`) e Reconexão com Backoff

- **RTSS fechado:** `OpenFileMappingW` retorna `NULL` → o backend reporta `BackendStatus.DISCONNECTED` sem levantar exceção e agenda reconexão automática em `update()` seguindo backoff escalonado de **`1s → 2s → 5s → máx. 10s`**.
- **RTSS fechado e reaberto em execução:** Ao detectar assinatura `'DEAD'` (ou falha na view), o backend fecha imediatamente o `HANDLE` e a view antigos (permitindo ao kernel do Windows destruir a seção antiga) e reconecta assim que o novo processo do RTSS recriar `RTSSSharedMemoryV2`, retornando a `BackendStatus.OK`.
- **Limpeza garantida:** `release()` zera `szOSD`, `szOSDEx` (se aplicável) e `szOSDOwner` do slot `"HwPanel"`, incrementa `dwOSDFrame` para limpar a tela imediatamente, executa `UnmapViewOfFile` + `CloseHandle` de forma idempotente e é registrado via `weakref` em `atexit`.

---

## 2. Como Localizar `RTSSSharedMemory.h` e Validar em Hardware Real

O arquivo `RTSSSharedMemory.h` do SDK oficial do RTSS não está incluído neste repositório. Na instalação padrão do RTSS no Windows, ele fica em:

```text
C:\Program Files (x86)\RivaTuner Statistics Server\SDK\Include\RTSSSharedMemory.h
```

### 2.1 Comandos PowerShell para Coleta do Header Oficial

Execute no PowerShell para verificar a existência e exibir as definições de `RTSS_SHARED_MEMORY` e `RTSS_SHARED_MEMORY_OSD_ENTRY`:

```powershell
$HeaderPath = "C:\Program Files (x86)\RivaTuner Statistics Server\SDK\Include\RTSSSharedMemory.h"
Test-Path $HeaderPath
Get-Content -Path $HeaderPath -TotalCount 220
```

### 2.2 Comandos para Teste Prático do OSD (`tools/osd_test.py`)

Com o **RTSS aberto** e um aplicativo 3D de benchmark/teste em janela (ou o `RTSS Desktop Overlay Host` / benchmark single-player sem anti-cheat):

```powershell
cd "c:\Users\beser\OneDrive\Desktop\projetos\Software PC\hwpanel"

# 1. Somente leitura: inspecionar assinatura, versão, offsets reais e donos dos slots
.\.venv\Scripts\python.exe tools\osd_test.py --inspect

# 2. Enviar texto puro por 10 segundos e limpar o slot automaticamente ao final
.\.venv\Scripts\python.exe tools\osd_test.py "HwPanel | CPU 55C | GPU 62C" --duration 10

# 3. Loop contínuo (1x/s) até pressionar Ctrl+C
.\.venv\Scripts\python.exe tools\osd_test.py "CPU 55C 65W | GPU 62C 180W | RAM 15.4 GB"
```

---

## 3. Política "Texto Puro Primeiro" e Referência de Tags Inline do RTSS

Por decisão de engenharia, o `RtssOsdBackend` envia **texto puro por padrão** (ex.: `"CPU 55C | GPU 62C"`). Texto puro é universalmente compatível desde a versão v2.0 da memória compartilhada e não corre risco de exibir tags literais quebradas caso o perfil do usuário esteja em modo raster antigo.

### Referência de Tags de Formatação Inline (PENDENTE DE VALIDAÇÃO VISUAL EM HARDWARE)

> **AVISO (Regra 7):** As tags abaixo fazem parte da documentação pública de formatação do RTSS v2.7+, mas **estão marcadas como PENDENTES de validação visual na versão instalada do RTSS do usuário e de conferência no `RTSSSharedMemory.h`** antes de qualquer adoção em formatadores futuros do HwPanel:

| Finalidade | Tag Documentada (SDK RTSS) | Observação / Status |
|---|---|---|
| Definir cor RGB hex | `<C=RRGGBB>` (ex.: `<C=FF8800>`) | Pendente validação visual; `<C>` restaura cor padrão do RTSS |
| Escala / Tamanho de fonte | `<S=50>` ou `<S=-50>` (subscrito/sobrescrito percentual) | `<S>` restaura tamanho original; pendente validação visual |
| Posicionamento de cursor | `<P=x,y>` | Coordenadas em células/pixels conforme perfil; pendente validação |
| Alinhamento de coluna | `<A=n>` / `<A>` | Alinhamento tabular em `szOSDEx`; pendente validação |
| Quebra de linha | `\n` (`0x0A`) | Suportado nativamente em texto puro multi-linha |

---

## 4. Parecer de Engenharia e Segurança: Por Que NÃO Usar Wrappers Python de Terceiros

Avaliamos o ecossistema de pacotes Python de terceiros voltados ao RTSS e optamos deliberadamente por uma **implementação própria mínima via `ctypes` (`stdlib`)**, pelos seguintes motivos técnicos e de segurança:

1. **Risco de Supply-Chain em Contexto Sensível:** O HwPanel opera em máquinas Windows que frequentemente executam serviços privilegiados de telemetria (ex.: LibreHardwareMonitor como Administrador). Pacotes obscuros ou pouco mantidos no PyPI/GitHub para memória compartilhada do RTSS aumentam desnecessariamente a superfície de ataque de dependências transitivas e DLLs pré-compiladas opacas.
2. **Truncamento de Ponteiros 64-bit (`MapViewOfFile`):** Diversos snippets e wrappers antigos em Python para RTSS omitem `restype = ctypes.c_void_p` em `MapViewOfFile`, deixando o default `c_int` (32 bits com sinal) do `ctypes`. No Python 64 bits moderno, assim que o Windows aloca a view acima de `2 GiB` (`0x7FFFFFFF`), esses wrappers sofrem *Access Violation* imediato.
3. **Offsets Hardcoded e Conflito com MSI Afterburner:** Wrappers simplistas costumam gravar diretamente no slot `0` ou assumir tamanho fixo de cabeçalho, sobrescrevendo o OSD do MSI Afterburner ou corrompendo memória quando o RTSS altera `dwOSDArrOffset`.
4. **Ausência de Isolamento de Falhas e Limpeza (`atexit`):** A API necessária resume-se a 4 chamadas Win32 estáveis (`OpenFileMappingW`, `MapViewOfFile`, `UnmapViewOfFile`, `CloseHandle`) e menos de 40 bytes de cabeçalho. Implementar internamente permite separar 100% da lógica binária em funções puras testáveis com `bytearray` em `pytest`, garantir backoff `1/2/5/10s` e limpar o slot de forma determinística no encerramento.

---

## 5. Riscos Conhecidos e Alerta Crítico sobre Anti-Cheats

### 5.1 Alerta de Anti-Cheats de Kernel (Vanguard, EAC, BattlEye, Ricochet)

> **ATENÇÃO — SEGURANÇA DE CONTA EM JOGOS ONLINE:**
> - O **RTSS** injeta hooks gráficos (DirectX 9/11/12, OpenGL, Vulkan) nos processos renderizados para desenhar o overlay na tela.
> - Embora o HwPanel **não injete código em nenhum jogo**, **não chame `OpenProcess`** e escreva apenas na memória compartilhada `RTSSSharedMemoryV2` do próprio RTSS, **anti-cheats de nível de kernel** (como **Riot Vanguard**, **Easy Anti-Cheat (EAC)**, **BattlEye**, **EA Javelin** e ** Call of Duty Ricochet**) podem bloquear hooks do RTSS, sinalizar ferramentas externas interagindo com overlays durante partidas competitivas ou encerrar o jogo preventivamente.
> - **Recomendação obrigatória:** Durante o desenvolvimento e os testes com `tools/osd_test.py`, teste **exclusivamente** na área de trabalho (`RTSS Desktop Overlay`), em softwares de benchmark (**3DMark**, **Unigine Heaven/Superposition**, **FurMark**) ou em **jogos single-player offline sem anti-cheat**.

### 5.2 Outros Riscos Operacionais e Mitigações

- **Diferenças de layout entre versões do RTSS:** Mitigado pelo uso estrito de `dwOSDArrOffset` e `dwOSDEntrySize` lidos em tempo real do cabeçalho e validação de `dwVersion >= 0x00020007` antes de tocar em `szOSDEx`. Requer confirmação final com o `RTSSSharedMemory.h` local.
- **Conflito de Slot 0 com MSI Afterburner:** Mitigado pela proibição de alocar o slot `0` quando livre e pela identificação explícita `szOSDOwner = "HwPanel"`.
- **Texto "fantasma" após morte abrupta (`taskkill /F`):** Encerramentos normais e `Ctrl+C` limpam o slot via `try/finally` + `signal` + `atexit`. Caso o processo Python seja eliminado à força pelo sistema operacional (`TerminateProcess`), o slot `"HwPanel"` será automaticamente localizado e reutilizado na próxima inicialização do HwPanel sem vazar novos slots.
