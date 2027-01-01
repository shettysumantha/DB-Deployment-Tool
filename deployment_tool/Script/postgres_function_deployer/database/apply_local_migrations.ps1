param(
    [ValidateSet("development_db", "testing_db", "deployment_db", "docker_installation_db")]
    [string]$Database = "testing_db"
)

$ErrorActionPreference = "Stop"

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..\..")).Path
$ApplicationRoot = Split-Path $PSScriptRoot -Parent
$DockerDirectory = Join-Path $ProjectRoot "docker\PostgreSQL"
$ComposeFile = Join-Path $DockerDirectory "docker-compose.yml"
$DockerEnvFile = Join-Path $DockerDirectory ".env"
$ApplicationEnvFile = Join-Path $ApplicationRoot ".env"
$MigrationFiles = @(
    "/opt/application-database/database_security.sql",
    "/opt/application-database/migrations/20261026_user_profiles_and_module_assignments.sql",
    "/opt/application-database/migrations/20261101_module_endpoint_catalog.sql",
    "/opt/application-database/migrations/20261101_database_tool_modules.sql",
    "/opt/application-database/migrations/20261101_z_module_api_catalog.sql",
    "/opt/application-database/migrations/20261101_zz_module_api_assignments.sql",
    "/opt/application-database/migrations/20261101_zzz_menu_classification.sql",
    "/opt/application-database/migrations/20261201_admin_database_tool_execute_permissions.sql",
    "/opt/application-database/migrations/20261202_database_health_error_context.sql",
    "/opt/application-database/migrations/20270101_user_details_etl_tables.sql",
    "/opt/application-database/migrations/20270102_airflow_workflow_registry.sql"
)

if (-not (Test-Path -LiteralPath $DockerEnvFile)) {
    throw "Docker credentials file not found: $DockerEnvFile"
}
if (-not (Test-Path -LiteralPath $ApplicationEnvFile)) {
    throw "Application .env not found: $ApplicationEnvFile"
}

$passwordLine = [System.IO.File]::ReadAllLines($DockerEnvFile) |
    Where-Object { $_ -match '^POSTGRES_PASSWORD=' } |
    Select-Object -Last 1
if (-not $passwordLine) {
    throw "POSTGRES_PASSWORD is missing from the Docker .env file."
}

$postgresPassword = $passwordLine.Substring("POSTGRES_PASSWORD=".Length).Trim()
if ($postgresPassword.Length -ge 2 -and
    $postgresPassword[0] -eq "'" -and
    $postgresPassword[$postgresPassword.Length - 1] -eq "'") {
    $postgresPassword = $postgresPassword.Substring(1, $postgresPassword.Length - 2)
}
if ([string]::IsNullOrWhiteSpace($postgresPassword) -or $postgresPassword.Contains("`r") -or $postgresPassword.Contains("`n")) {
    throw "POSTGRES_PASSWORD must be a non-empty single-line value."
}

$managedKeys = "APP_DATABASE_URL|PG_HOST|PG_PORT|PG_DATABASE|PG_USER|PG_PASSWORD|PG_SSLMODE"
$applicationLines = @(
    [System.IO.File]::ReadAllLines($ApplicationEnvFile) |
        Where-Object { $_ -notmatch "^($managedKeys)=" }
)
$applicationLines += ""
$applicationLines += "APP_DATABASE_URL="
$applicationLines += "PG_HOST=127.0.0.1"
$applicationLines += "PG_PORT=5432"
$applicationLines += "PG_DATABASE=$Database"
$applicationLines += "PG_USER=postgres"
$applicationLines += "PG_PASSWORD=$postgresPassword"
$applicationLines += "PG_SSLMODE=prefer"
[System.IO.File]::WriteAllText(
    $ApplicationEnvFile,
    (($applicationLines -join [System.Environment]::NewLine) + [System.Environment]::NewLine)
)

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker CLI is not available."
}

docker compose --project-directory $DockerDirectory -f $ComposeFile up -d
if ($LASTEXITCODE -ne 0) {
    throw "Could not start the local PostgreSQL Compose services."
}

foreach ($MigrationFile in $MigrationFiles) {
    docker compose --project-directory $DockerDirectory -f $ComposeFile exec -T postgres `
        psql --set=ON_ERROR_STOP=1 --username postgres --dbname $Database --file $MigrationFile
    if ($LASTEXITCODE -ne 0) {
        throw "Migration failed: $MigrationFile"
    }
}

Write-Host "Application schema and migrations applied to $Database."
