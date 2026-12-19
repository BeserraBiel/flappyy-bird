<#
.SYNOPSIS
    Gera o bundle PyInstaller one-folder do HwPanel no Windows.

.DESCRIPTION
    Executa PyInstaller a partir da raiz do projeto hwpanel/, valida a geração
    de dist\HwPanel\HwPanel.exe, verifica a presença das DLLs do
    LibreHardwareMonitor e grava dist\HwPanel\SHA256SUMS.txt.

.PARAMETER DebugConsole
    Habilita console visível no executável gerado (HWPANEL_BUILD_CONSOLE=1).

.PARAMETER Clean
    Passa --clean ao PyInstaller e remove diretórios build/ e dist/HwPanel/ antes do build.

.EXAMPLE
    .\packaging\build.ps1
    .\packaging\build.ps1 -DebugConsole -Clean
#>
[CmdletBinding()]
param(
    [switch]$DebugConsole,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
$SpecPath = Join-Path $ScriptDir "hwpanel.spec"
$VenvPyInstaller = Join-Path $ProjectRoot ".venv\Scripts\pyinstaller.exe"

if (-not (Test-Path -Path $SpecPath -PathType Leaf)) {
    throw "Spec não encontrado em: $SpecPath"
}

if (Test-Path -Path $VenvPyInstaller -PathType Leaf) {
    $PyInstallerCmd = $VenvPyInstaller
} else {
    $Found = Get-Command pyinstaller -ErrorAction SilentlyContinue
    if (-not $Found) {
        throw "PyInstaller não encontrado em .venv\Scripts\pyinstaller.exe nem no PATH."
    }
    $PyInstallerCmd = $Found.Source
}

$LhmDll = Join-Path $ProjectRoot "libs\LibreHardwareMonitorLib.dll"
if (-not (Test-Path -Path $LhmDll -PathType Leaf)) {
    Write-Warning "libs\LibreHardwareMonitorLib.dll não encontrada. O bundle será gerado sem sensores LHM reais."
}

$PreviousConsoleEnv = $env:HWPANEL_BUILD_CONSOLE
Push-Location $ProjectRoot
try {
    if ($DebugConsole) {
        $env:HWPANEL_BUILD_CONSOLE = "1"
        Write-Host "[HwPanel Build] Modo: DEBUG CONSOLE (HWPANEL_BUILD_CONSOLE=1)" -ForegroundColor Yellow
    } else {
        $env:HWPANEL_BUILD_CONSOLE = "0"
        Write-Host "[HwPanel Build] Modo: RELEASE WINDOWED (HWPANEL_BUILD_CONSOLE=0)" -ForegroundColor Cyan
    }

    $ArgsList = @("--noconfirm")
    if ($Clean) {
        Write-Host "[HwPanel Build] Limpando artefatos anteriores (build/ e dist\HwPanel)..." -ForegroundColor Yellow
        $BuildDir = Join-Path $ProjectRoot "build"
        $DistAppDir = Join-Path $ProjectRoot "dist\HwPanel"
        if (Test-Path -Path $BuildDir) {
            Remove-Item -Path $BuildDir -Recurse -Force
        }
        if (Test-Path -Path $DistAppDir) {
            Remove-Item -Path $DistAppDir -Recurse -Force
        }
        $ArgsList += "--clean"
    }
    $ArgsList += "packaging\hwpanel.spec"

    Write-Host "[HwPanel Build] Executando: $PyInstallerCmd $($ArgsList -join ' ')"
    & $PyInstallerCmd @ArgsList
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller falhou com código de saída $LASTEXITCODE."
    }

    $DistDir = Join-Path $ProjectRoot "dist\HwPanel"
    $ExePath = Join-Path $DistDir "HwPanel.exe"
    if (-not (Test-Path -Path $ExePath -PathType Leaf)) {
        throw "Build concluído sem gerar o executável esperado: $ExePath"
    }

    Write-Host "[HwPanel Build] Calculando SHA-256 dos artefatos principais..."
    $ChecksumFile = Join-Path $DistDir "SHA256SUMS.txt"
    $FilesToHash = New-Object System.Collections.Generic.List[string]
    $FilesToHash.Add($ExePath)

    $BundledDlls = Get-ChildItem -Path $DistDir -Recurse -Filter "*.dll" -File |
        Where-Object { $_.Name -in @("LibreHardwareMonitorLib.dll", "HidSharp.dll", "Python.Runtime.dll", "ClrLoader.dll") }
    foreach ($Dll in $BundledDlls) {
        $FilesToHash.Add($Dll.FullName)
    }

    $HashLines = foreach ($TargetFile in $FilesToHash) {
        $HashObj = Get-FileHash -Path $TargetFile -Algorithm SHA256
        $RelPath = $TargetFile.Substring($DistDir.Length).TrimStart('\')
        "{0}  {1}" -f $HashObj.Hash.ToLowerInvariant(), $RelPath
    }
    Set-Content -Path $ChecksumFile -Value $HashLines -Encoding UTF8

    Write-Host "[HwPanel Build] Sucesso! Executável: $ExePath" -ForegroundColor Green
    Write-Host "[HwPanel Build] Checksums gravados em: $ChecksumFile" -ForegroundColor Green
}
finally {
    if ($null -eq $PreviousConsoleEnv) {
        Remove-Item Env:\HWPANEL_BUILD_CONSOLE -ErrorAction SilentlyContinue
    } else {
        $env:HWPANEL_BUILD_CONSOLE = $PreviousConsoleEnv
    }
    Pop-Location
}
