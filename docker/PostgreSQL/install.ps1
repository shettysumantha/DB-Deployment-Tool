$ErrorActionPreference = "Stop"

$ProjectDir = $PSScriptRoot
Set-Location $ProjectDir

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    throw "Created .env from .env.example. Set unique passwords in .env, then run this script again."
}

if (Select-String -Path ".env" -Pattern "replace-with-a-long-random-password" -Quiet) {
    throw "Replace all placeholder passwords in .env before starting PostgreSQL."
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker Desktop is not installed or docker is not on PATH."
}

docker --version
if ($LASTEXITCODE -ne 0) { throw "Docker CLI is not available." }
docker compose version
if ($LASTEXITCODE -ne 0) { throw "Docker Compose is not available." }
docker info | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Docker Engine is not running. Start Docker Desktop and retry." }

docker compose pull
if ($LASTEXITCODE -ne 0) { throw "Could not pull the PostgreSQL/pgAdmin images." }
docker compose up -d
if ($LASTEXITCODE -ne 0) { throw "Could not start the services. Check whether host ports 5432 or 5050 are already in use." }

docker compose exec -T postgres psql --set=ON_ERROR_STOP=1 --username postgres --dbname docker_installation_db --file /opt/postgres-init/01-create-environment.sql
if ($LASTEXITCODE -ne 0) { throw "Database initialization failed. Check 'docker compose logs postgres'." }

docker compose ps
if ($LASTEXITCODE -ne 0) { throw "Could not read Compose service status." }
docker compose exec -T postgres pg_isready -U postgres -d docker_installation_db
if ($LASTEXITCODE -ne 0) { throw "PostgreSQL did not become ready. Check 'docker compose logs postgres'." }
