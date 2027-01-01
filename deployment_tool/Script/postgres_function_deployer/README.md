# DBA Operations Platform

A Flask dashboard for comparing and deploying PostgreSQL functions and tables between a T&D/test database and a Live database. Existing comparison, SQL generation, deployment, backup, registry, history, and notification workflows are preserved.

The application uses Brevo SMTP and environment variables. Gmail OAuth, `credentials.json`, and `token.json` are not required.

## 1. Project Structure

```text
Deployment-Tool/
├── README.md
├── airflow/
│   ├── README.md
│   ├── Dockerfile
│   ├── docker-compose.yml
│   ├── requirements.txt
│   ├── dags/
│   └── sql/
└── deployment_tool/Script/postgres_function_deployer/
    ├── app.py
    ├── core/
    │   ├── config/
    │   ├── database/
    │   ├── security/
    │   ├── airflow/
    │   └── module_registry/
    ├── modules/
    │   ├── database_management/
    │   └── db_compare/
    ├── database/
    ├── requirements.txt
    ├── .env.example
    ├── tests/
    ├── templates/
    ├── static/
    └── generated_scripts/
```

`app.py` exposes the Flask object named `app` and remains the route-composition entry point. Shared configuration, database access, security, and module-registry code live under `core/`; database configuration and DB Compare services live under `modules/`. Templates, static resources, tests, and the manually executed database prerequisite are grouped by owner. `core/config/config.py` loads the app-root `.env` with `python-dotenv`, while Render supplies the same values through its Environment Variables settings.

## 2. Requirements

Install:

- Git
- PowerShell
- Python 3.11 (recommended; `.python-version` records this choice)
- PostgreSQL access to both T&D/test and Live databases
- A Brevo account for email notifications

Python 3.10 or newer is recommended. No Google or Brevo SDK is needed; SMTP uses Python's standard library.

## 3. Windows Setup

Run these commands from the application directory:

