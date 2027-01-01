from datetime import datetime, timezone

from airflow import DAG
from airflow.operators.python import PythonOperator
from common.audit_log import summarize_ai_audit_log


with DAG(
    dag_id="ai_audit_log_summary",
    description="Read-only summary of AI SQL workflow events",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    schedule=None,
    catchup=False,
    tags=["dba-platform", "ai-audit"],
) as dag:
    PythonOperator(
        task_id="summarize_ai_audit_log",
        python_callable=summarize_ai_audit_log,
    )
