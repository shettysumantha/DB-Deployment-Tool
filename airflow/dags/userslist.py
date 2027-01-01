from datetime import datetime, timezone

from airflow import DAG
from airflow.operators.python import PythonOperator
from common.dag_defaults import default_args
from common.user_list import users_list


with DAG(
    dag_id="userslist",
    description="Returns current user records without password hashes",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    schedule="@daily",
    catchup=False,
    default_args=default_args(),
    max_active_runs=1,
    tags=["dba-platform", "users"],
) as dag:
    PythonOperator(
        task_id="users_list",
        python_callable=users_list,
        show_return_value_in_logs=False,
    )
