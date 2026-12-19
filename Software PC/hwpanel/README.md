# HwPanel

Aplicação desktop e headless para **Windows 10/11 (64 bits)** que unifica em um só painel:

1. **Monitoramento de Hardware** (CPU, GPU dedicada — ex.: Radeon RX 7600 filtrando iGPU Vega — e RAM física) via `LibreHardwareMonitorLib.dll` (`pythonnet`).
2. **Controle RGB Reativo à Temperatura** (RAM e GPU; placa-mãe ignorada) via **OpenRGB SDK Server** (`127.0.0.1:6742`).
3. **On-Screen Display (OSD) em Jogos** via memória compartilhada `RTSSSharedMemoryV2` do **RivaTuner Statistics Server (RTSS)** em `ctypes` puro (preservando o slot 0 do MSI Afterburner).

---

## Arquitetura

```text
+-------------------------------------------------------------------+
|                     GUI CustomTkinter (ui/)                       |
|  Dashboard | RGB | OSD | Status | Configurações  +  System Tray   |
|         (lê StateStore; envia Commands imutáveis na fila)         |
+----------------------------------+--------------------------------+
                                   | StateStore (RLock + command_queue)
+----------------------------------v--------------------------------+
|               HwPanelOrchestrator (app.py / core/)                |
|  - CommandWorker: valida comandos defensivamente e atualiza config|
|  - SensorWorker (thread única LHM) -> backends/sensors_lhm.py     |
|  - RgbWorker (deduplicação + gradiente) -> backends/rgb_openrgb.py|
|  - OsdWorker (texto puro + slot próprio) -> backends/osd_rtss.py  |
+-------------------------------------------------------------------+
|  Empacotamento (packaging/): PyInstaller one-folder + UAC +       |
|  Autostart (Task Scheduler) + OpenRGB Launcher                    |
+-------------------------------------------------------------------+
```

- **Isolamento de falhas:** cada backend roda em sua própria thread com reconexão automática (`1s → 2s → 5s → 10s`).
- **Encerramento limpo em ordem inversa:** `1º OSD (release)` → `2º RGB (set_off/close)` → `3º Sensores (close)`.
- **Separação de dados:** código/DLLs na pasta do app (`libs/`); configurações e logs rotacionados sempre em `%APPDATA%\HwPanel\`.

---

## Quickstart — Desenvolvimento

Abra um **PowerShell (64 bits)** na pasta `hwpanel/`:

```powershell
# 1. Criar e ativar o ambiente virtual Python 3.11/3.12 (64 bits)
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Instalar dependências
python -m pip install --upgrade pip
pip install -r requirements.txt

# 3. Rodar verificação de qualidade e testes (não exige Admin nem hardware real)
ruff check .
pytest -v

# 4. Abrir a GUI com backends simulados (sem precisar de Admin/DLLs/OpenRGB/RTSS)
python app.py --use-fakes

# 5. Ou rodar em modo headless simulado por 10 segundos
python app.py --headless --use-fakes --duration 10
```

### Execução em Hardware Real (PowerShell como Administrador)
1. Copie `LibreHardwareMonitorLib.dll` e `HidSharp.dll` para `hwpanel/libs/` e desbloqueie com `Unblock-File .\libs\*.dll` (veja [`libs/README.md`](libs/README.md)).
2. Abra o **OpenRGB** como Administrador e inicie o **SDK Server** na porta `6742`.
3. Abra o **RivaTuner Statistics Server (RTSS)**.
4. Execute diagnósticos ou o aplicativo completo:

```powershell
python tools/dump_sensors.py
python tools/rgb_test.py --list
python tools/osd_test.py --inspect
python app.py
```

---

## Quickstart — Build do Executável (PyInstaller One-Folder)

Com a `.venv` pronta dentro de `hwpanel/`:

```powershell
.\packaging\build.ps1
```

O artefato gerado fica em `dist/HwPanel/HwPanel.exe` (modo *one-folder*, com manifesto UAC de Administrador e sem janela de console). Copie `LibreHardwareMonitorLib.dll` e `HidSharp.dll` para `dist/HwPanel/libs/` antes de executar em uma máquina limpa.

> **Nota para desenvolvedores:** nunca crie `packaging/__init__.py`, pois ele sombreia o pacote PyPI `packaging` usado por `pytest`, `black` e `pyinstaller`. Carregue utilitários de `packaging/` via `core.paths.load_packaging_module(...)`.

---

## Documentação Completa

| Documento | Conteúdo |
| :--- | :--- |
| [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) | Guia do usuário final (pré-requisitos, 5 telas, autostart, aviso anti-cheat) |
| [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) | Sintoma → Causa → Solução (DLLs, .NET, Admin, GPU Vega vs RX 7600, SMBus, RTSS, DPI) |
| [`docs/QA_REPORT.md`](docs/QA_REPORT.md) | Plano de testes manuais, protocolo de soak test (2h), revisão de segurança e pendências 1.0 |
| [`docs/INTEGRATION.md`](docs/INTEGRATION.md) | Arquitetura do orquestrador, workers, backoff, encerramento limpo e Sync 2 |
| [`docs/SENSORS.md`](docs/SENSORS.md) | Backend LibreHardwareMonitor, filtragem da RX 7600 e mapeamento de sensores |
| [`docs/RGB.md`](docs/RGB.md) | Backend OpenRGB, escopo de dispositivos (RAM + GPU) e conflitos SMBus |
| [`docs/OSD.md`](docs/OSD.md) | Backend RTSS (`RTSSSharedMemoryV2`), preservação do slot 0 e política texto puro |
| [`libs/README.md`](libs/README.md) | Instruções oficiais de download e desbloqueio das DLLs do LibreHardwareMonitor |

---

## Aviso sobre Anti-Cheat de Kernel

> **ATENÇÃO:** O HwPanel utiliza o **LibreHardwareMonitor** (driver kernel `WinRing0`/`PawnIO`) e interage com o **RivaTuner Statistics Server (RTSS)** (hooks gráficos DirectX/Vulkan/OpenGL). **Jogos com anti-cheat em nível de kernel** — como **Riot Vanguard**, **Easy Anti-Cheat (EAC)**, **BattlEye**, **EA Javelin** e **Ricochet** — podem bloquear o overlay ou recusar a inicialização enquanto drivers de monitoramento estiverem ativos.
>
> **Recomendação:** Feche o HwPanel antes de iniciar jogos online competitivos protegidos por anti-cheat de kernel. Realize testes de OSD apenas na área de trabalho, em benchmarks ou em jogos single-player offline.

---

## Licenças e Componentes de Terceiros

O código-fonte do HwPanel não redistribui binários proprietários nem DLLs de terceiros no repositório:

- **LibreHardwareMonitor** (`LibreHardwareMonitorLib.dll`): **MPL-2.0** (Mozilla Public License 2.0) — obtido separadamente pelo usuário nas releases oficiais.
- **OpenRGB**: **GPL-2.0** (GNU General Public License v2.0) — processo independente acessado localmente via socket TCP SDK (`127.0.0.1:6742`).
- **RivaTuner Statistics Server (RTSS)**: **Licença proprietária Guru3D** — **NÃO redistribuir**; instalado separadamente pelo usuário e acessado apenas via memória compartilhada pública `RTSSSharedMemoryV2`.
