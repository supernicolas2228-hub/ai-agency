#requires -Version 5.1
# One-time GitHub login in browser + upload OpenSSH public key (no manual paste in the form).
# From repo root:  powershell -ExecutionPolicy Bypass -File .\scripts\add-github-ssh-key.ps1

$ErrorActionPreference = 'Stop'
$gh = "${env:ProgramFiles}\GitHub CLI\gh.exe"
if (-not (Test-Path $gh)) {
    Write-Error "GitHub CLI not found. Install: winget install --id GitHub.cli -e"
}

$priv = Join-Path $env:USERPROFILE '.ssh\id_ed25519'
if (-not (Test-Path $priv)) {
    Write-Error "Private key missing: $priv"
}

$keyFile = Join-Path $env:USERPROFILE '.ssh\github_key_for_github.txt'
$keyLine = ((ssh-keygen -y -f $priv) -split "`r?`n" | Where-Object { $_ } | Select-Object -First 1).Trim()
if ($keyLine -notmatch '^ssh-ed25519\s+\S+') {
    Write-Error "ssh-keygen -y failed or unexpected output: $keyLine"
}
$parts = $keyLine -split '\s+', 3
$clean = "ssh-ed25519 $($parts[1]) github-paste"
[System.IO.File]::WriteAllText($keyFile, $clean + "`n", [System.Text.UTF8Encoding]::new($false))

$prevEap = $ErrorActionPreference
$ErrorActionPreference = 'SilentlyContinue'
& $gh auth status 2>&1 | Out-Null
$ghAuthOk = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = $prevEap

if (-not $ghAuthOk) {
    Write-Host ">>> Log in to GitHub (browser or device code - follow prompts)..." -ForegroundColor Cyan
    & $gh auth login -h github.com -p https -w
}

# Default `gh auth login` token often lacks permission to add SSH keys via API.
Write-Host ">>> Grant SSH key permission: browser will open; confirm on GitHub..." -ForegroundColor Cyan
Write-Host "    (Code is copied to clipboard by gh --clipboard)" -ForegroundColor Gray
$ErrorActionPreference = 'Continue'
$browserJob = Start-Job -ScriptBlock {
    Start-Sleep -Seconds 2
    Start-Process "https://github.com/login/device"
}
try {
    & $gh auth refresh -h github.com -s write:public_key --clipboard 2>&1 | ForEach-Object { Write-Host $_ }
}
finally {
    Stop-Job $browserJob -ErrorAction SilentlyContinue
    Remove-Job $browserJob -ErrorAction SilentlyContinue
}
$ErrorActionPreference = $prevEap

$title = "laptop-$env:COMPUTERNAME-$(Get-Date -Format 'yyyy-MM-dd')"
Write-Host ">>> Uploading SSH key via API: $keyFile" -ForegroundColor Cyan
$ErrorActionPreference = 'SilentlyContinue'
$addOut = & $gh ssh-key add $keyFile --title $title 2>&1
$addCode = $LASTEXITCODE
$ErrorActionPreference = $prevEap
if ($addCode -ne 0) {
    Write-Host $addOut
    Write-Warning @"
SSH key was not added via API. Try:
  1) gh auth refresh -h github.com -s write:public_key
  2) gh ssh-key add $keyFile --title laptop-manual
Or paste the contents of $keyFile at https://github.com/settings/keys
"@
} else {
    Write-Host $addOut
}

Write-Host ">>> ssh -T git@github.com" -ForegroundColor Green
ssh -T git@github.com