```powershell
cd "C:\DB Deployment Tool\Deployment-Tool\deployment_tool\Script\postgres_function_deployer"
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

If activation is blocked, run the `Set-ExecutionPolicy` command again in the same PowerShell session. The venv can also be used without activation:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Verify dependencies:

```powershell
.\.venv\Scripts\python.exe -c "import flask, psycopg2, dotenv; print('dependencies OK')"
```

## 4. Environment Configuration

Create a local file from the template:

```powershell
Copy-Item .env.example .env
```

Edit `.env` locally. It may contain secrets and must never be pushed to GitHub. The template contains names only and no real credentials.

Set `DATABASE_CREDENTIALS_ENCRYPTION_KEY` to a generated Fernet key before saving database connections. The Database Management store encrypts connection passwords at rest and never returns them in list/detail responses. Keep the key in the hosting provider's secret environment, separate from source control. Changing or losing the key makes stored passwords unreadable; retain the current key or re-save all connection passwords after rotating it. `APP_DATABASE_URL` is an internal application connection and is not automatically added to the Database Management list.

Admins can reveal a password for a saved connection from **Admin → Database Management** after re-entering their Admin password. Reveals are audited, limited to five failed re-authentication attempts per account and IP within 15 minutes, not cached by the browser, and hidden again after 30 seconds or when the page loses focus. This vault only covers connections explicitly saved in Database Management; it does not display `APP_DATABASE_URL`, `PG_PASSWORD`, or other `.env` secrets on the login page. If the encryption key is lost, saved connection passwords cannot be recovered and must be re-entered.

### Application variables

```env
FLASK_SECRET_KEY=
FLASK_HOST=127.0.0.1
FLASK_PORT=5000
FLASK_DEBUG=false
EXPECTED_FUNCTIONS=
EXPECTED_TABLES=
TABLE_NAME_PATTERN=%
CREDENTIALS_DB=database_credentials.sqlite3
APP_USER=developer
APP_DATABASE_URL=
```

`APP_DATABASE_URL` optionally selects the application PostgreSQL database for authentication, saved connection metadata, and `tbl_deployment_backup_registry`. If it is empty, the application database connection is assembled server-side from `PG_HOST`, `PG_PORT`, `PG_DATABASE`, `PG_USER`, `PG_PASSWORD`, and optional `PG_SSLMODE`.

The DBA must manually execute `database_security.sql` in PostgreSQL/DB Solo before starting the application. Flask does not execute this script or modify the schema. On startup, the application only checks that `app_security.users` exists. The `init_security.py` helper prints the canonical script location and does not connect to or modify the database:

```powershell
.\.venv\Scripts\python.exe init_security.py
```

For the local Docker PostgreSQL stack in this repository, apply the application schema and migrations to the selected local database with:

```powershell
.\database\apply_local_migrations.ps1 -Database testing_db
```

The script points the application `.env` at the selected local database using credentials from `docker/PostgreSQL/.env`, starts the PostgreSQL and pgAdmin Compose services, then runs the canonical security schema and migrations in dependency order. Docker Desktop must be running. It never runs automatically when Flask starts.

For an existing application database, manually apply each new SQL migration under `database/migrations/` before using its feature. Apply `database/migrations/20261101_module_endpoint_catalog.sql` first, then `database/migrations/20261101_database_tool_modules.sql`, followed by `database/migrations/20261101_z_module_api_catalog.sql`, `database/migrations/20261101_zz_module_api_assignments.sql`, and `database/migrations/20261101_zzz_menu_classification.sql`. Apply `database/migrations/20261201_admin_database_tool_execute_permissions.sql` afterward to ensure Admin can execute the SQL Query Tool and Database Health features, then `database/migrations/20261202_database_health_error_context.sql` to add saved-database details to captured database-operation errors. Apply `database/migrations/20270101_user_details_etl_tables.sql` to create the user ETL target, flag, and staging tables. The API catalog migrations add named internal/external API records, allow modules without a parent menu, repair stale links to inactive navigation menus, align direct module access with user module assignments, and assign the DB Compare and DB Schema Tracker APIs. The last migration adds menu/module classification and external API web URLs, and removes configuration modules from normal user assignments. The Module Management API table lists only APIs linked to active modules; API selectors still offer the full catalog for assigning APIs. New installations receive the schema from `database_security.sql`. The migrations use CockroachDB-compatible PostgreSQL syntax. Migrations are never run automatically by Flask.

### Module registry

`database_security.sql` is also the canonical setup for the module registry and its role grants. Execute the updated script manually before using Configuration → Module Management. `DB_COMPARE` is seeded as the first internal module; deployment, history, and backup remain features inside it. Internal API catalog entries are discovered from active `/api/` routes, and administrators can configure one main base URL for each internal API. The API Configuration table shows only API records assigned to active modules. The DB Compare API uses `/api/compare`; the existing DB Schema Tracker module is assigned `https://db-schema-tracker-1.onrender.com/api`. External APIs have separate administrator-managed names, optional web URLs, base URLs, and optional manifest, health, and SQL URLs. Selecting an API fills its configured URL fields. Modules may be created without menu relationships, created from an existing internal route, or explicitly associated with a parent, submenu, and route menu. Menu and module classification persists as Configuration or Non-Configuration; configuration modules and menus are restricted to Admins and are excluded from normal user-access choices. Converting a menu reuses its route and never creates another menu. External modules may be web-only: a validated public HTTPS web URL is sufficient, and the platform does not request JSON from the web page. API base, manifest, and health URLs are optional. A configured manifest URL must return JSON; an API base URL without a manifest URL is checked for JSON, and a configured health URL is checked against the module code and version. Web-only module identity is derived from its host, with version `1.0.0` until updated by an administrator. Admins register external modules disabled, review their metadata, and explicitly enable them.

Remote module URLs must use HTTPS, resolve only to public IP addresses, and must not redirect during server-side validation. Set `TRUSTED_MODULE_HOSTS` to a comma-separated list of exact hostnames to restrict registration further. No remote JavaScript is loaded into the platform, and no credentials or user session tokens are forwarded when launching an external module. External module authentication/SSO must be provided by a separately designed integration.

Set `ADMIN_BOOTSTRAP_PASSKEY` in the ignored local `.env`, then open `/login`, select **Admin Login**, and use **Create Admin Account**. Registration opens at `/admin/register`. The passkey is checked server-side and is not an account password. Bootstrap refuses to create another Admin once an Admin role assignment or `is_admin` flag exists. The command-line bootstrap utility is `modules/authentication/create_admin.py`; run it from the app root with `python -m modules.authentication.create_admin`. Do not configure an Admin password in source code or the example file.

