# Licenças e Componentes de Terceiros — HwPanel

Este documento registra todos os componentes de terceiros utilizados ou integrados pelo **HwPanel**, suas licenças verificadas nos metadados do ambiente (`.venv` via `importlib.metadata` e arquivos `LICENSE`) e as regras de redistribuição.

## 1. Tabela de Componentes e Licenças

| Componente | Versão verificada (`.venv` / ref.) | Licença | Redistribuído no bundle? | Observações e Requisitos |
| --- | --- | --- | --- | --- |
| **Python** | 3.12.10 | PSF License 2.0 | Sim (runtime PyInstaller) | Licença permissiva da Python Software Foundation. |
| **LibreHardwareMonitor** (`LibreHardwareMonitorLib.dll`) | Release oficial .NET 4.7.2 | **MPL-2.0** | Sim (quando presente em `libs/`) | Copyleft por arquivo; manter aviso de licença MPL-2.0 e link para o código-fonte original. Baixar somente das Releases oficiais do GitHub. |
| **HidSharp** (`HidSharp.dll`) | Acompanha LHM | **Apache-2.0** | Sim (quando presente em `libs/`) | Manter atribuição e aviso Apache-2.0 quando redistribuído com `libs/`. |
| **OpenRGB** (`OpenRGB.exe`) | Instalado pelo usuário | **GPL-2.0** | **NÃO redistribuído** | O HwPanel **não embute** o binário do OpenRGB. O usuário instala o OpenRGB separadamente (`https://openrgb.org/`) e o HwPanel apenas conecta ao servidor SDK TCP local (`127.0.0.1:6742`) ou o inicia via `packaging/openrgb_launcher.py`. |
| **RivaTuner Statistics Server (RTSS)** | Instalado pelo usuário | **Proprietária (Guru3D / Unwinder)** | **NÃO redistribuído** | **PROIBIDO redistribuir** binários do RTSS. O HwPanel comunica-se apenas via memória compartilhada pública (`RTSSSharedMemoryV2`) quando o RTSS já está instalado e em execução pelo usuário. |
| **CustomTkinter** | 6.0.0 | **MIT** *(nota 1)* | Sim (PyInstaller) | Arquivo `LICENSE` na distribuição é `MIT License` (Copyright Tom Schimansky). |
| **pythonnet** | 3.2.1 | **MIT** | Sim (PyInstaller) | `License-Expression: MIT`. Inclui `Python.Runtime.dll`. |
| **clr-loader** | 0.3.1 | **MIT** | Sim (PyInstaller) | Arquivo `LICENSE` na distribuição é `MIT License` (Copyright Benedikt Reinartz). Inclui `ClrLoader.dll`. |
| **openrgb-python** | 0.3.8 | **GPL-3.0** *(nota 2)* | Sim (PyInstaller) | Classifier oficial: `GNU General Public License v3 (GPLv3)`. Ver nota de compliance abaixo. |
| **pystray** | 0.19.5 | **LGPL-3.0** | Sim (PyInstaller) | `License: LGPLv3`. Em distribuição binária congelada, observar obrigações da LGPL-3.0 (disponibilização de código-fonte/relink). |
| **Pillow** | 13.0.0 | **MIT-CMU** | Sim (PyInstaller) | `License-Expression: MIT-CMU` (licença permissiva). |
| **cffi** | 2.1.1 | **MIT-0** | Sim (PyInstaller) | Dependência de `clr-loader`. |
| **darkdetect** | 0.8.0 | **BSD-3-Clause** | Sim (PyInstaller) | Dependência de `customtkinter`. |
| **PyInstaller** | 6.22.3 | **GPL-2.0-or-later com Bootloader Exception** | Bootloader embutido | A *Bootloader Exception* permite distribuir executáveis gerados pelo PyInstaller sob licença própria, desde que o bootloader não seja modificado. |

### Notas de Auditoria de Licenças

1. **CustomTkinter 6.0.0:** os metadados PyPI (`METADATA`) exibem `License: Creative Commons Zero v1.0 Universal` ao lado do classifier `License :: OSI Approved :: MIT License`, enquanto o arquivo `customtkinter-6.0.0.dist-info/licenses/LICENSE` contém o texto completo da **MIT License**. Mantemos a atribuição MIT por segurança jurídica.
2. **openrgb-python 0.3.8 (GPL-3.0) e pystray 0.19.5 (LGPL-3.0):**
   - `openrgb-python` é licenciado sob **GPL-3.0** (copyleft forte). Ao distribuir publicamente um bundle PyInstaller que inclui `openrgb-python`, o conjunto distribuído deve cumprir os termos da GPL-3.0 (fornecer acesso ao código-fonte correspondente e texto da licença GPL-3.0).
   - Se no futuro o projeto precisar ser distribuído sob licença fechada/proprietária, `backends/rgb_openrgb.py` deverá substituir `openrgb-python` por um cliente próprio do protocolo TCP do OpenRGB SDK (sem dependências GPL).

## 2. Política de Segurança e Origem de Binários

- Nenhum binário de terceiros deve ser obtido de espelhos não oficiais ou sites de download agregadores.
- **LibreHardwareMonitor:** exclusivamente via GitHub Releases oficiais (`https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases`).
- **OpenRGB:** exclusivamente via site oficial (`https://openrgb.org/`) ou GitLab oficial.
- **RTSS:** exclusivamente via Guru3D oficial (instalado pelo próprio usuário, nunca redistribuído pelo HwPanel).

## 3. Aviso sobre Anti-Cheat de Kernel

O uso de drivers de leitura de sensores em Ring0 (LibreHardwareMonitor) e de overlay DirectX/Vulkan (RTSS) pode ser bloqueado ou considerado incompatível por sistemas anti-cheat de kernel (**Riot Vanguard**, **Easy Anti-Cheat**, **BattlEye**). O usuário deve encerrar o HwPanel ou desabilitar Sensores/OSD antes de executar jogos que utilizem esses sistemas.
