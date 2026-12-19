# Guia de Build, Empacotamento e Instalação — HwPanel

Este documento descreve como gerar o bundle distribuível **one-folder** do HwPanel para Windows 64 bits usando PyInstaller, como gerar o instalador opcional via Inno Setup e como validar o artefato em máquina limpa.

## 1. Pré-requisitos

- **SO:** Windows 10/11 64 bits.
- **Python:** 3.11 ou 3.12 (64 bits) com `.venv` instalada a partir de `requirements.txt` (inclui `pyinstaller>=6.6.0`, `customtkinter`, `pythonnet`, `openrgb-python`, `pystray`, `pillow`).
- **DLLs do LibreHardwareMonitor (opcional para build, obrigatório para sensores reais):**
  - Baixe a release oficial de `LibreHardwareMonitor/LibreHardwareMonitor` (.NET Framework 4.7.2 recomendada para `pythonnet` no Windows).
  - Copie `LibreHardwareMonitorLib.dll` e `HidSharp.dll` para `hwpanel\libs\`.
  - Desbloqueie os arquivos caso baixados pelo navegador:
    ```powershell
    Unblock-File .\libs\*.dll
    ```
- **Inno Setup 6 (opcional):** necessário apenas se quiser gerar o instalador `HwPanel-Setup-*.exe` a partir de `packaging\hwpanel_setup.iss`.

> **Atenção crítica sobre a pasta `packaging/`:** NUNCA crie `packaging/__init__.py`. Um `__init__.py` nesse diretório sombreia o pacote PyPI `packaging` exigido por `pyinstaller`, `pytest` e `black`. Os módulos `packaging/openrgb_launcher.py` e `packaging/autostart.py` são carregados dinamicamente por `core.paths.load_packaging_module(...)` e incluídos como `datas` no `hwpanel.spec`.

## 2. Como executar o build (`packaging\build.ps1`)

A partir da pasta `hwpanel/`:

### Build Release (sem janela de console — padrão)

```powershell
.\packaging\build.ps1
```

### Build Limpo (remove `build/` e `dist\HwPanel` antes)

```powershell
.\packaging\build.ps1 -Clean
```

### Build Debug (com janela de console para diagnóstico)

```powershell
.\packaging\build.ps1 -DebugConsole -Clean
```

O script `packaging\build.ps1`:
1. Verifica a presença de `.venv\Scripts\pyinstaller.exe` (ou `pyinstaller` no `PATH`).
2. Emite aviso caso `libs\LibreHardwareMonitorLib.dll` não esteja presente (o build ainda conclui para testes com `--use-fakes` ou diagnóstico).
3. Define `HWPANEL_BUILD_CONSOLE=0` (release) ou `1` (`-DebugConsole`) e chama `pyinstaller --noconfirm packaging\hwpanel.spec`.
4. Verifica a existência de `dist\HwPanel\HwPanel.exe`.
5. Calcula e grava os hashes SHA-256 em `dist\HwPanel\SHA256SUMS.txt`.

## 3. Detalhes técnicos do `packaging/hwpanel.spec`

- **Modo one-folder (`exclude_binaries=True` + `COLLECT`):** evita extração temporária repetida em `%TEMP%` a cada execução (reduz falsos positivos de antivírus e acelera o carregamento de DLLs .NET).
- **Manifesto UAC automático (`uac_admin=True`):** o PyInstaller 6 embute `requestedExecutionLevel level="requireAdministrator"`, necessário para leitura dos sensores Ring0 do LibreHardwareMonitor.
- **Console alternável no mesmo spec:** controlado por `HWPANEL_BUILD_CONSOLE` (`0` = windowed/`--noconsole`, `1` = console visível).
- **Dados do usuário isolados:** `core/paths.py` grava configurações e logs rotacionados exclusivamente em `%APPDATA%\HwPanel\` (nunca grava em `Program Files`).
- **Coleta de hooks verificada na `.venv` (Python 3.12.10, PyInstaller 6.22.3):**
  - `collect_data_files("customtkinter")` (`customtkinter==6.0.0`): coleta **10 arquivos** de assets (temas JSON `blue.json`, `dark-blue.json`, `green.json`, `gold.json`, fontes `Roboto-Regular.ttf`, `Roboto-Medium.ttf`, `CustomTkinter_shapes_font.otf` e ícone Windows).
  - `collect_all("pythonnet")` (`pythonnet==3.2.1`): coleta **7 datas**, **1 binary** (`pythonnet\runtime\Python.Runtime.dll`) e **3 hiddenimports** (`pythonnet`, `pythonnet._pyinstaller`, `pythonnet._pyinstaller.hook-clr`).
  - `collect_all("clr_loader")` (`clr_loader==0.3.1`): coleta **21 datas**, **2 binaries** (`clr_loader\ffi\dlls\amd64\ClrLoader.dll`, `clr_loader\ffi\dlls\x86\ClrLoader.dll`) e **15 hiddenimports** (`clr_loader.*`).
  - `hiddenimports` explícitos: `backends.sensors_lhm`, `backends.rgb_openrgb`, `backends.osd_rtss`, `ui.app_window`, `ui.panel_base`, `ui.panels.*`, `openrgb`, `pystray._win32`, `PIL.*`, `clr`, `cffi`.
  - `datas` próprios: `packaging/openrgb_launcher.py` e `packaging/autostart.py` copiados para `packaging/` dentro do bundle para que `core.paths.load_packaging_module(...)` funcione congelado.

## 4. Aviso honesto sobre Antivírus e Anti-Cheat

### Falsos positivos de antivírus (Windows Defender / AVs comerciais)
- Executáveis gerados por PyInstaller **sem assinatura digital (Code Signing)** frequentemente disparam alertas heurísticos (*Windows SmartScreen* ou detecção genérica de bootloader PyInstaller).
- Adicionalmente, o driver de kernel usado pelo **LibreHardwareMonitor** para acesso Ring0 a sensores de hardware pode ser sinalizado como driver de baixo nível por soluções de segurança.
- **Mitigações recomendadas:**
  - Usar sempre o modo **one-folder** com `upx=False` (já configurado no `hwpanel.spec`).
  - Conferir integridade pelos hashes em `dist\HwPanel\SHA256SUMS.txt`.
  - Assinar o executável e o instalador com certificado de Code Signing (seção 6) antes de distribuição pública.

### Jogos com Anti-Cheat de Kernel (Vanguard, EAC, BattlEye)
- O acesso Ring0 a sensores (LibreHardwareMonitor) e o hooking de overlay (RTSS) podem entrar em conflito com sistemas anti-cheat de nível de kernel (**Riot Vanguard**, **Easy Anti-Cheat**, **BattlEye**).
- Antes de abrir jogos competitivos com anti-cheat de kernel, feche o HwPanel ou desative os backends de Sensores/OSD conforme a política do jogo.

## 5. Verificação de integridade (SHA-256)

O build gera `dist\HwPanel\SHA256SUMS.txt` contendo os hashes de `HwPanel.exe` e das DLLs principais empacotadas. Para conferir manualmente no PowerShell:

```powershell
Get-FileHash .\dist\HwPanel\HwPanel.exe -Algorithm SHA256
Get-Content .\dist\HwPanel\SHA256SUMS.txt
```

## 6. Assinatura de código opcional (`signtool.exe`)

Caso possua certificado EV/OV de assinatura de código (Windows SDK):

```powershell
# Exemplo com timestamp RFC 3161 (substitua pelo caminho/thumbprint do seu certificado)
signtool.exe sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /sha1 <THUMBPRINT> .\dist\HwPanel\HwPanel.exe
```

## 7. Instalador opcional (Inno Setup 6)

Após executar `.\packaging\build.ps1`:

```powershell
# Ajuste o caminho do ISCC.exe conforme sua instalação do Inno Setup 6
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" .\packaging\hwpanel_setup.iss
```

O instalador gerado em `dist\installer\HwPanel-Setup-0.2.0.exe`:
- Solicita privilégio de Administrador (`PrivilegesRequired=admin`).
- Instala em `{autopf}\HwPanel` (`C:\Program Files\HwPanel`).
- Cria atalhos no Menu Iniciar (e opcionalmente na Área de Trabalho).
- Na desinstalação (`[UninstallRun]`), executa `schtasks.exe /Delete /TN "HwPanel" /F` para remover eventual tarefa de autostart sem deixar lixo no Agendador de Tarefas.

## 8. Checklist de teste em máquina limpa (sem Python instalado)

Execute em uma VM ou máquina Windows 10/11 64 bits **sem Python no PATH**:

- [ ] Copiar `dist\HwPanel\` (ou executar `HwPanel-Setup-0.2.0.exe`).
- [ ] Conferir que o prompt UAC é exibido ao abrir `HwPanel.exe`.
- [ ] Verificar abertura da janela CustomTkinter sem erros de fontes/temas ausentes.
- [ ] Verificar criação de `%APPDATA%\HwPanel\logs\hwpanel.log` e `%APPDATA%\HwPanel\config.json` (sem tentar gravar em `Program Files`).
- [ ] Testar modo simulação (`HwPanel.exe --use-fakes --allow-non-admin` ou modo real com `libs\LibreHardwareMonitorLib.dll` presente).
- [ ] Testar ativação/desativação de autostart via Configurações (`schtasks /Query /TN HwPanel`).
- [ ] Testar desinstalação e confirmar que a pasta de instalação e a tarefa `HwPanel` foram removidas.