Admins can create users and assign multiple modules from the actual module registry. The database stores module assignments in `app_security.user_module_access`; menu access remains separately controlled by `app_security.user_menu_access`. Direct module route/API access is checked server-side. Once explicit module access is configured for a user, only the assigned, enabled modules grant module view access; existing users remain role-permission based until an Admin saves explicit module access for them.

Forgot-password reset tokens are stored hashed and expire after 20 minutes. Configure the existing Brevo SMTP variables to deliver reset links. For local development with `FLASK_DEBUG=true`, a reset link is written only to the server log when delivery cannot be used. Password reset responses do not disclose whether an account exists.

The admin menu at `/admin/menus` stores internal routes and external links in PostgreSQL. New menu records appear in the sidebar after the next request; internal routes must point to an existing Flask endpoint. Users without the corresponding database permission receive `403`, including on direct URL and API access.

### Application error logs

Error-level application log events are written to `public.tbl_errorlogs` with a database timestamp, error type and message, module, route/operation, HTTP status when available, signed-in user, and request ID. Saved-database connection, health-inspection, and SQL Query Tool failures also include the saved connection ID, database name, and host. Request bodies and stack traces are not stored, and common password/token values are redacted. `/admin/error-logs` and its API require the `ERROR_LOG` menu permission; Admins receive it by default and can grant access through the existing role/menu permission controls. Pages and API requests return at most 220 recent records per page. Apply the migration before expecting the additional log fields. These are errors observed by this application; PostgreSQL's native server logs and errors from other clients are not collected. If the application database or table is unavailable, the application continues logging to its normal server output and reports the database-log write failure there.

### Active connection tools

Database Management lets an Admin save host/database connections with encrypted passwords. Saving a connection does not connect it. Connect and Disconnect actions maintain one signed-in-session connection; the Database Health Dashboard and SQL Query Tool each select from the same saved connection list and require an explicit Connect action. Health checks the selected database's reachability, PostgreSQL version and (when supported) process uptime, plus supported database overview, storage, index, query, lock, and maintenance statistics; it is not an operating-system monitor for CPU, memory, or disk. Check another saved database by connecting it and refreshing health. The dashboard labels unsupported statistics unavailable rather than displaying placeholder values. The SQL runner permits only one read-only `SELECT`/`WITH` statement, applies a five-second timeout, and caps returned rows, columns, and response size. `VACUUM ANALYZE` is available only for one explicitly named table, has a separate confirmation step, and uses a 30-second timeout. The SQL runner does not accept other write or utility commands. Configure saved connections with least-privilege database accounts; read-only transactions do not replace database-level permissions.

The Module Management endpoint selector is populated from active internal `/api/` routes discovered from Flask's route map. External module URLs remain separately configured and are not added to the internal endpoint list.

### Optional local AI assistant

The authenticated application includes an optional Ollama assistant for the personal-laptop demo. It is disabled by default and is not available from the public login form. Install Ollama locally, download a model such as `qwen2.5:3b`, then set these values in the ignored local `.env`:

```env
AI_ASSISTANT_ENABLED=true
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen2.5:3b
```

Download the model with `ollama pull qwen2.5:3b`, then sign in at `/login` and open **AI Assistant**. The server accepts only an IPv4 loopback Ollama URL and does not use a remote AI provider. The assistant sends the question to local Ollama to generate one PostgreSQL query; the application does not send database schemas or results to the model. A user with **SQL Query Tool · Execute** permission must connect a saved database, review the generated query, and explicitly approve execution. The existing read-only query validator, statement timeout, and result limits apply. The app audit log stores the actor, database, outcome, result count, and SQL fingerprint, but not prompts, SQL text, or result data. Requests require authentication and a CSRF token. Prompts are size-limited, and common credentials and SQL patterns are rejected. Do not submit passwords, credentials, SQL, schema definitions, or production data. Run the assistant only where the local Ollama service and its model are approved.

### Airflow integration

