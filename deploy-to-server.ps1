# Запуск из папки ai-agency в PowerShell:
#   $env:DEPLOY_USER = "root"
#   $env:DEPLOY_HOST = "1.2.3.4"
#   $env:DEPLOY_PATH = "/opt/ai-agency"
#   .\deploy-to-server.ps1
#
# Нужен OpenSSH (ssh/scp) в Windows — обычно уже есть.

param(
    [string]$DeployUser = $env:DEPLOY_USER,
    [string]$DeployHost = $env:DEPLOY_HOST,
    [string]$DeployPath = $(if ($env:DEPLOY_PATH) { $env:DEPLOY_PATH } else { "/opt/ai-agency" })
)

if (-not $DeployUser -or -not $DeployHost) {
    Write-Error "Задай `$env:DEPLOY_USER и `$env:DEPLOY_HOST"
    exit 1
}

$here = $PSScriptRoot
Set-Location $here

Write-Host "==> Создание каталога на сервере"
ssh "${DeployUser}@${DeployHost}" "mkdir -p '$DeployPath'"

Write-Host "==> Синхронизация (tar по SSH)"
# Исключения как в .gitignore; архив из текущей папки
$items = Get-ChildItem -Force | Where-Object { $_.Name -ne '.git' -and $_.Name -ne 'logs' }
# Упрощённо: шлём всю папку кроме .git и logs через tar если есть tar.exe (Windows 10+)
$tarExe = Get-Command tar -ErrorAction SilentlyContinue
if ($tarExe) {
    & tar -czf - --exclude='.git' --exclude='logs' --exclude='__pycache__' -C $here . | ssh "${DeployUser}@${DeployHost}" "cd '$DeployPath' && tar -xzf -"
} else {
    Write-Error "Нет tar.exe. Установи Git for Windows или используй WSL: bash ./deploy-to-server.sh"
    exit 1
}

Write-Host "==> pip и pm2 на сервере"
$remote = @"
set -e
cd '$DeployPath'
python3 -m pip install --user -q -r requirements.txt || python3 -m pip install -q -r requirements.txt
command -v pm2 >/dev/null 2>&1 || { echo 'npm i -g pm2 на сервере'; exit 1; }
pm2 delete swarm-gemini swarm-claude-code swarm-kimi swarm-perplexity swarm-media 2>/dev/null || true
pm2 start ecosystem.config.cjs
pm2 save
pm2 status
"@
ssh "${DeployUser}@${DeployHost}" bash -c $remote

Write-Host "==> Готово."
