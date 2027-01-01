from datetime import datetime, timezone

from airflow import DAG
from airflow.operators.python import PythonOperator

from common.audit_log import summarize_ai_audit_log_daily
from common.dag_defaults import default_args


with DAG(
    dag_id="ai_audit_log_daily_summary",
    description="Daily read-only summary of AI SQL audit events",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    schedule="@daily",
    catchup=False,
    default_args=default_args(),
    max_active_runs=1,
    tags=["dba-platform", "ai-audit"],
) as dag:
    PythonOperator(
        task_id="summarize_ai_audit_log_daily",
        python_callable=summarize_ai_audit_log_daily,
        op_kwargs={
            "interval_start": "{{ data_interval_start.isoformat() }}",
            "interval_end": "{{ data_interval_end.isoformat() }}",
        },
    )