Airflow DAGs and their SQL files are kept separately under the project-level `airflow/` folder; Airflow runs in Docker independently from the Flask app. The manually triggered `ai_audit_log_summary` and daily `ai_audit_log_daily_summary` aggregate events in the existing `app_security.audit_logs` table using the Airflow PostgreSQL connection `dba_platform_readonly`. They perform no database writes and do not read prompts, SQL text, or query results. Follow [airflow/README.md](../../../airflow/README.md) to set up Airflow, grant its database account read-only access, and configure the Flask API integration. The Airflow frontend displays DAG health/run history and allows permitted users to trigger these workflows.

### Database variables

Saved deployment connection metadata is stored in PostgreSQL using `APP_DATABASE_URL`. Database passwords are not stored there and are never returned by the API. `PG_*` values provide defaults for a matching connection; `PG_PASSWORD` is read only by the server and is never rendered in the page. Source and target passwords may be entered at connection time.

The established T&D and Live-specific environment names remain supported for deployment configuration:

```env
TD_DB_HOST=
TD_DB_PORT=5432
TD_DB_NAME=
TD_DB_USER=
TD_DB_PASSWORD=
TD_DB_SSLMODE=require

LIVE_DB_HOST=
LIVE_DB_PORT=5432
LIVE_DB_NAME=
LIVE_DB_USER=
LIVE_DB_PASSWORD=
LIVE_DB_SSLMODE=require
```

Never put actual database passwords in source code or documentation. Use a least-privilege deployment account. Do not use `localhost` for a production database unless PostgreSQL is running on the same Render service, which is normally not the case.

### Brevo SMTP variables

```env
NOTIFICATION_EMAIL_TO=
BREVO_SMTP_HOST=smtp-relay.brevo.com
BREVO_SMTP_PORT=587
BREVO_SMTP_USERNAME=
BREVO_SMTP_PASSWORD=
NOTIFICATION_EMAIL_FROM=
NOTIFICATION_EMAIL_FROM_NAME=PostgreSQL Deployment Manager
```

The SMTP username, password/key, sender, and recipients are read only when notification sending is used. They are not required for application startup. Brevo credentials belong in local `.env` or Render Environment Variables, never in GitHub.

### Optional mobile notification variables

```env
NOTIFICATION_MOBILE_TO=
MOBILE_NOTIFICATION_WEBHOOK=
```

These are required only when the existing mobile notification integration is enabled.

## 5. Local Notification Test

Run:

```powershell
.\.venv\Scripts\python.exe -m tests.db_compare.test_notification
```

The script checks the same `BREVO_SMTP_*` names used by the application and never prints the password. A configured test reports:

```text
Email configured: YES
SMTP host configured: YES
SMTP username configured: YES
SMTP password configured: YES
Recipient configured: YES
Email: SENT
```

`Email: FAILED` includes a safe error summary. `Email: NOT_CONFIGURED` means no recipient or complete SMTP configuration was supplied. This test does not create a backup; notification code only attaches backup files already created by deployment.

## 6. Run Locally

Development server:

```powershell
.\.venv\Scripts\python.exe app.py
```

Open `http://127.0.0.1:5000`.

Health check:

```powershell
.\.venv\Scripts\python.exe -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:5000/health').read().decode())"
```

Expected response:

```json
{"status":"ok"}
```

The server uses `FLASK_HOST` locally and Render's `PORT` when available. When `RENDER` is set without an explicit host, it binds to `0.0.0.0`.

Production-style local startup:

```powershell
python -m gunicorn app:app
```

The same command is used on Render. Stop a development server with `Ctrl+C` before starting another process on the same port.

## 7. Deployment and Backup Behavior

The home dashboard reports the current worker's application/security-database initialization state, recent HTTP request latency (average and p95 over five minutes), error count, slowest route patterns, and process uptime. It provides threshold-based review suggestions; these are HTTP end-to-end timings, not per-query PostgreSQL measurements. Request samples are held in memory, capped at 2,000, and reset on process restart; with multiple Gunicorn workers the dashboard reflects the worker that serves the request, not a cluster-wide or durable performance store.

The existing deployment logic remains responsible for:

- function and table comparison
- overloaded function identification
- SQL generation
- deployment confirmation and execution
- pre-deployment backup creation
- backup registry and deployment history

