# Airflow integration

Apache Airflow runs in Docker, separately from the Windows Flask app. The Airflow DAGs, Python helpers, and SQL queries are separated:

```text
airflow/
├── dags/
│   ├── ai_audit_log_summary.py
│   ├── ai_audit_log_daily_summary.py
│   ├── user_details_etl.py
│   ├── userslist.py
│   └── common/
│       ├── audit_log.py
│       ├── dag_defaults.py
│       ├── postgres.py
│       └── user_list.py
└── sql/
    ├── ai_audit_log_summary/summary.sql
    ├── ai_audit_log_daily_summary/daily_summary.sql
    ├── user_details_etl/
    │   ├── identify_changed_users.sql
    │   ├── clear_stage_for_run.sql
    │   ├── stage_pending_users.sql
    │   ├── delete_target_rows.sql
    │   ├── insert_target_rows.sql
    │   ├── mark_flags_processed.sql
    │   └── clear_stage_after_apply.sql
    └── userslist/users.sql
```

Each DAG has one Python file named after its `dag_id` and one matching SQL directory. DAG files only define orchestration. SQL lives in `sql/<dag_id>/`; shared database access, retry defaults, and ETL transaction handling live in `dags/common/`.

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

On the application database, provision a dedicated role and grant only the columns used by the summary and user-list queries. Set the role password securely in PostgreSQL; do not add it to this repository.

```sql
CREATE ROLE dba_airflow_readonly LOGIN;
GRANT USAGE ON SCHEMA app_security TO dba_airflow_readonly;
GRANT SELECT (action, created_at)
  ON TABLE app_security.audit_logs TO dba_airflow_readonly;
GRANT SELECT (
    user_id, username, email, full_name, is_active, created_at, updated_at,
    last_login_at, module_access_configured, must_change_password,
    session_version, is_admin
  ) ON TABLE app_security.users TO dba_airflow_readonly;
```

For the local Compose deployment, configure the read-only connection in the ignored `airflow/.env` file:

```env
AIRFLOW_CONN_DBA_AIRFLOW_READONLY=postgresql://dba_airflow_readonly:<URL-encoded-password>@postgres:5432/<database-name>
```

Use host `postgres` on the shared Docker network, port `5432`, and the database containing `app_security.users`. The username/password must be the dedicated read-only PostgreSQL role. Alternatively, create an Airflow connection with ID `dba_airflow_readonly` in **Admin → Connections**. Environment-defined connections take precedence and do not appear in that page.

## Workflows

- `ai_audit_log_summary` is manually triggered and reports the total AI SQL audit event count and latest event timestamp.
- `ai_audit_log_daily_summary` runs daily and reports counts by AI SQL audit action for that interval.
- `userslist` runs daily and returns current user records without the `password_hash` column.
- `user_details_etl` runs every 5 minutes and incrementally synchronizes changed users through staging into `etl_user`.

The audit workflows are read-only and do not fetch prompt contents, generated SQL, or query results. Each audit DAG calls a function in `dags/common/audit_log.py`, which loads its corresponding parameterized query from `airflow/sql/`. The user-list DAG returns its selected columns as task output/XCom; do not expose Airflow task results to users who should not see user email or security metadata. The audit workflows do not create or modify application tables; the user ETL writes only to its separate ETL tables.

`user_details_etl` runs every 5 minutes (`*/5 * * * *`) and retries failed tasks twice with a one-minute delay. `userslist` remains daily, the daily audit summary remains daily, and the aggregate audit DAG is manual. Other DAGs retain two automatic retries with a five-minute delay. The Airflow page also lets authorized users trigger a DAG manually and retry failed tasks in the same DAG run; retry clears the failed/upstream-failed tasks and their downstream tasks so the scheduler can continue that run.

## Reusable user ETL framework

The `user_details_etl` example uses the shared `execute_sql_file` and `execute_sql_transaction` functions in `dags/common/postgres.py`. Future DAGs should follow the same pattern: add `<dag_id>.py`, add `sql/<dag_id>/` query files, reuse the common SQL runner, and keep task IDs and filenames in `snake_case`.

Its incremental flow is:

1. `identify_changed_users` compares `app_security.users.updated_at` with `etl_user.updated_at`. New or changed `user_id` values are inserted into `etl_user_flag` or reset to `flag = FALSE`.
2. `stage_pending_users` copies pending source rows into `etl_user_stage`, keyed by the Airflow `run_id`.
3. `apply_staged_users` executes target deletion, insertion, flag update, and stage cleanup in one database transaction. The flag becomes `TRUE` and `pushed_at` is set only if the entire transaction succeeds.

