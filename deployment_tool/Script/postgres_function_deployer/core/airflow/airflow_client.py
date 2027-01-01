import base64
import ipaddress
import json
import os
from datetime import datetime, timezone
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


_MAX_RESPONSE_BYTES = 1024 * 1024
_DEFAULT_TIMEOUT_SECONDS = 10
_MAX_TASK_LOG_BYTES = 24 * 1024
_MAX_FAILED_TASK_LOGS = 10
_PAGE_SIZE = 100
_RUN_PAGE_SIZE = 10
_MAX_PAGED_ITEMS = 10_000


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

    def discovered_dags(self):
        discovered = []
        offset = 0
        while offset <= _MAX_PAGED_ITEMS:
            result = self._request(
                "GET",
                f"dags?limit={_PAGE_SIZE}&offset={offset}&order_by=dag_id",
            )
            page = result.get("dags", [])
            if not isinstance(page, list):
                raise AirflowError("Airflow returned an unexpected DAG list.", 502)
            discovered.extend(dag for dag in page if isinstance(dag, dict))
            if len(page) < _PAGE_SIZE:
                return discovered
            offset += len(page)
        raise AirflowError("Airflow returned too many DAGs to list safely.", 502)

    def dags(self, registered_dags):
        discovered = {
            dag.get("dag_id"): dag
            for dag in self.discovered_dags()
            if isinstance(dag.get("dag_id"), str)
        }
        dags = []
        for registered in registered_dags:
            dag_id = registered["dag_id"]
            airflow_dag = discovered.get(dag_id, {})
            schedule = (
                airflow_dag.get("timetable_description")
                or airflow_dag.get("schedule_interval")
                or "Unknown"
            )
            dags.append({
                "dag_id": dag_id,
                "display_name": registered["display_name"],
                "description": registered["description"],
                "schedule": str(schedule),
                "available": bool(airflow_dag),
                "is_active": airflow_dag.get("is_active", False),
                "is_paused": airflow_dag.get("is_paused", False),
            })
        return dags

    def dag_runs(self, dag_id, limit=_RUN_PAGE_SIZE):
        runs, _total = self.dag_run_page(dag_id, limit=limit)
        return runs

    def dag_run_page(self, dag_id, limit=_RUN_PAGE_SIZE, offset=0):
        limit = min(max(int(limit), 1), _RUN_PAGE_SIZE)
        offset = max(int(offset), 0)
        query = urlencode({
            "limit": limit,
            "offset": offset,
            "order_by": "-execution_date",
        })
        result = self._request(
            "GET",
            f"dags/{quote(dag_id, safe='')}/dagRuns?{query}",
        )
        runs = result.get("dag_runs", [])
        if not isinstance(runs, list):
            raise AirflowError("Airflow returned an unexpected DAG run list.", 502)
        total = result.get("total_entries")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise AirflowError("Airflow returned an invalid DAG run count.", 502)
        return (
            [self._public_run(run, dag_id) for run in runs if isinstance(run, dict)],
            total,
        )

    def task_instances(self, dag_id, dag_run_id):
        instances = []
        offset = 0
        while offset <= _MAX_PAGED_ITEMS:
            result = self._request(
                "GET",
                f"dags/{quote(dag_id, safe='')}/dagRuns/"
                f"{quote(dag_run_id, safe='')}/taskInstances"
                f"?limit={_PAGE_SIZE}&offset={offset}",
            )
            page = result.get("task_instances", [])
            if not isinstance(page, list):
                raise AirflowError("Airflow returned an unexpected task instance list.", 502)
            instances.extend(item for item in page if isinstance(item, dict))
            if len(page) < _PAGE_SIZE:
                return instances
            offset += len(page)
        raise AirflowError("Airflow returned too many task instances to list safely.", 502)

    def dag_graph(self, dag_id, dag_run_id):
        encoded_dag_id = quote(dag_id, safe="")
        task_result = self._request("GET", f"dags/{encoded_dag_id}/tasks")
        definitions = task_result.get("tasks", [])
        if not isinstance(definitions, list):
            raise AirflowError("Airflow returned an unexpected task graph.", 502)

        instances_by_task = {}
        for instance in self.task_instances(dag_id, dag_run_id):
            task_id = instance.get("task_id")
            if isinstance(task_id, str):
                instances_by_task.setdefault(task_id, []).append(instance)

        definitions_by_id = {
            definition["task_id"]: definition
            for definition in definitions
            if isinstance(definition, dict)
            and isinstance(definition.get("task_id"), str)
        }
        upstream_by_task = {task_id: [] for task_id in definitions_by_id}
        for task_id, definition in definitions_by_id.items():
            for downstream_id in self._string_list(definition.get("downstream_task_ids")):
                if downstream_id in upstream_by_task:
                    upstream_by_task[downstream_id].append(task_id)

        tasks = []
        for task_id, definition in definitions_by_id.items():
            instances = instances_by_task.get(task_id, [])
            states = [instance.get("state") for instance in instances]
            state = self._task_state(states)
            try:
                try_number = max(
                    (int(instance.get("try_number") or 0) for instance in instances),
                    default=0,
                )
            except (TypeError, ValueError) as exc:
                raise AirflowError("Airflow returned an invalid task try number.", 502) from exc

            tasks.append({
                "task_id": task_id,
                "upstream_task_ids": upstream_by_task[task_id],
                "downstream_task_ids": self._string_list(definition.get("downstream_task_ids")),
                "state": state,
                "try_number": try_number,
            })
        return {"dag_id": dag_id, "dag_run_id": dag_run_id, "tasks": tasks}

    def failed_task_logs(self, dag_id, dag_run_id):
        failed_instances = [
            instance
            for instance in self.task_instances(dag_id, dag_run_id)
            if instance.get("state") in {"failed", "up_for_retry"}
        ]
        logs = []
        for instance in failed_instances[:_MAX_FAILED_TASK_LOGS]:
            state = instance["state"]
            task_id = instance.get("task_id")
            if not isinstance(task_id, str):
                raise AirflowError("Airflow returned an invalid task ID.", 502)
            try:
                try_number = max(int(instance.get("try_number") or 1), 1)
            except (TypeError, ValueError) as exc:
                raise AirflowError("Airflow returned an invalid task try number.", 502) from exc

            result = self._request(
                "GET",
                f"dags/{quote(dag_id, safe='')}/dagRuns/"
                f"{quote(dag_run_id, safe='')}/taskInstances/"
                f"{quote(task_id, safe='')}/logs/{try_number}?full_content=true",
            )
            content = result.get("content", "")
            if not isinstance(content, str):
                raise AirflowError("Airflow returned an invalid task log.", 502)
            content_bytes = content.encode("utf-8")
            truncated = len(content_bytes) > _MAX_TASK_LOG_BYTES
            logs.append({
                "task_id": task_id,
                "state": state,
                "try_number": try_number,
                "content": content_bytes[-_MAX_TASK_LOG_BYTES:].decode(
                    "utf-8",
                    errors="replace",
                ),
                "truncated": truncated,
            })
        return {
            "logs": logs,
            "omitted_count": max(0, len(failed_instances) - len(logs)),
        }

    def retry_failed_tasks(self, dag_id, dag_run_id):
        failed_tasks = [
            instance["task_id"]
            for instance in self.task_instances(dag_id, dag_run_id)
            if instance.get("state") in {"failed", "upstream_failed"}
            and isinstance(instance.get("task_id"), str)
        ]
        task_ids = sorted(set(failed_tasks))
        if not task_ids:
            raise AirflowError("This run has no failed tasks to retry.", 409)

        result = self._request(
            "POST",
            f"dags/{quote(dag_id, safe='')}/clearTaskInstances",
            {
                "dry_run": False,
                "task_ids": task_ids,
                "dag_run_id": dag_run_id,
                "only_failed": False,
                "include_downstream": True,
                "include_upstream": False,
                "include_future": False,
                "include_past": False,
                "reset_dag_runs": True,
            },
        )
        cleared = result.get("task_instances", [])
        return {
            "dag_id": dag_id,
            "dag_run_id": dag_run_id,
            "retried_task_ids": task_ids,
            "cleared_task_count": len(cleared) if isinstance(cleared, list) else len(task_ids),
        }

    def set_dag_paused(self, dag_id, paused):
        result = self._request(
            "PATCH",
            f"dags/{quote(dag_id, safe='')}?update_mask=is_paused",
            {"is_paused": bool(paused)},
        )
        return bool(result.get("is_paused", paused))

    def overview(self, registered_dags, run_page=1):
        health = self.health()
        dags = self.dags(registered_dags)
        runs_by_dag = {}
        totals_by_dag = {}
        for dag in dags:
            if dag["available"]:
                runs, total = self.dag_run_page(dag["dag_id"])
                runs_by_dag[dag["dag_id"]] = runs
                totals_by_dag[dag["dag_id"]] = total
            else:
                runs_by_dag[dag["dag_id"]] = []
                totals_by_dag[dag["dag_id"]] = 0

        total_runs = sum(totals_by_dag.values())
        total_pages = max(1, (total_runs + _RUN_PAGE_SIZE - 1) // _RUN_PAGE_SIZE)
        try:
            page = max(1, int(run_page))
        except (TypeError, ValueError) as exc:
            raise AirflowError("The requested run page is invalid.", 400) from exc
        page = min(page, total_pages)
        requested_runs = page * _RUN_PAGE_SIZE
        if requested_runs > _MAX_PAGED_ITEMS:
            raise AirflowError("The requested run page exceeds the safe history limit.", 400)

        for dag_id, total in totals_by_dag.items():
            target = min(requested_runs, total)
            while len(runs_by_dag[dag_id]) < target:
                offset = len(runs_by_dag[dag_id])
                next_runs, _current_total = self.dag_run_page(
                    dag_id,
                    limit=min(_RUN_PAGE_SIZE, target - offset),
                    offset=offset,
                )
                if not next_runs:
                    raise AirflowError(
                        "Airflow run history changed while loading this page.",
                        502,
                    )
                runs_by_dag[dag_id].extend(next_runs)

        all_runs = [
            run
            for runs in runs_by_dag.values()
            for run in runs
        ]
        all_runs.sort(key=self._run_order_key, reverse=True)
        page_runs = all_runs[
            (page - 1) * _RUN_PAGE_SIZE:page * _RUN_PAGE_SIZE
        ]
        page_runs_by_dag = {}
        for run in page_runs:
            page_runs_by_dag.setdefault(run["dag_id"], []).append(run)
        for dag in dags:
            dag["runs"] = page_runs_by_dag.get(dag["dag_id"], [])
        return {
            "health": health,
            "dags": dags,
            "runs": page_runs,
            "run_pagination": {
                "page": page,
                "page_size": _RUN_PAGE_SIZE,
                "total": total_runs,
                "total_pages": total_pages,
            },
        }

    def trigger_dag(self, dag_id, dag_run_id):
        result = self._request(
            "POST",
            f"dags/{quote(dag_id, safe='')}/dagRuns",
            {"dag_run_id": dag_run_id, "conf": {}},
        )
        return self._public_run(result, dag_id)

    @staticmethod
    def _task_state(states):
        priority = (
            "failed",
            "upstream_failed",
            "up_for_retry",
            "running",
            "queued",
            "scheduled",
            "success",
            "skipped",
        )
        for state in priority:
            if state in states:
                return state
        return next((state for state in states if state), "pending")

    @staticmethod
    def _string_list(value):
        if not isinstance(value, list):
            return []
        return [item for item in value if isinstance(item, str)]

    @staticmethod
    def _run_order_key(run):
        logical_date = run.get("logical_date")
        if not isinstance(logical_date, str):
            return float("-inf")
        try:
            parsed = datetime.fromisoformat(logical_date.replace("Z", "+00:00"))
        except ValueError:
            return float("-inf")
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()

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