The notification service does not create backups. It only references or attaches files already present in the deployment result. Backup SQL files contain database object definitions and are intentionally excluded from Git; the application does not automatically commit or upload them. Render's local filesystem is ephemeral, so generated SQL, backups, and the local SQLite registry can disappear after restart or redeploy. Use private durable storage if those artifacts must survive.

A successful database deployment remains successful if email or mobile notification fails. Failure notification is attempted when a deployment returns a failure result, and notification errors are returned separately.

## 8. Render Deployment - After GitHub Push

Deployment is intentionally not performed by this guide.

1. Push the reviewed project to GitHub.
2. Create a Render Web Service.
3. Connect the GitHub repository.
4. Select the intended branch.
5. Set Root Directory to `deployment_tool/Script/postgres_function_deployer`.
6. Set Build Command to `pip install -r requirements.txt`.
7. Set Start Command to `gunicorn app:app`.
8. Add the application, database, Brevo, and optional mobile variables in Render Environment Variables.
9. Confirm the production PostgreSQL hosts are reachable from Render.
10. Deploy from the Render dashboard.
11. Check Render build and runtime logs.
12. Test `https://YOUR-RENDER-SERVICE.onrender.com/health`.
13. Run a controlled notification test with configured Brevo values.
14. Test T&D and Live database connections.
15. Perform a controlled deployment test with approved objects.

Do not upload `.env`. Do not push Brevo credentials, database passwords, API keys, `credentials.json`, or `token.json`. Render Environment Variables are the production secret store.

Render supplies `PORT`; do not hard-code the production port. The web service must be able to reach both PostgreSQL servers through their real network addresses and firewall rules.

## 9. Render Environment Variable Names

Configure names only through the Render dashboard:

```text
FLASK_SECRET_KEY
FLASK_HOST (optional; Render can use 0.0.0.0 automatically)
FLASK_DEBUG (false)
CREDENTIALS_DB (optional)
APP_USER (optional)
APP_DATABASE_URL
TD_DB_HOST, TD_DB_PORT, TD_DB_NAME, TD_DB_USER, TD_DB_PASSWORD, TD_DB_SSLMODE
LIVE_DB_HOST, LIVE_DB_PORT, LIVE_DB_NAME, LIVE_DB_USER, LIVE_DB_PASSWORD, LIVE_DB_SSLMODE
NOTIFICATION_EMAIL_TO
BREVO_SMTP_HOST, BREVO_SMTP_PORT, BREVO_SMTP_USERNAME, BREVO_SMTP_PASSWORD
NOTIFICATION_EMAIL_FROM, NOTIFICATION_EMAIL_FROM_NAME
NOTIFICATION_MOBILE_TO, MOBILE_NOTIFICATION_WEBHOOK (optional)
```

## 10. Git Security

The application directory `.gitignore` protects `.env`, `credentials.json`, `token.json`, `.venv/`, `__pycache__/`, `*.pyc`, `database_credentials.sqlite3`, `generated_scripts/`, and backups. Backup SQL definitions are intentionally not auto-committed or pushed to GitHub. Check before a future push:

```powershell
git status --short
git ls-files | Select-String -Pattern '(^|/)(\.env|credentials\.json|token\.json|database_credentials\.sqlite3)$'
```

If a secret has ever been committed, rotate it and remove it from Git history using your organization's approved process. Do not print secrets while diagnosing configuration.

## 11. Troubleshooting

### Python not found

- Error: `python is not recognized`.
- Cause: Python is not installed or is not on `PATH`.
- Check: `py --version`.
- Fix: install Python 3.11 and enable the PATH option, then recreate the venv.

### Virtual environment activation failure

- Error: script execution is disabled.
- Cause: PowerShell execution policy.
- Check: `Get-ExecutionPolicy -List`.
- Fix: `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`, then run `..\.venv\Scripts\Activate.ps1`.

### pip missing

- Error: `No module named pip`.
- Cause: incomplete venv.
- Check: `..\.venv\Scripts\python.exe -m pip --version`.
- Fix: `..\.venv\Scripts\python.exe -m ensurepip --upgrade` followed by `..\.venv\Scripts\python.exe -m pip install --upgrade pip`.

### Requirements installation failure

