param([switch]$NoBrowser)
$ErrorActionPreference = "SilentlyContinue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

# Load optional .env into process environment
$envFile = Join-Path $Root ".env"
if (Test-Path $envFile) {
    Get-Content $envFile | ForEach-Object {
        $line = $_.Trim()
        if ($line -and -not $line.StartsWith("#")) {
            $eq = $line.IndexOf("=")
            if ($eq -gt 0) {
                $k = $line.Substring(0, $eq).Trim()
                $v = $line.Substring($eq + 1).Trim()
                if ($k) { Set-Item -Path "env:$k" -Value $v }
            }
        }
    }
}

$HostAddr = if ($env:YT_DIGEST_HOST) { $env:YT_DIGEST_HOST } else { "127.0.0.1" }
$Port = if ($env:YT_DIGEST_PORT) { $env:YT_DIGEST_PORT } else { "8000" }
$HealthUrl = "http://${HostAddr}:${Port}/api/health"
$AppUrl = "http://${HostAddr}:${Port}/"

function Test-UrlOk([string]$Url) {
    try {
        $res = Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec 1
        return ($res.StatusCode -eq 200)
    } catch {
        return $false
    }
}

# 1. Start Ollama silently if not already running
if (-not (Test-UrlOk "http://127.0.0.1:11434/api/tags")) {
    $ollamaExe = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
    if (Test-Path $ollamaExe) {
        Start-Process -FilePath $ollamaExe -ArgumentList "serve" -WindowStyle Hidden
        Start-Sleep -Milliseconds 1200
    }
}

# 2. Start YT Digest FastAPI backend detached if not already running
if (-not (Test-UrlOk $HealthUrl)) {
    $dataDir = Join-Path $Root "data"
    if (-not (Test-Path $dataDir)) { New-Item -ItemType Directory -Path $dataDir | Out-Null }

    $pyExe = Join-Path $Root ".venv\Scripts\python.exe"
    if (-not (Test-Path $pyExe)) { $pyExe = "python.exe" }

    $outLog = Join-Path $dataDir "server.log"
    $errLog = Join-Path $dataDir "server.err.log"
    Start-Process -FilePath $pyExe `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", $HostAddr, "--port", $Port `
        -WorkingDirectory $Root `
        -WindowStyle Hidden `
        -RedirectStandardOutput $outLog `
        -RedirectStandardError $errLog

    # Wait up to 15s for health endpoint so PWA opens fully populated
    for ($i = 0; $i -lt 38; $i++) {
        Start-Sleep -Milliseconds 400
        if (Test-UrlOk $HealthUrl) { break }
    }
}

# 3. Ensure Tailscale Serve HTTPS proxy is active if enabled & installed
if ($env:YT_DIGEST_ALLOW_TAILSCALE -eq "1" -and $HostAddr -eq "127.0.0.1") {
    $tsExe = (Get-Command "tailscale.exe" -ErrorAction SilentlyContinue).Source
    if (-not $tsExe -and (Test-Path "C:\Program Files\Tailscale\tailscale.exe")) {
        $tsExe = "C:\Program Files\Tailscale\tailscale.exe"
    }
    if ($tsExe) {
        Start-Process -FilePath $tsExe -ArgumentList "serve", "--bg", $Port -WindowStyle Hidden
        Start-Process -FilePath $tsExe -ArgumentList "serve", "--bg", "--tcp=$Port", "tcp://127.0.0.1:$Port" -WindowStyle Hidden
    }
}

# 4. Launch Chrome PWA app window (skipped when started silently via Startup/autostart)
if (-not $NoBrowser) {
    $chromeProxy = "C:\Program Files\Google\Chrome\Application\chrome_proxy.exe"
    if (-not (Test-Path $chromeProxy)) {
        $chromeProxy = "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome_proxy.exe"
    }
    $pwaShortcut = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Chrome Apps\YT Digest.lnk"

    if ($env:YT_DIGEST_CHROME_APP_ID -and (Test-Path $chromeProxy)) {
        Start-Process -FilePath $chromeProxy -ArgumentList "--profile-directory=Default", "--app-id=$($env:YT_DIGEST_CHROME_APP_ID)"
    } elseif (Test-Path $pwaShortcut) {
        Start-Process -FilePath $pwaShortcut
    } else {
        $chromeExe = (Get-Command "chrome.exe" -ErrorAction SilentlyContinue).Source
        if (-not $chromeExe -and (Test-Path "C:\Program Files\Google\Chrome\Application\chrome.exe")) {
            $chromeExe = "C:\Program Files\Google\Chrome\Application\chrome.exe"
        }
        if ($chromeExe) {
            Start-Process -FilePath $chromeExe -ArgumentList "--app=$AppUrl"
        } else {
            Start-Process $AppUrl
        }
    }
}
