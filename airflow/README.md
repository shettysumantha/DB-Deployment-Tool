# Airflow integration

Apache Airflow runs in Docker, separately from the Windows Flask app. The Airflow DAGs, Python helpers, and SQL queries are separated:

```text
airflow/
├── dags/
│   ├── ai_audit_log_summary.py
│   ├── ai_audit_log_daily_summary.py
│   └── common/audit_log.py
└── sql/
    ├── ai_audit_log_summary.sql
    └── ai_audit_log_daily_summary.sql
```

## Start local Airflow

From the repository root, start the local PostgreSQL stack first, so Airflow can join its Docker network:

```powershell
Set-Location .\docker\PostgreSQL
docker compose up -d
```

Then start Airflow:

```powershell
Set-Location ..\..\airflow
Copy-Item .env.example .env
docker compose up --build -d
docker compose logs airflow
```

Airflow is available at `http://127.0.0.1:8080`. On first startup, `airflow standalone` creates the local `admin` account and prints its generated password in the container logs (`docker compose logs airflow`). Log in, then open **Security → List Users** to create an API account. For this local demo, the Admin role can be used; for shared or production deployments, create a dedicated account with only DAG/run read and DAG trigger permissions. Put that account's username/password in the Flask app's `.env`, not in the Airflow Compose file or browser code. The example setup binds Airflow to loopback and uses SQLite with `SequentialExecutor`; it is for local development, not production. Use an appropriately secured, supported Airflow deployment for shared or production use.

The Compose service joins the existing `postgres-docker-management_default` network. If the PostgreSQL Compose project or network name differs in your environment, update the `postgres` network in `docker-compose.yml`.

## Create the read-only database connection

On the application database, provision a dedicated role and grant only the columns used by the summary queries. Set the role password securely in PostgreSQL; do not add it to this repository.

```sql
CREATE ROLE dba_airflow_readonly LOGIN;
GRANT USAGE ON SCHEMA app_security TO dba_airflow_readonly;
GRANT SELECT (action, created_at)
  ON TABLE app_security.audit_logs TO dba_airflow_readonly;
```

In Airflow **Admin → Connections**, create a PostgreSQL connection with ID `dba_platform_readonly`:

- Host: `postgres` (the Docker service on the shared PostgreSQL network)
- Port: `5432`
- Schema: the application database containing `app_security.audit_logs`
- Login/password: the dedicated read-only role

## Workflows

- `ai_audit_log_summary` is manually triggered and reports the total AI SQL audit event count and latest event timestamp.
- `ai_audit_log_daily_summary` runs daily and reports counts by AI SQL audit action for that interval.

Both workflows are read-only and do not fetch prompt contents, generated SQL, or query results. Each DAG calls a function in `dags/common/audit_log.py`, which loads its corresponding parameterized query from `airflow/sql/`. Task summaries are returned as Airflow task output/XCom; no new application database tables are created.

## Connect the Flask frontend

Copy the Airflow connection settings into the app's ignored `.env`:

```env
AIRFLOW_BASE_URL=http://127.0.0.1:8080
AIRFLOW_API_USERNAME=
AIRFLOW_API_PASSWORD=
```

The Flask server uses these credentials server-side only. Remote Airflow URLs must use HTTPS; HTTP is accepted only for loopback. In **AI Assistant → Airflow**, users with SQL Query Tool or Database Health execute permission can see Airflow health, deployed DAGs, recent run states/timestamps, and trigger the two allow-listed audit workflows. Detailed task logs remain in Airflow. The application does not accept arbitrary DAG IDs or proxy Airflow credentials to the browser.

Restart Flask after changing the environment variables.
