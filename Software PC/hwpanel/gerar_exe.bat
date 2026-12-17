@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ============================================================
echo  HwPanel - Gerador de Executavel de Teste (PyInstaller)
echo ============================================================
echo Pasta do projeto: %CD%
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [ERRO] Ambiente virtual .venv nao encontrado em %CD%\.venv
    echo Crie o venv primeiro: python -m venv .venv ^&^& .\.venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

call ".venv\Scripts\activate.bat"

echo [1/3] Garantindo PyInstaller instalado no .venv...
".venv\Scripts\python.exe" -m pip show pyinstaller >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install --quiet pyinstaller
)
if errorlevel 1 (
    echo [ERRO] Falha ao instalar/verificar PyInstaller no .venv.
    pause
    exit /b 1
)

set "DLL_ARGS="
if exist "libs\*.dll" (
    echo [2/3] DLLs encontradas em libs\ - incluindo como binarios...
    set "DLL_ARGS=--add-binary "%~dp0libs\*.dll;libs""
) else (
    echo [AVISO] Nenhuma DLL encontrada em libs\ ^(ex.: LibreHardwareMonitorLib.dll^).
    echo         O executavel sera gerado sem sensores LHM reais ate copiar as DLLs em libs\.
)

echo [3/3] Gerando dist\HwPanel\HwPanel.exe ^(--onedir --uac-admin --console^)...
".venv\Scripts\pyinstaller.exe" ^
    --noconfirm ^
    --clean ^
    --onedir ^
    --uac-admin ^
    --console ^
    --name HwPanel ^
    --specpath packaging ^
    %DLL_ARGS% ^
    --add-data "%~dp0libs;libs" ^
    --add-data "%~dp0packaging\openrgb_launcher.py;packaging" ^
    --add-data "%~dp0packaging\autostart.py;packaging" ^
    --collect-all pythonnet ^
    --collect-all clr_loader ^
    --collect-all customtkinter ^
    --collect-all pystray ^
    --collect-all PIL ^
    --hidden-import backends.sensors_lhm ^
    --hidden-import backends.rgb_openrgb ^
    --hidden-import backends.osd_rtss ^
    --hidden-import openrgb ^
    --hidden-import ui.app_window ^
    --hidden-import ui.theme ^
    --hidden-import ui.tray ^
    --hidden-import ui.compact_window ^
    --hidden-import ui.wizard ^
    --hidden-import ui.prefs_widgets ^
    --hidden-import core.alerts ^
    --hidden-import core.hardware_tree ^
    --hidden-import ui.panels.dashboard ^
    --hidden-import ui.panels.hardware ^
    --hidden-import ui.panels.alerts ^
    --hidden-import ui.panels.lighting ^
    --hidden-import ui.panels.status ^
    --hidden-import ui.panels.rgb ^
    --hidden-import ui.panels.osd ^
    --hidden-import ui.panels.settings ^
    app.py

if errorlevel 1 (
    echo.
    echo [ERRO] Build do PyInstaller falhou! Verifique as mensagens acima.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo  BUILD CONCLUIDO COM SUCESSO!
echo  Executavel: %CD%\dist\HwPanel\HwPanel.exe
echo  IMPORTANTE: mantenha a pasta dist\HwPanel inteira junta
echo              e execute como Administrador ^(UAC^).
echo ============================================================
echo.
pause
endlocal
