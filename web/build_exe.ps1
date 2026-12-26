# Build script para gerar o executável portátil único ControleFinanceiro.exe (sem janela CMD + ícone próprio)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$workDir = Join-Path $env:TEMP "pyi_build_controle_financeiro"
$iconPath = Join-Path $PSScriptRoot "static\img\app_icon.ico"

$iconArgs = @()
if (Test-Path -LiteralPath $iconPath) {
    $iconArgs = @("--icon", $iconPath)
}

.\.venv\Scripts\pyinstaller.exe `
    --noconfirm `
    --clean `
    --onefile `
    --noconsole `
    @iconArgs `
    --workpath $workDir `
    --name "ControleFinanceiro" `
    --add-data "templates;templates" `
    --add-data "static;static" `
    --hidden-import "openpyxl" `
    --hidden-import "waitress" `
    launcher.py

if ($LASTEXITCODE -ne 0) {
    Write-Error "Falha ao gerar o executável (verifique se o ControleFinanceiro.exe está fechado)."
    exit $LASTEXITCODE
}

Write-Output ""
Write-Output "Build concluído! Executável gerado em: $PSScriptRoot\dist\ControleFinanceiro.exe"
