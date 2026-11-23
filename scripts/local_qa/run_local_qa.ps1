#Requires -Version 5.1
param([string] $Python)

$ErrorActionPreference = 'Stop'
$backend = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$venv = Join-Path $backend '.venv-localqa'
$venvPython = Join-Path $venv 'Scripts\python.exe'
$envFile = Join-Path $backend '.env.localqa'
$container = 'agecare_local_qa'
$label = 'io.agecare.localqa=true'
$entryModule = 'scripts.local_qa.seed_local_qa'
$mutex = New-Object System.Threading.Mutex($false, 'Local\AgeCareLocalQa')
$locked = $false

function Assert-ExitCode([int] $Code, [string] $Step) {
    if ($Code -ne 0) { throw "$Step (codigo $Code)." }
}

function New-RandomHex {
    $bytes = New-Object byte[] 32
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $generator.GetBytes($bytes)
        [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
    } finally {
        $generator.Dispose()
    }
}

Push-Location -LiteralPath $backend
try {
    try {
        $locked = $mutex.WaitOne(0)
    } catch [System.Threading.AbandonedMutexException] {
        $locked = $true
    }
    if (-not $locked) { throw 'Ya hay una ejecucion de AgeCare QA en esta sesion.' }

    if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
        if ($Python) {
            & $Python -m venv $venv
        } elseif (Get-Command py -CommandType Application -ErrorAction SilentlyContinue) {
            & py -3 -m venv $venv
        } elseif (Get-Command python -CommandType Application -ErrorAction SilentlyContinue) {
            & python -m venv $venv
        } else {
            throw 'Instala Python 3 o indica su ruta con -Python.'
        }
        Assert-ExitCode $LASTEXITCODE 'No se pudo crear el entorno Python'
    }
    & $venvPython -m pip install -r requirements.txt
    Assert-ExitCode $LASTEXITCODE 'No se pudieron instalar las dependencias'
    & $venvPython -B -m $entryModule --check-config
    Assert-ExitCode $LASTEXITCODE 'Configuracion de base de datos rechazada'

    # Get-Command puede devolver varias coincidencias (docker.exe y un script "docker"): usar solo la primera.
    $docker = @(Get-Command docker.exe -CommandType Application -ErrorAction Stop)[0].Source
    if ($env:DOCKER_HOST -and -not $env:DOCKER_CONTEXT) {
        $endpoint = $env:DOCKER_HOST
        $dockerOptions = @('--host', $endpoint)
    } else {
        $context = & $docker context show
        Assert-ExitCode $LASTEXITCODE 'No se pudo identificar el contexto de Docker'
        $endpoint = & $docker context inspect $context --format '{{.Endpoints.docker.Host}}'
        Assert-ExitCode $LASTEXITCODE 'No se pudo verificar el contexto de Docker'
        $dockerOptions = @('--context', $context)
    }
    if ($endpoint -notmatch '^npipe:////\./pipe/[a-zA-Z0-9_.-]+$') {
        throw 'Selecciona un contexto de Docker Desktop por named pipe local.'
    }
    $osType = & $docker @dockerOptions info --format '{{.OSType}}'
    Assert-ExitCode $LASTEXITCODE 'Docker no responde. Abre Docker Desktop'
    if ($osType -ne 'linux') { throw 'Docker Desktop debe usar contenedores Linux.' }

    $nameFilter = "name=^/$container$"
    $existing = & $docker @dockerOptions container ls -a --no-trunc --filter $nameFilter --format '{{.ID}}'
    Assert-ExitCode $LASTEXITCODE 'No se pudo consultar el contenedor'
    if ($existing) {
        $owned = & $docker @dockerOptions container ls -a --no-trunc --filter $nameFilter --filter "label=$label" --format '{{.ID}}'
        Assert-ExitCode $LASTEXITCODE 'No se pudo comprobar la etiqueta del contenedor'
        if ($existing -ne $owned) { throw 'Ya existe agecare_local_qa sin la etiqueta del arnes.' }
        & $docker @dockerOptions container rm -f $existing | Out-Null
        Assert-ExitCode $LASTEXITCODE 'No se pudo recrear el contenedor de QA'
    }

    $password = New-RandomHex
    $jwtSecret = New-RandomHex
    [IO.File]::WriteAllLines($envFile, [string[]]@(
        ('DATABASE_URL=postgresql+asyncpg://agecare_local_qa:{0}@127.0.0.1:55440/agecare_local_qa' -f $password)
        'DATABASE_SSL=false'
        "JWT_SECRET=$jwtSecret"
    ), [Text.Encoding]::ASCII)

    # stdin -> FIFO. Docker receives no password in its arguments or Config.Env.
    # cut removes the CR in the Windows line ending after the 64 hex digits.
    $entrypoint = 'mkfifo /tmp/agecare-password; POSTGRES_PASSWORD=$(cut -c 1-64 < /tmp/agecare-password); export POSTGRES_PASSWORD; rm /tmp/agecare-password; exec docker-entrypoint.sh postgres'
    & $docker @dockerOptions run --detach --name $container --label $label -p '127.0.0.1:55440:5432' --tmpfs '/var/lib/postgresql/data:rw,nosuid,nodev' --env 'POSTGRES_USER=agecare_local_qa' --env 'POSTGRES_DB=agecare_local_qa' --entrypoint sh postgres:16 -ec $entrypoint | Out-Null
    Assert-ExitCode $LASTEXITCODE 'No se pudo iniciar PostgreSQL de QA'
    $sendPassword = 'for attempt in 1 2 3 4 5 6 7 8 9 10; do if test -p /tmp/agecare-password; then cat > /tmp/agecare-password; exit; fi; sleep 1; done; exit 1'
    $password | & $docker @dockerOptions exec -i $container sh -ec $sendPassword
    Assert-ExitCode $LASTEXITCODE 'No se pudo entregar la credencial efimera a PostgreSQL'
    $password = $jwtSecret = $null

    Write-Host 'Esperando a PostgreSQL en 127.0.0.1:55440...'
    $ready = $false
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        & $docker @dockerOptions exec $container pg_isready -q -h 127.0.0.1 -p 5432 -U agecare_local_qa -d agecare_local_qa
        if ($LASTEXITCODE -eq 0) {
            $ready = $true
            break
        }
        Start-Sleep -Seconds 1
    }
    if (-not $ready) { throw 'PostgreSQL de QA no estuvo disponible en 60 intentos.' }

    & $venvPython -B -m $entryModule --start
    Assert-ExitCode $LASTEXITCODE 'El backend de QA termino con un error'
} finally {
    Pop-Location
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