The database migration creates `public.etl_user`, `public.etl_user_flag` (`user_id`, `flag`, `pushed_at`), and `public.etl_user_stage`. Apply it with `deployment_tool/Script/postgres_function_deployer/database/apply_local_migrations.ps1`, or manually apply `database/migrations/20270101_user_details_etl_tables.sql` to an existing database. The ETL reads `app_security.users` and does not copy `password_hash`; verify its selected columns and types match the ETL tables. `updated_at` must change for every source insert/update. This example does not propagate hard deletions from `app_security.users`.

The target and staging rows include every configured user field except `password_hash`. The ETL tasks return only row counts to XCom; they do not log user values. Staged data is removed after a successful apply. For large tables, extend the SQL with batching rather than putting user records in XCom.

The ETL DAG requires a separate PostgreSQL connection with ID `dba_platform_etl`. Create the least-privilege database role shown below, set its password securely in PostgreSQL, then add this connection URI to the ignored `airflow/.env` file:

```env
AIRFLOW_CONN_DBA_PLATFORM_ETL=postgresql://dba_airflow_etl:<URL-encoded-password>@postgres:5432/<database-name>
```

Use host `postgres` on the shared Docker network, port `5432`, and the same database that contains `app_security.users`. URL-encode reserved characters in the password. Compose passes this optional variable to Airflow; environment-defined connections are resolved by DAG tasks but are not stored in Airflow's metadata database or shown in the Connections page. Recreate the Airflow container after changing `.env` so it receives the new value:

```powershell
docker compose up -d --force-recreate airflow
```

Keep `dba_airflow_readonly` for report and read-only DAGs. Do not put database credentials in DAGs or SQL files or commit them to source control.

Example grants below assume the source is `app_security.users` and ETL tables are in `public`; change the schema names to match your database:

```sql
CREATE ROLE dba_airflow_etl LOGIN;
GRANT USAGE ON SCHEMA app_security, public TO dba_airflow_etl;
GRANT SELECT (
    user_id, username, email, full_name, is_active, created_at, updated_at,
    last_login_at, module_access_configured, must_change_password,
    session_version, is_admin
) ON TABLE app_security.users TO dba_airflow_etl;
GRANT SELECT, INSERT, UPDATE, DELETE
    ON TABLE public.etl_user, public.etl_user_flag, public.etl_user_stage
    TO dba_airflow_etl;
```

If a future full-load DAG truncates a table, grant `TRUNCATE` only on that target as a separate, deliberate privilege.

`execute_sql_transaction` also supports full-load pipelines: place the truncate/load statements in separate DAG-specific SQL files and call them together in one transaction. Keep incremental discovery, staging, and target-specific rules in that pipeline's SQL directory; the shared Python runner should not need edits for a new pipeline.

If a DAG is listed by `docker compose exec airflow airflow dags list` but not visible in the web UI, clear the DAG-list filters and include paused DAGs. Check parse failures with `docker compose exec airflow airflow dags list-import-errors`. Apply `database/migrations/20270102_airflow_workflow_registry.sql` to the Flask application's database before using the workflow registry or role permissions. Unpause `user_details_etl` only after the migration and `dba_platform_etl` connection are ready:

```powershell
docker compose exec airflow airflow dags unpause user_details_etl
```

## Connect the Flask frontend

Copy the Airflow connection settings into the app's ignored `.env`:

```env
AIRFLOW_BASE_URL=http://127.0.0.1:8080
AIRFLOW_API_USERNAME=
AIRFLOW_API_PASSWORD=
```

The Flask server uses these credentials server-side only. Remote Airflow URLs must use HTTPS; HTTP is accepted only for loopback. In **Airflow → Pipelines**, users with the application `AIRFLOW` view permission see registered DAGs, live state, and schedule. The `AIRFLOW` role permission is seeded to preserve access for roles that already had SQL Query Tool or Database Health execute permission; administrators can grant or revoke Airflow view, execute, and edit permissions on **Role Permissions**. Users with execute permission can manually trigger a registered DAG, inspect its graph and failed task logs, and retry failed tasks in the same run. Users with edit permission can pause or resume a DAG. Pausing stops scheduled runs; a manual trigger while paused is accepted by Airflow but remains queued until the DAG is resumed.

The Flask app uses a separate `dba_platform_session` cookie so its session does not overwrite Airflow's session when both services use the same local hostname on different ports. After updating, sign in to the Flask app once to create the new cookie.

Administrators can register newly deployed workflows from the Airflow page using **Register a deployed DAG**. The form discovers DAGs from Airflow and adds the selected DAG to the frontend catalog without a Flask code change. **Remove** hides a DAG from the frontend only; it does not delete the DAG or its run history from Airflow. The Airflow API account must be allowed to list DAGs and runs, read task instances and task logs, trigger DAG runs, pause/resume DAGs, and clear task instances for retries. For local development, the Airflow Admin role provides these permissions; use a dedicated least-privilege account for shared deployments. The application validates every requested DAG against its registered catalog and never sends Airflow credentials to the browser.

Restart Flask after changing the environment variables.