- Error: package installation fails.
- Cause: wrong interpreter, network issue, or stale package cache.
- Check: `..\.venv\Scripts\python.exe -m pip --version`.
- Fix: activate the venv, upgrade pip, and retry `python -m pip install -r requirements.txt`.

### psycopg2 DLL error on Windows

- Error: `ImportError: DLL load failed` while importing psycopg2.
- Cause: incompatible interpreter or missing Microsoft runtime.
- Check: `..\.venv\Scripts\python.exe -c "import psycopg2; print('psycopg2 OK')"`.
- Fix: reinstall `psycopg2-binary` in the venv and install the Microsoft Visual C++ Redistributable if required.

```powershell
.\.venv\Scripts\python.exe -m pip install --no-cache-dir --force-reinstall psycopg2-binary==2.9.9
```

### Missing module

- Error: `ModuleNotFoundError`.
- Cause: dependencies were installed into another Python environment.
- Check: `..\.venv\Scripts\python.exe -m pip show Flask psycopg2-binary python-dotenv gunicorn`.
- Fix: run the application with the venv interpreter and reinstall requirements.

### Gunicorn startup failure

- Error: `Failed to find attribute 'app'` or import error.
- Cause: wrong working directory or target.
- Check: run from `deployment_tool/Script/postgres_function_deployer`.
- Fix: use `python -m gunicorn app:app` locally or `gunicorn app:app` on Render.

### Port already in use

- Error: address or port already in use.
- Cause: another Flask/Gunicorn process owns the port.
- Check: `Get-NetTCPConnection -LocalPort 5000 -ErrorAction SilentlyContinue`.
- Fix: stop the owning process or change local `FLASK_PORT`; never override Render's `PORT`.

### .env not loading

- Error: values appear unconfigured.
- Cause: `.env` is missing, in the wrong directory, or has malformed lines.
- Check: `Test-Path .env` and compare names with `.env.example`.
- Fix: run `Copy-Item .env.example .env`, edit it, and restart the process. Never print secret values.

### Brevo SMTP configuration failure

- Error: `NOT_CONFIGURED` or SMTP authentication failure.
- Cause: missing recipient, sender, host, username, password, or unverified sender.
- Check: `python test_notification.py`; it prints presence checks only.
- Fix: set the exact `BREVO_SMTP_*` and `NOTIFICATION_EMAIL_*` names and verify the sender in Brevo.

### Database connection failure

- Error: connection refused, timeout, authentication, or SSL error.
- Cause: incorrect host, port, database, account, SSL mode, firewall, or Render network access.
- Check: test each T&D and Live connection in the application and verify the host is not an unintended `localhost`.
- Fix: correct the environment values and provider firewall rules. Do not fabricate credentials or change a production database from this project.

### Health check failure

- Error: `/health` returns 404 or cannot connect.
- Cause: stale process, wrong port, wrong root directory, or wrong Gunicorn target.
- Check: open `/health` on the actual local or Render URL and inspect logs.
- Fix: restart from the app directory with `python app.py` locally or `gunicorn app:app` on Render.

### Render build failure

- Error: dependency installation fails in Render logs.
- Cause: incorrect Root Directory or Build Command.
- Check: confirm Root Directory is `deployment_tool/Script/postgres_function_deployer`.
- Fix: use `pip install -r requirements.txt` and check the Python version/runtime settings.

### Render start failure

- Error: service exits during startup.
- Cause: incorrect Start Command, missing required import, or invalid configuration.
- Check: review runtime logs and verify `gunicorn app:app` from the configured root.
- Fix: correct the command or dependency; database and SMTP values are only needed when those features are used.

## 12. Validation Commands

Run before a future commit:

```powershell
.\.venv\Scripts\python.exe -m compileall .
.\.venv\Scripts\python.exe test_notification.py
python -m gunicorn app:app
```

With the server running, check `/health`. Database tests are skipped when real credentials have not been supplied. Do not create fake production credentials or connect to a real production database during local validation.

## 13. Maintenance

Update this README whenever dependencies, environment variables, database privileges, deployment requirements, backup behavior, or troubleshooting steps change. Preserve the existing comparison, deployment, backup, registry, and notification contracts when making future changes.
