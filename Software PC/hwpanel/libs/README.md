# Dependências Binárias (`libs/`)

Coloque nesta pasta as DLLs oficiais do **LibreHardwareMonitor** (build **.NET Framework 4.7.2** recomendada para `pythonnet` no Windows, ou **.NET 8+** com `coreclr`):

- `LibreHardwareMonitorLib.dll`
- `HidSharp.dll`

> **Segurança:** Baixe exclusivamente da página oficial de Releases do projeto `LibreHardwareMonitor/LibreHardwareMonitor` no GitHub e desbloqueie os arquivos caso o Windows marque *Zone.Identifier* (`Unblock-File .\libs\*.dll` no PowerShell).
