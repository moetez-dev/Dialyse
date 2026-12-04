<#
    PFA-Dialyse launcher / stopper.

    Discovers the stack from docker-compose.yml (web, api, ai, mqtt, listener,
    css). It never kills an unknown process: a port conflict is reported and
    left to the operator. Ollama is started only when it is not already
    listening, and only the process started here is stopped later (PID file).

    Actions: start | stop | status
    Usage:   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/pfa_launcher.ps1 -Action start
#>

param(
    [ValidateSet('start', 'stop', 'status')]
    [string]$Action = 'start',
    [switch]$NoBrowser,
    [int]$TimeoutSeconds = 240
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$RunDir = Join-Path $RepoRoot 'artifacts\launcher'
New-Item -ItemType Directory -Force -Path $RunDir | Out-Null
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$LogFile = Join-Path $RunDir ("{0}-{1}.log" -f $Action, $Stamp)
$OllamaPidFile = Join-Path $RunDir 'ollama.pid'

$script:Failures = @()
$script:Warnings = @()

function Log {
    param([string]$Message, [string]$Color = 'Gray')
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $Message
    Write-Host $line -ForegroundColor $Color
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
}

function Warn([string]$Message) {
    $script:Warnings += $Message
    Log "AVERTISSEMENT: $Message" 'Yellow'
}

function Fail([string]$Message) {
    $script:Failures += $Message
    Log "ECHEC: $Message" 'Red'
}

function Get-PortState {
    param([int]$Port)
    $conn = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $conn) { return $null }
    $procName = 'inconnu'
    if ($conn.OwningProcess) {
        $p = Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue
        if ($p) { $procName = $p.ProcessName }
    }
    return [pscustomobject]@{ Port = $Port; PID = $conn.OwningProcess; Process = $procName }
}

function Invoke-Logged {
    # PowerShell 5.1 transforme les lignes stderr d'une commande native en
    # erreurs terminantes quand ErrorActionPreference=Stop (Docker ecrit sa
    # progression sur stderr). On capture les deux flux sans interrompre.
    param(
        [Parameter(Mandatory = $true)][string[]]$Command
    )
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Command[0] $Command[1..($Command.Length - 1)] 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    foreach ($line in @($output)) { Log ("  {0}" -f $line) }
    return $code
}

function Get-ComposeRunningServices {
    try {
        $previous = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $lines = & docker compose ps --services --filter 'status=running' 2>$null
            $code = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $previous
        }
        if ($code -ne 0) { return @() }
        return @($lines | Where-Object { $_ -and $_.Trim() })
    } catch {
        return @()
    }
}

function Test-Http {
    param([string]$Url, [int[]]$Accept = @(200))
    try {
        # -ErrorAction SilentlyContinue : PowerShell 5.1 traite un 3xx comme une
        # erreur terminante quand ErrorActionPreference=Stop, tout en renvoyant
        # quand meme l'objet reponse. On veut lire le code 302, pas echouer.
        $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 15 -MaximumRedirection 0 -ErrorAction SilentlyContinue
        $code = if ($response) { [int]$response.StatusCode } else { 0 }
    } catch {
        if ($_.Exception.Response) {
            $code = [int]$_.Exception.Response.StatusCode.value__
        } else {
            $code = 0
        }
    }
    return [pscustomobject]@{
        Url = $Url
        Code = $code
        Ok = ($Accept -contains $code)
    }
}

function Ensure-Docker {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Fail 'Docker introuvable dans le PATH. Installer Docker Desktop.'
        return $false
    }
    & docker info *> $null
    if ($LASTEXITCODE -eq 0) { return $true }

    Log 'Moteur Docker arrete : tentative de demarrage de Docker Desktop...' 'Yellow'
    $candidates = @(
        (Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Docker\Docker\Docker Desktop.exe')
    )
    $exe = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if (-not $exe) {
        Fail 'Docker Desktop introuvable. Demarrer le moteur Docker manuellement.'
        return $false
    }
    Start-Process -FilePath $exe | Out-Null
    $deadline = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 3
        & docker info *> $null
        if ($LASTEXITCODE -eq 0) {
            Log 'Moteur Docker pret.' 'Green'
            return $true
        }
    }
    Fail 'Le moteur Docker ne repond pas apres 120 s.'
    return $false
}

