from datetime import datetime, timedelta, timezone

from airflow import DAG
from airflow.operators.python import PythonOperator

from common.dag_defaults import default_args
from common.postgres import (
    ETL_CONNECTION_ID,
    execute_sql_file,
    execute_sql_transaction,
)


_SQL_DIRECTORY = "user_details_etl"
with DAG(
    dag_id="user_details_etl",
    description="Incrementally synchronize changed users into the ETL tables",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    schedule="*/5 * * * *",
    catchup=False,
    default_args={**default_args(), "retry_delay": timedelta(minutes=1)},
    max_active_runs=1,
    tags=["dba-platform", "etl", "users"],
) as dag:
    identify_changed_users = PythonOperator(
        task_id="identify_changed_users",
        python_callable=execute_sql_file,
        op_kwargs={
            "sql_file": f"{_SQL_DIRECTORY}/identify_changed_users.sql",
            "connection_id": ETL_CONNECTION_ID,
        },
    )

    stage_pending_users = PythonOperator(
        task_id="stage_pending_users",
        python_callable=execute_sql_transaction,
        op_kwargs={
            "sql_files": [
                f"{_SQL_DIRECTORY}/clear_stage_for_run.sql",
                f"{_SQL_DIRECTORY}/stage_pending_users.sql",
            ],
            "parameters": {"run_id": "{{ run_id }}"},
            "connection_id": ETL_CONNECTION_ID,
        },
    )

    apply_staged_users = PythonOperator(
        task_id="apply_staged_users",
        python_callable=execute_sql_transaction,
        op_kwargs={
            "sql_files": [
                f"{_SQL_DIRECTORY}/delete_target_rows.sql",
                f"{_SQL_DIRECTORY}/insert_target_rows.sql",
                f"{_SQL_DIRECTORY}/mark_flags_processed.sql",
                f"{_SQL_DIRECTORY}/clear_stage_after_apply.sql",
            ],
            "parameters": {"run_id": "{{ run_id }}"},
            "connection_id": ETL_CONNECTION_ID,
        },
    )

    identify_changed_users >> stage_pending_users >> apply_staged_users
