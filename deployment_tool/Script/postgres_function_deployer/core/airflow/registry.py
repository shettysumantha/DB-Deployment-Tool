import re

from core.security.security_service import security_connection


_DAG_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,250}$")


def list_registered_dags():
    with security_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT dag_id, display_name, description
                FROM app_security.airflow_dag_registry
                WHERE is_enabled
                ORDER BY display_name, dag_id
                """
            )
            rows = cur.fetchall()

    return [
        {"dag_id": dag_id, "display_name": display_name, "description": description}
        for dag_id, display_name, description in rows
    ]


def register_dag(dag_id, display_name, description, actor_id):
    if not _DAG_ID_PATTERN.fullmatch(dag_id):
        raise ValueError("The Airflow DAG ID is invalid.")

    with security_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO app_security.airflow_dag_registry
                    (dag_id, display_name, description, is_enabled, created_by)
                VALUES (%s, %s, %s, TRUE, %s)
                ON CONFLICT (dag_id) DO UPDATE SET
                    display_name = EXCLUDED.display_name,
                    description = EXCLUDED.description,
                    is_enabled = TRUE,
                    updated_at = CURRENT_TIMESTAMP
                RETURNING dag_id, display_name, description
                """,
                (dag_id, display_name, description, actor_id),
            )
            row = cur.fetchone()
        conn.commit()

    return {"dag_id": row[0], "display_name": row[1], "description": row[2]}


def unregister_dag(dag_id):
    with security_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE app_security.airflow_dag_registry
                SET is_enabled = FALSE, updated_at = CURRENT_TIMESTAMP
                WHERE dag_id = %s AND is_enabled
                RETURNING dag_id
                """,
                (dag_id,),
            )
            row = cur.fetchone()
        conn.commit()

    return row is not None