function Ensure-Ollama {
    $health = 'http://127.0.0.1:11434/api/tags'
    try {
        Invoke-RestMethod -Uri $health -TimeoutSec 3 | Out-Null
        Log 'Ollama deja joignable sur 127.0.0.1:11434.' 'Green'
    } catch {
        $ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
        if (-not $ollama) {
            $fallback = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
            if (Test-Path $fallback) { $ollama = $fallback }
        }
        if (-not $ollama) {
            Warn 'Ollama absent : le chemin image/OCR sera degrade (aucune valeur inventee).'
            return
        }
        Log 'Demarrage du serveur Ollama...' 'Yellow'
        $proc = Start-Process -FilePath $ollama -ArgumentList 'serve' -WindowStyle Hidden -PassThru
        Set-Content -Path $OllamaPidFile -Value $proc.Id -Encoding ASCII
        $deadline = (Get-Date).AddSeconds(60)
        $ready = $false
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 1
            try {
                Invoke-RestMethod -Uri $health -TimeoutSec 2 | Out-Null
                $ready = $true
                break
            } catch { }
        }
        if (-not $ready) {
            Warn 'Ollama ne repond pas : OCR indisponible, telemetrie MQTT toujours valide.'
            return
        }
        Log ("Serveur Ollama pret (PID {0})." -f $proc.Id) 'Green'
    }

    try {
        $tags = Invoke-RestMethod -Uri $health -TimeoutSec 5
        $names = @($tags.models | ForEach-Object { $_.name })
        if ($names -match '^qwen2\.5vl') {
            Log 'Modele vision qwen2.5vl present.' 'Green'
        } else {
            Warn ("Modele qwen2.5vl absent. Modeles: {0}" -f ($names -join ', '))
        }
    } catch {
        Warn 'Impossible de lister les modeles Ollama.'
    }
}

function Show-Status {
    Log '=== Services Docker Compose ==='
    Invoke-Logged -Command @('docker', 'compose', 'ps', '--all') | Out-Null
    Log '=== Endpoints ==='
    $checks = @(
        @{ Name = 'Web'; Url = 'http://localhost:3000/'; Accept = @(200) },
        @{ Name = 'Connexion'; Url = 'http://localhost:3000/connexion/'; Accept = @(200) },
        @{ Name = 'Surveillance'; Url = 'http://localhost:3000/monitoring/surveillance/'; Accept = @(200) },
        @{ Name = 'Dashboard'; Url = 'http://localhost:3000/monitoring/dashboard/'; Accept = @(200) },
        @{ Name = 'Admin Django'; Url = 'http://localhost:8000/admin/'; Accept = @(200, 302) },
        @{ Name = 'API live (anonyme)'; Url = 'http://localhost:8000/api/monitoring/live/'; Accept = @(401, 403) },
        @{ Name = 'IA /health'; Url = 'http://localhost:8001/health'; Accept = @(200) }
    )
    foreach ($check in $checks) {
        $result = Test-Http -Url $check.Url -Accept $check.Accept
        if ($result.Ok) {
            Log ("  OK    {0,-22} HTTP {1}" -f $check.Name, $result.Code) 'Green'
        } else {
            Fail ("{0,-22} HTTP {1} (attendu {2})" -f $check.Name, $result.Code, ($check.Accept -join '/'))
        }
    }
    try {
        $ai = Invoke-RestMethod -Uri 'http://localhost:8001/health' -TimeoutSec 10
        Log ("IA: status={0} model_available={1} model={2}" -f $ai.status, $ai.model_available, $ai.model)
        if ($ai.status -ne 'ok') { Warn ('Service IA degrade: ' + $ai.detail) }
    } catch { }
}

