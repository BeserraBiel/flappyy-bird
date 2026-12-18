# HwPanel

Painel desktop para Windows desenvolvido em Python (**CustomTkinter**) que unifica monitoramento de hardware, controle de iluminação RGB independente (GPU e RAM) e OSD em jogos.

## Recursos

- **Início (Overview):** cartões em tempo real de CPU, GPU, Memória, Armazenamento e Rede com mini gráficos (sparklines) e gráfico histórico de temperatura.
- **Hardware:** árvore completa de dispositivos e sensores via **LibreHardwareMonitor**, com busca, filtros por tipo, mínimo/máximo da sessão e opção de ocultar itens.
- **Alertas:** limites configuráveis de aviso e crítico com histerese e histórico da sessão.
- **Iluminação (OpenRGB):** controle independente para **Placa de vídeo (GPU)** e **Memória RAM** (Desligado, Cor fixa, Gradiente por temperatura ou Efeito nativo), com opção de sincronização.
- **OSD (RTSS):** exibição de métricas em jogos via memória compartilhada `RTSSSharedMemoryV2`.
- **Experiência de Uso:** modo claro/escuro, unidade °C/°F, perfis (`Desktop`/`Jogo`), bandeja do sistema, atalhos globais (`Ctrl+Alt+O`, `Ctrl+Alt+C`), overlay compacto para segundo monitor e assistente de primeira execução.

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
