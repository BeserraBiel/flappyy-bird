# Guia de Primeira Execução e Pré-requisitos — HwPanel

Na primeira vez em que o **HwPanel** é aberto (`first_run_done == false` em `%APPDATA%\HwPanel\config.json`), o **Assistente de Pré-requisitos (`FirstRunWizard`)** é exibido automaticamente para diagnosticar o ambiente Windows em até 5 segundos, sem congelar a interface e sem bloquear o uso do aplicativo.

Você pode reabrir o assistente a qualquer momento em **Configurações → "Verificar requisitos"**.

---

## Pré-requisitos verificados

| # | Pré-requisito | Status `OK` | Status `AVISO` (`warn`) | Status `AUSENTE` (`missing`) |
|---|---|---|---|---|
| 1 | **Privilégio de Administrador** | HwPanel rodando elevado (`IsUserAnAdmin`) | Rodando sem elevação (sensores Ring0 / SMBus podem ficar limitados) | — |
| 2 | **DLLs do LibreHardwareMonitor** | `LibreHardwareMonitorLib.dll` e `HidSharp.dll` em `libs/` | `LibreHardwareMonitorLib.dll` presente, mas `HidSharp.dll` ausente | `LibreHardwareMonitorLib.dll` ausente em `libs/` |
| 3 | **OpenRGB (Servidor SDK)** | Porta TCP `127.0.0.1:6742` respondendo | `OpenRGB.exe` instalado ou em execução, mas servidor SDK fechado | `OpenRGB.exe` não encontrado e porta `6742` inacessível |
| 4 | **RTSS (On-Screen Display)** | Memória compartilhada `RTSSSharedMemoryV2` abrível | RTSS instalado mas fechado, ou `RTSS.exe` rodando sem `RTSSSharedMemoryV2` | RTSS não encontrado nos locais padrão do Windows |
| 5 | **Conflitos de Software RGB** | Nenhum app RGB concorrente detectado | Um ou mais softwares RGB de fabricantes rodando (risco de conflito de SMBus) | — |
| 6 | **Dispositivos RGB (DRAM + GPU)** | OpenRGB reportando `DRAM` e `GPU` | OpenRGB fechado, timeout ou faltando `DRAM` e/ou `GPU` | — |

> O botão **"Continuar mesmo assim"** / **"Concluir"** permanece **sempre habilitado**: se você quiser usar apenas sensores ou apenas OSD/RGB, o HwPanel degrada graciosamente os demais backends.

---

## Links oficiais e licenças

O assistente abre páginas externas **exclusivamente** a partir de uma allowlist estrita de URLs oficiais:

- **LibreHardwareMonitor** (licença **MPL-2.0**):
  `https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases`
  - Extraia `LibreHardwareMonitorLib.dll` e `HidSharp.dll` na pasta `libs/` do HwPanel.
- **OpenRGB** (licença **GPL-2.0** — **NÃO redistribuído** pelo HwPanel):
  `https://openrgb.org/`
  - Instale o OpenRGB oficial e use **"Procurar executável..."** no assistente caso o tenha instalado em um diretório customizado, ou clique em **"Iniciar OpenRGB com servidor"** (também é possível abrir manualmente via `OpenRGB.exe --server` ou na aba **SDK Server → Start Server**).
- **RivaTuner Statistics Server — RTSS** (licença **Guru3D proprietária** — **NÃO redistribuído** pelo HwPanel):
  `https://www.guru3d.com/download/rtss-rivatuner-statistics-server-download/`
  - Instale pelo instalador oficial do Guru3D (ou via MSI Afterburner) e mantenha o RTSS aberto para exibir o OSD nos jogos.

---

## Conflitos de SMBus com softwares RGB de fabricantes

O controle RGB de módulos de memória RAM (ex.: XPG D35) e placas de vídeo utiliza o barramento **SMBus/I2C**. Manter dois aplicativos RGB disputando o mesmo barramento simultaneamente pode causar travamentos de leitura, cores incorretas ou desaparecimento da RAM no OpenRGB.

O assistente verifica processos conhecidos de softwares conflitantes (incluindo):
- **XPG Prime** (`XPGPrime.exe` / `XPG Prime.exe`)
- **Gigabyte Control Center / RGB Fusion** (`GCC.exe`, `RGBFusion.exe`)
- **MSI Center / Mystic Light** (`LEDKeeper2.exe`, `MSI Center.exe`)
- **Corsair iCUE** (`iCUE.exe`)
- **ASUS Armoury Crate** (`ArmouryCrate.exe`)
- **SignalRGB** (`SignalRgb.exe`)

> **Nota:** Feche esses aplicativos (inclusive ícones na bandeja e serviços em segundo plano) antes de usar o controle RGB do HwPanel. Se algum software no seu PC usar um nome de processo diferente, liste-os no PowerShell com `tasklist /FO CSV /NH` para ajustar a lista.

---

## Aviso sobre jogos com Anti-Cheat de Kernel

> **ATENÇÃO:** O driver Ring0 do **LibreHardwareMonitor** (usado para leitura de sensores) e a injeção de overlay (OSD) do **RTSS** podem ser bloqueados ou sinalizados por sistemas **anti-cheat de kernel**, como **Riot Vanguard**, **Easy Anti-Cheat (EAC)**, **BattlEye** e **Ricochet**.
>
> Antes de iniciar jogos competitivos online protegidos por anti-cheat de kernel, desative os backends afetados nas Configurações ou feche completamente o HwPanel.

---

## Comandos úteis de diagnóstico manual

No PowerShell, dentro da pasta `hwpanel/`:

```powershell
# Listar processos em execução (para confirmar nomes de apps RGB instalados)
tasklist /FO CSV /NH

# Listar dispositivos DRAM/GPU detectados pelo servidor OpenRGB SDK
.\.venv\Scripts\python.exe tools\rgb_test.py --list
```
