import base64
import ipaddress
import json
import os
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


_MAX_RESPONSE_BYTES = 1024 * 1024
_DEFAULT_TIMEOUT_SECONDS = 10
AIRFLOW_DAG_IDS = (
    "ai_audit_log_summary",
    "ai_audit_log_daily_summary",
    "user_details_etl",
)
AIRFLOW_DAG_DESCRIPTIONS = {
    "ai_audit_log_summary": {
        "description": "On-demand aggregate of AI SQL audit events.",
        "schedule": "Manual",
    },
    "ai_audit_log_daily_summary": {
        "description": "Daily aggregate of AI SQL audit events by action.",
        "schedule": "Daily",
    },
    "user_details_etl": {
        "description": "Incrementally syncs changed user fields into ETL tables.",
        "schedule": "Daily",
    },
}


class AirflowError(Exception):
    def __init__(self, message, status_code=503):
        super().__init__(message)
        self.status_code = status_code


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _validate_base_url(base_url):
    try:
        parsed = urlsplit(base_url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise AirflowError("AIRFLOW_BASE_URL is invalid.", 503) from exc

    if (
        not hostname
        or parsed.scheme not in {"http", "https"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise AirflowError("AIRFLOW_BASE_URL must be a valid HTTP(S) base URL.", 503)

    is_loopback = hostname.lower() == "localhost"
    try:
        is_loopback = is_loopback or ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        pass

    if parsed.scheme != "https" and not is_loopback:
        raise AirflowError(
            "AIRFLOW_BASE_URL must use HTTPS unless Airflow is on this computer.",
            503,
        )
    if port is not None and not 1 <= port <= 65535:
        raise AirflowError("AIRFLOW_BASE_URL has an invalid port.", 503)

    return base_url.rstrip("/")


class AirflowClient:
    def __init__(self, base_url, username, password, timeout=_DEFAULT_TIMEOUT_SECONDS):
        if not username or not password:
            raise AirflowError(
                "Configure AIRFLOW_API_USERNAME and AIRFLOW_API_PASSWORD to connect.",
                503,
            )
        self.base_url = _validate_base_url(base_url)
        self.username = username
        self.password = password
        self.timeout = timeout
        self._opener = build_opener(_RejectRedirects())

    def _request(self, method, path, payload=None):
        url = f"{self.base_url}/api/v1/{path.lstrip('/')}"
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        credentials = base64.b64encode(
            f"{self.username}:{self.password}".encode("utf-8")
        ).decode("ascii")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Basic {credentials}",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(url, data=body, headers=headers, method=method)

        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                response_body = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(response_body) > _MAX_RESPONSE_BYTES:
                    raise AirflowError("Airflow returned an oversized response.", 502)
        except HTTPError as exc:
            if exc.code in {301, 302, 303, 307, 308}:
                raise AirflowError("Airflow API redirects are not followed.", 502) from exc
            if exc.code in {401, 403}:
                raise AirflowError(
                    "Airflow API authentication failed. Check the configured API account.",
                    502,
                ) from exc
            if exc.code == 404:
                raise AirflowError("The requested Airflow resource was not found.", 502) from exc
            raise AirflowError(
                f"Airflow API returned HTTP {exc.code}.",
                502,
            ) from exc
        except (TimeoutError, URLError, OSError, HTTPException) as exc:
            raise AirflowError(
                "Airflow is unavailable. Check its URL and service status.",
                503,
            ) from exc

        if not response_body:
            return {}
        try:
            result = json.loads(response_body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AirflowError("Airflow returned an invalid JSON response.", 502) from exc
        if not isinstance(result, dict):
            raise AirflowError("Airflow returned an unexpected response.", 502)
        return result

    def health(self):
        result = self._request("GET", "health")
        components = {}
        for component in ("metadatabase", "scheduler", "triggerer"):
            component_result = result.get(component)
            if isinstance(component_result, dict):
                components[component] = component_result.get("status", "unknown")
        return components

    def dags(self):
        result = self._request("GET", "dags?limit=100")
        dags = result.get("dags", [])
        if not isinstance(dags, list):
            raise AirflowError("Airflow returned an unexpected DAG list.", 502)
        configured = {
            dag.get("dag_id"): dag
            for dag in dags
            if isinstance(dag, dict) and dag.get("dag_id") in AIRFLOW_DAG_DESCRIPTIONS
        }
        return [
            {
                "dag_id": dag_id,
                **AIRFLOW_DAG_DESCRIPTIONS[dag_id],
                "available": dag_id in configured,
                "is_active": configured.get(dag_id, {}).get("is_active", False),
                "is_paused": configured.get(dag_id, {}).get("is_paused", False),
            }
            for dag_id in AIRFLOW_DAG_IDS
        ]

    def dag_runs(self, dag_id, limit=10):
        query = urlencode({"limit": min(max(int(limit), 1), 25), "order_by": "-execution_date"})
        result = self._request("GET", f"dags/{dag_id}/dagRuns?{query}")
        runs = result.get("dag_runs", [])
        if not isinstance(runs, list):
            raise AirflowError("Airflow returned an unexpected DAG run list.", 502)
        return [self._public_run(run, dag_id) for run in runs if isinstance(run, dict)]

    def overview(self):
        health = self.health()
        dags = self.dags()
        for dag in dags:
            dag["runs"] = (
                self.dag_runs(dag["dag_id"])
                if dag["available"]
                else []
            )
        return {"health": health, "dags": dags}

    def trigger_dag(self, dag_id, dag_run_id):
        if dag_id not in AIRFLOW_DAG_DESCRIPTIONS:
            raise AirflowError("This Airflow workflow is not available.", 404)
        result = self._request(
            "POST",
            f"dags/{dag_id}/dagRuns",
            {"dag_run_id": dag_run_id, "conf": {}},
        )
        return self._public_run(result, dag_id)

    @staticmethod
    def _public_run(run, dag_id):
        return {
            "dag_id": dag_id,
            "dag_run_id": run.get("dag_run_id", ""),
            "state": run.get("state", "unknown"),
            "logical_date": run.get("logical_date") or run.get("execution_date"),
            "start_date": run.get("start_date"),
            "end_date": run.get("end_date"),
        }


def airflow_client_from_environment():
    base_url = os.getenv("AIRFLOW_BASE_URL", "").strip()
    if not base_url:
        raise AirflowError("Set AIRFLOW_BASE_URL to connect to Airflow.", 503)
    return AirflowClient(
        base_url,
        os.getenv("AIRFLOW_API_USERNAME", "").strip(),
        os.getenv("AIRFLOW_API_PASSWORD", ""),
    )


def airflow_base_url_from_environment():
    base_url = os.getenv("AIRFLOW_BASE_URL", "").strip()
    return _validate_base_url(base_url) if base_url else ""