function Invoke-Start {
    Log "=== Demarrage PFA-Dialyse ($Stamp) ===" 'Cyan'
    if (-not (Ensure-Docker)) { return }

    if (-not (Test-Path (Join-Path $RepoRoot '.env'))) {
        Fail '.env absent a la racine. Copier .env.example vers .env avant le demarrage.'
        return
    }

    $running = Get-ComposeRunningServices
    $portOwners = @{
        3000 = 'web'; 8000 = 'api'; 8001 = 'ai'; 1883 = 'mqtt'; 9001 = 'mqtt'
    }
    foreach ($port in ($portOwners.Keys | Sort-Object)) {
        $state = Get-PortState -Port $port
        if ($state) {
            $service = $portOwners[$port]
            if ($running -contains $service) {
                Log ("Port {0} deja utilise par le service Compose '{1}' (attendu)." -f $port, $service)
            } else {
                Fail ("Port {0} occupe par '{1}' (PID {2}) et le service '{3}' ne tourne pas. " +
                      "Liberer le port ou arreter le processus avec l'accord de son proprietaire." -f `
                      $port, $state.Process, $state.PID, $service)
            }
        }
    }
    if ($script:Failures.Count -gt 0) { return }

    Ensure-Ollama

    Log 'docker compose up -d --wait ...' 'Cyan'
    $upCode = Invoke-Logged -Command @('docker', 'compose', 'up', '-d', '--wait', '--wait-timeout', "$TimeoutSeconds")
    if ($upCode -ne 0) {
        Fail "docker compose up a echoue (code $upCode). Voir les journaux ci-dessous."
        Invoke-Logged -Command @('docker', 'compose', 'ps', '--all') | Out-Null
        Invoke-Logged -Command @('docker', 'compose', 'logs', '--tail', '40') | Out-Null
        return
    }

    Show-Status

    $required = @(
        'http://localhost:3000/',
        'http://localhost:3000/connexion/',
        'http://localhost:8000/admin/',
        'http://localhost:8001/health'
    )
    $allReady = $true
    foreach ($url in $required) {
        $r = Test-Http -Url $url -Accept @(200, 302)
        if (-not $r.Ok) { $allReady = $false }
    }

    if ($script:Failures.Count -eq 0 -and $allReady) {
        Log '=== Tous les services requis sont prets ===' 'Green'
        Log 'Web       : http://localhost:3000/'
        Log 'Connexion : http://localhost:3000/connexion/'
        Log 'Admin     : http://localhost:8000/admin/'
        Log 'IA        : http://localhost:8001/health'
        Log 'MQTT      : localhost:1883 (TCP) / localhost:9001 (WebSocket)'
        if (-not $NoBrowser) {
            Log 'Ouverture du navigateur...'
            Start-Process 'http://localhost:3000/' | Out-Null
        }
    } else {
        Log '=== Demarrage incomplet : voir les echecs ci-dessus ===' 'Yellow'
        if ($script:Warnings.Count -gt 0) {
            Log ('Avertissements: ' + ($script:Warnings -join ' | ')) 'Yellow'
        }
    }
}

function Invoke-Stop {
    Log "=== Arret PFA-Dialyse ($Stamp) ===" 'Cyan'
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Fail 'Docker introuvable dans le PATH.'
        return
    }
    Log 'Arret des conteneurs du projet (volumes et base conserves)...'
    Invoke-Logged -Command @('docker', 'compose', 'stop') | Out-Null

    if (Test-Path $OllamaPidFile) {
        $pidText = (Get-Content $OllamaPidFile -Raw).Trim()
        $ollamaPid = 0
        if ([int]::TryParse($pidText, [ref]$ollamaPid)) {
            $proc = Get-Process -Id $ollamaPid -ErrorAction SilentlyContinue
            if ($proc -and $proc.ProcessName -match '^ollama') {
                Log ("Arret du serveur Ollama demarre par ce lanceur (PID {0})." -f $ollamaPid) 'Yellow'
                Stop-Process -Id $ollamaPid -Force -ErrorAction SilentlyContinue
            } else {
                Log 'Le PID Ollama enregistre ne correspond plus a un processus Ollama : ignore.'
            }
        }
        Remove-Item $OllamaPidFile -Force -ErrorAction SilentlyContinue
    } else {
        Log 'Aucun serveur Ollama demarre par ce lanceur : aucun processus Ollama arrete.'
    }

    Log '=== Arret termine. La base db.sqlite3 et les volumes sont conserves. ===' 'Green'
}

try {
    switch ($Action) {
        'start'  { Invoke-Start }
        'stop'   { Invoke-Stop }
        'status' { Show-Status }
    }
} catch {
    Fail ("Exception: " + $_.Exception.Message)
} finally {
    if ($script:Failures.Count -gt 0) {
        Log ("RESUME: {0} echec(s), {1} avertissement(s). Journal: {2}" -f `
            $script:Failures.Count, $script:Warnings.Count, $LogFile) 'Red'
        exit 1
    }
    Log ("RESUME: OK, {0} avertissement(s). Journal: {1}" -f `
        $script:Warnings.Count, $LogFile) 'Green'
    exit 0
}
