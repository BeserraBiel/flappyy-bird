# HwPanel

Painel desktop (e modo *headless*) para Windows 10/11 desenvolvido em Python (**CustomTkinter**) que unifica monitoramento de hardware, controle de iluminação RGB independente (GPU e RAM) e OSD em jogos.

> **Status do Projeto:** ~**80% concluído** *(implementação e suíte de testes com mocks prontas; pendente apenas validação final em hardware real, soak test e build `.exe` de release)*.

## Porcentagem de Conclusão

| Área | Progresso | Status |
| :--- | :---: | :--- |
| **Core & Orquestrador** (`StateStore`, filas de comando, perfis, alertas, config, unidades) | **100%** | Implementado |
| **Interface Gráfica** (7 abas: Início, Hardware, Alertas, Iluminação, OSD, Status, Configurações) | **95%** | Implementado |
| **Backends** (LibreHardwareMonitor, OpenRGB SDK, RTSS `RTSSSharedMemoryV2`) | **85%** | Implementado (aguardando ajustes finos de nomes/offsets em hardware real) |
| **Experiência de Uso** (System Tray, Hotkeys globais, Overlay Compacto, Wizard, Temas) | **95%** | Implementado |
| **Testes Automatizados & Auditoria** (unitários, integração, UI, segurança AST, soak monitor) | **95%** | Validado com mocks/fakes |
| **Empacotamento** (PyInstaller `--onedir` + UAC + Inno Setup + Autostart) | **85%** | Scripts prontos (pendente validação em máquina limpa) |
| **Validação em Hardware Real & Release 1.0** (`dump_sensors`, RTSS real, soak test 1h/2h) | **0%** | Pendente (bloqueadores S1 de release) |
| **Total Geral Estimado** | **~80%** | **Em fase final de validação** |

### Pendências para 100% (Release 1.0)
- Confirmar nomes exatos de sensores no hardware alvo via `tools/dump_sensors.py` (ex.: `Core (Tctl/Tdie)`, `GPU Hot Spot`, filtro de iGPU).
- Validar layout/offsets de `RTSSSharedMemory.h` e exibição visual do OSD via `tools/osd_test.py`.
- Validar modos reais do OpenRGB na RAM e GPU via `tools/rgb_test.py`.
- Executar *soak test* de estabilidade (1h–2h) com `tests/e2e/soak_monitor.py` e testar o `.exe` gerado em ambiente sem Python instalado.

## Recursos

- **Início (Overview):** cartões em tempo real de CPU, GPU, Memória, Armazenamento e Rede com mini gráficos (*sparklines*) e gráfico histórico de temperatura.
- **Hardware:** árvore completa de dispositivos e sensores via **LibreHardwareMonitor**, com busca, filtros por tipo, mínimo/máximo da sessão e opção de ocultar itens.
- **Alertas:** limites configuráveis de aviso e crítico com tempo sustentado, histerese e histórico da sessão.
- **Iluminação (OpenRGB):** controle independente para **Placa de vídeo (GPU)** e **Memória RAM** (Desligado, Cor fixa, Gradiente por temperatura ou Efeito nativo), com opção de sincronização.
- **OSD (RTSS):** exibição de métricas em jogos via memória compartilhada `RTSSSharedMemoryV2` (preservando o slot 0 do MSI Afterburner).
- **Status & Configurações:** saúde dos backends (`sensors`, `rgb`, `osd`), contadores de reconexão, intervalos de atualização e persistência em `%APPDATA%\HwPanel\config.json`.
- **Experiência de Uso:** modo claro/escuro/sistema, unidade `°C`/`°F`, perfis (`Desktop`/`Jogo`), bandeja do sistema (*System Tray*), atalhos globais (`Ctrl+Alt+O`, `Ctrl+Alt+C`), overlay compacto para segundo monitor e assistente de primeira execução.

## Requisitos

- Windows 10/11 (64 bits) — **execução como Administrador** (necessário para leitura de sensores do LibreHardwareMonitor)
- Python 3.11 ou 3.12 (64 bits)
- **LibreHardwareMonitor** (`LibreHardwareMonitorLib.dll` e `HidSharp.dll` na pasta `hwpanel/libs/`)
- **OpenRGB** com SDK Server ativo na porta `6742` *(opcional, para RGB)*
- **RivaTuner Statistics Server (RTSS)** *(opcional, para OSD em jogos)*

## Como Executar (Desenvolvimento)

```powershell
cd hwpanel
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Interface gráfica (execute o PowerShell como Administrador)
python app.py

# Modo headless (sem interface gráfica)
python app.py --headless
```

## Gerar Executável (`.exe`)

Com o ambiente virtual configurado na pasta `hwpanel/`, execute com dois cliques (ou via terminal):

```powershell
.\gerar_exe.bat
```

O executável será gerado em `hwpanel\dist\HwPanel\HwPanel.exe` (modo `--onedir` com elevação UAC). Mantenha a pasta `dist\HwPanel\` inteira junta ao mover ou executar.

## Aviso sobre Anti-Cheat

Ferramentas de overlay (RTSS) e leitura de sensores via driver de kernel (LibreHardwareMonitor) podem conflitar com sistemas anti-cheat de kernel (Vanguard, EAC, BattlEye). Teste e utilize o OSD preferencialmente em benchmarks ou jogos single-player.

## Licenças de Terceiros

- **LibreHardwareMonitor:** MPL-2.0
- **OpenRGB:** GPL-2.0 *(não redistribuído; instalado separadamente pelo usuário)*
- **RTSS:** licença proprietária Guru3D *(não redistribuído; instalado separadamente pelo usuário)*
