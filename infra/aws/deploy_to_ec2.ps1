# Faz deploy do app Flask (web/) na EC2 privada via S3 + AWS SSM — ZERO SSH, ZERO porta 22 aberta!
param(
    [string]$Region = "us-east-1",
    [string]$InstanceId = "",
    [string]$BucketName = ""
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$tfDir = Join-Path $PSScriptRoot "terraform"
$webDir = Join-Path $repoRoot "web"
$pythonExe = Join-Path $webDir ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $pythonExe)) {
    $pythonExe = "python"
}

# Lê outputs automaticamente do Terraform se não forem informados por parâmetro
if (-not $InstanceId -or -not $BucketName) {
    $tfCmd = Get-Command terraform -ErrorAction SilentlyContinue
    if (-not $tfCmd) {
        throw "Informe -InstanceId e -BucketName ou instale o Terraform para leitura automática dos outputs."
    }
    Push-Location $tfDir
    try {
        if (-not $InstanceId) { $InstanceId = (terraform output -raw instance_id).Trim() }
        if (-not $BucketName) { $BucketName = (terraform output -raw s3_backup_bucket).Trim() }
    } finally {
        Pop-Location
    }
}

Write-Output "=== Deploy seguro via S3 + AWS SSM ==="
Write-Output "Instance ID : $InstanceId"
Write-Output "S3 Bucket   : $BucketName"
Write-Output "Regiao      : $Region"

# 1. Empacota apenas os arquivos de runtime da pasta web/ (sem .venv, dist, build, data ou .exe)
$tmpTar = Join-Path $env:TEMP "app-financeiro-web-release.tar.gz"
$tmpPackPy = Join-Path $env:TEMP "app-financeiro-pack.py"
$tmpParams = Join-Path $env:TEMP "app-financeiro-ssm-params.json"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

$packCode = @'
import sys
import tarfile
from pathlib import Path

web_dir = Path(sys.argv[1])
out_tar = Path(sys.argv[2])
exclude_dirs = {".venv", "__pycache__", "build", "dist", "data", "tests"}
exclude_exts = {".exe", ".spec", ".pyc", ".pyo", ".bat", ".ps1"}

with tarfile.open(out_tar, "w:gz") as tf:
    for p in web_dir.rglob("*"):
        rel = p.relative_to(web_dir)
        if any(part in exclude_dirs for part in rel.parts):
            continue
        if p.is_file() and (p.suffix.lower() in exclude_exts or p.suffix.lower() == ".env" or p.name == ".env"):
            continue
        if p.is_file():
            tf.add(p, arcname=rel.as_posix())

print(f"Pacote criado: {out_tar} ({out_tar.stat().st_size / 1024:.1f} KB)")
'@

try {
    [System.IO.File]::WriteAllText($tmpPackPy, $packCode, $utf8NoBom)
    & $pythonExe $tmpPackPy $webDir $tmpTar
    if ($LASTEXITCODE -ne 0) { throw "Falha ao empacotar pasta web/." }

    # 2. Envia pacote para o bucket S3 privado com criptografia AES256
    $s3Uri = "s3://$BucketName/deploy/web-release.tar.gz"
    aws s3 cp $tmpTar $s3Uri --region $Region --sse AES256
    if ($LASTEXITCODE -ne 0) { throw "Falha ao subir pacote para o S3." }

    # 3. Dispara comando remoto via AWS Systems Manager (sem SSH!)
    $remoteCmds = @(
        "set -euo pipefail",
        "mkdir -p /opt/app-financeiro/app /opt/app-financeiro/data",
        "chown -R 1000:1000 /opt/app-financeiro/data",
        "aws s3 cp $s3Uri /tmp/web-release.tar.gz",
        "rm -rf /opt/app-financeiro/app/*",
        "tar -xzf /tmp/web-release.tar.gz -C /opt/app-financeiro/app",
        "rm -f /tmp/web-release.tar.gz",
        "cp /opt/app-financeiro/app.env /opt/app-financeiro/app/app.env",
        "chmod 600 /opt/app-financeiro/app/app.env",
        "cd /opt/app-financeiro/app && docker build -t controle-financeiro:latest . && docker compose up -d --no-build --force-recreate",
        "timeout 20 tailscale serve --bg http://127.0.0.1:5000 || true",
        "sleep 3",
        "curl -fsS http://127.0.0.1:5000/api/health",
        "echo ''",
        "echo '=== URL PRIVADA TAILSCALE ==='",
        "tailscale status --json | python3 -c ""import json,sys; d=json.load(sys.stdin); print('https://' + d['Self']['DNSName'].rstrip('.'))"""
    )

    $paramsJson = @{ commands = $remoteCmds } | ConvertTo-Json -Compress
    [System.IO.File]::WriteAllText($tmpParams, $paramsJson, $utf8NoBom)

    $cmdId = aws ssm send-command `
        --region $Region `
        --instance-ids $InstanceId `
        --document-name "AWS-RunShellScript" `
        --comment "Deploy Controle Financeiro (Docker + Tailscale)" `
        --parameters "file://$tmpParams" `
        --query "Command.CommandId" `
        --output text

    if ($LASTEXITCODE -ne 0 -or -not $cmdId) {
        throw "Falha ao enviar comando SSM. Aguarde ~2 min após o terraform apply para o SSM Agent ficar online."
    }

    Write-Output "Comando SSM enviado: $cmdId — aguardando build do container na EC2..."
    Start-Sleep -Seconds 5

    for ($i = 0; $i -lt 72; $i++) {
        $inv = aws ssm get-command-invocation `
            --region $Region `
            --command-id $cmdId `
            --instance-id $InstanceId `
            --output json | ConvertFrom-Json
        $st = $inv.Status
        if ($st -in @("Success", "Failed", "Cancelled", "TimedOut")) {
            Write-Output ""
            Write-Output "=== STATUS SSM: $st ==="
            if ($inv.StandardOutputContent) { Write-Output $inv.StandardOutputContent }
            if ($inv.StandardErrorContent) { Write-Output "--- STDERR ---"; Write-Output $inv.StandardErrorContent }
            if ($st -ne "Success") { exit 1 }
            exit 0
        }
        if (($i % 3) -eq 0) { Write-Output "  ... ainda executando ($st, $($i * 5)s) ..." }
        Start-Sleep -Seconds 5
    }

    throw "Tempo limite aguardando término do comando SSM ($cmdId)."
} finally {
    Remove-Item -LiteralPath $tmpTar -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $tmpPackPy -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $tmpParams -Force -ErrorAction SilentlyContinue
}
