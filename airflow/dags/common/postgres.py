import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from airflow.providers.postgres.hooks.postgres import PostgresHook


_LOGGER = logging.getLogger(__name__)
_SQL_ROOT = (Path(__file__).resolve().parents[2] / "sql").resolve()
READ_ONLY_CONNECTION_ID = "dba_platform_readonly"
ETL_CONNECTION_ID = "dba_platform_etl"


def _read_sql(sql_file: str) -> str:
    path = (_SQL_ROOT / sql_file).resolve()
    if not path.is_relative_to(_SQL_ROOT):
        raise ValueError(f"SQL file must be inside {_SQL_ROOT}: {sql_file}")
    return path.read_text(encoding="utf-8")


def fetch_one(
    sql_file: str,
    parameters: Mapping[str, Any] | None = None,
    connection_id: str = READ_ONLY_CONNECTION_ID,
) -> tuple[Any, ...] | None:
    row = PostgresHook(postgres_conn_id=connection_id).get_first(
        _read_sql(sql_file),
        parameters=parameters,
    )
    _LOGGER.info(
        "Read one row using %s (%s)",
        sql_file,
        "found" if row is not None else "empty",
    )
    return row


def fetch_all(
    sql_file: str,
    parameters: Mapping[str, Any] | None = None,
    connection_id: str = READ_ONLY_CONNECTION_ID,
) -> list[tuple[Any, ...]]:
    rows = PostgresHook(postgres_conn_id=connection_id).get_records(
        _read_sql(sql_file),
        parameters=parameters,
    )
    _LOGGER.info("Read %d rows using %s", len(rows), sql_file)
    return rows


def execute_sql_file(
    sql_file: str,
    parameters: Mapping[str, Any] | None = None,
    connection_id: str = ETL_CONNECTION_ID,
) -> int:
    return execute_sql_transaction([sql_file], parameters, connection_id)


def execute_sql_transaction(
    sql_files: Sequence[str],
    parameters: Mapping[str, Any] | None = None,
    connection_id: str = ETL_CONNECTION_ID,
) -> int:
    if not sql_files:
        raise ValueError("At least one SQL file is required")

    queries = [(sql_file, _read_sql(sql_file)) for sql_file in sql_files]
    connection = PostgresHook(postgres_conn_id=connection_id).get_conn()
    affected_rows = 0
    completed_steps = []
    try:
        connection.autocommit = False
        with connection:
            with connection.cursor() as cursor:
                for sql_file, query in queries:
                    cursor.execute(query, parameters)
                    row_count = max(cursor.rowcount, 0)
                    affected_rows += row_count
                    completed_steps.append((sql_file, row_count))
    finally:
        connection.close()

    for sql_file, row_count in completed_steps:
        _LOGGER.info("Committed %s; affected rows: %d", sql_file, row_count)
    return affected_rows
