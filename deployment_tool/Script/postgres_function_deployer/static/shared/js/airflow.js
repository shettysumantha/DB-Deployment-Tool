const airflowPage = document.querySelector(".airflow-page");
const airflowApiStatus = document.getElementById("airflowApiStatus");
const airflowHealthComponents = document.getElementById("airflowHealthComponents");
const airflowError = document.getElementById("airflowError");
const airflowPipelines = document.getElementById("pipelines");
const airflowRunMonitor = document.getElementById("run-monitor");
const airflowPageTitle = document.getElementById("airflowPageTitle");
const airflowRunRows = document.getElementById("airflowRunRows");
const airflowRunPagination = document.getElementById("airflowRunPagination");
const airflowDialog = document.getElementById("airflowRunDialog");
const airflowGraphCanvas = document.getElementById("airflowGraphCanvas");
const airflowGraphStatus = document.getElementById("airflowGraphStatus");
const airflowLogsPanel = document.getElementById("airflowLogsPanel");
const airflowLogs = document.getElementById("airflowLogs");
const canManageAirflow = airflowPage.dataset.canManageAirflow === "true";
const airflowConfigured = airflowPage.dataset.airflowConfigured === "true";
const csrfToken = document.querySelector('meta[name="csrf-token"]').content;
const AIRFLOW_PAGE_WINDOW = 5;
let selectedRun = null;
let airflowRuns = [];
let airflowRunPage = 1;
let airflowRunPaginationState = null;
let graphRefreshTimer = null;

function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

async function requestJson(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    credentials: "same-origin",
    headers: { Accept: "application/json", ...(options.headers || {}) },
  });
  if (response.status === 401) {
    const returnTo = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    window.location.assign(`/login?force=1&next=${encodeURIComponent(returnTo)}`);
    throw new Error("Your sign-in session expired. Redirecting to login.");
  }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Airflow request failed.");
  return result;
}

function setAirflowView() {
  const view = window.location.hash.toLowerCase() === "#run-monitor"
    ? "run-monitor"
    : "pipelines";
  airflowPipelines.hidden = view !== "pipelines";
  airflowRunMonitor.hidden = view !== "run-monitor";
  airflowPageTitle.textContent = view === "run-monitor" ? "Run Monitor" : "Airflow pipelines";

  const activeHash = `#${view}`;
  document.querySelectorAll(".workflow-nav-children a").forEach((link) => {
    const active = link.pathname === window.location.pathname && link.hash === activeHash;
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
}

function appendCell(row, value) {
  const cell = document.createElement("td");
  cell.textContent = value || "—";
  row.append(cell);
  return cell;
}

function actionButton(label, action, dagId, runId) {
  const button = document.createElement("button");
  button.className = "btn btn-secondary airflow-run-action";
  button.type = "button";
  button.dataset.action = action;
  button.dataset.dagId = dagId;
  button.dataset.runId = runId;
  button.textContent = label;
  return button;
}

function renderRunMonitor(runs, pagination) {
  airflowRuns = runs;
  airflowRunPaginationState = pagination;
  airflowRunPage = pagination.page;
  renderRunPage();
}

function renderRunPage() {
  airflowRunRows.replaceChildren();
  if (!airflowRuns.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 7;
    cell.textContent = airflowConfigured ? "No runs yet." : "Configure Airflow access to load run history.";
    row.append(cell);
    airflowRunRows.append(row);
    airflowRunPagination.hidden = true;
    return;
  }

  airflowRuns.forEach((run) => {
    const row = document.createElement("tr");
    appendCell(row, run.dag_id);
    appendCell(row, run.dag_run_id);

    const stateCell = document.createElement("td");
    const state = document.createElement("span");
    const stateName = String(run.state || "unknown").toLowerCase();
    state.className = `airflow-run-state${stateName === "success" ? " is-success" : ""}${stateName === "failed" ? " is-failed" : ""}`;
    state.textContent = stateName;
    stateCell.append(state);
    row.append(stateCell);

    [run.logical_date, run.start_date, run.end_date].forEach((value) => {
      appendCell(row, formatDate(value));
    });

    const actions = document.createElement("td");
    actions.className = "airflow-row-actions";
    actions.append(actionButton("Progress", "progress", run.dag_id, run.dag_run_id));
    actions.append(actionButton("View error logs", "logs", run.dag_id, run.dag_run_id));
    if (canManageAirflow && stateName === "failed") {
      actions.append(actionButton("Retry failed tasks", "retry", run.dag_id, run.dag_run_id));
    }
    row.append(actions);
    airflowRunRows.append(row);
  });
  renderRunPagination(airflowRunPaginationState);
}

function renderRunPagination(pagination) {
  const totalPages = pagination.total_pages;
  airflowRunPagination.replaceChildren();
  airflowRunPagination.hidden = false;

  const summary = document.createElement("span");
  summary.className = "airflow-pagination-summary";
  summary.textContent = `Showing ${((airflowRunPage - 1) * pagination.page_size) + 1}–${Math.min(
    airflowRunPage * pagination.page_size,
    pagination.total,
  )} of ${pagination.total} runs`;
  airflowRunPagination.append(summary);

  const firstPage = Math.floor((airflowRunPage - 1) / AIRFLOW_PAGE_WINDOW) * AIRFLOW_PAGE_WINDOW + 1;
  const lastPage = Math.min(firstPage + AIRFLOW_PAGE_WINDOW - 1, totalPages);
  const addPageButton = (label, page, ariaLabel = label, isArrow = false) => {
    const button = document.createElement("button");
    button.className = `btn ${page === airflowRunPage ? "btn-primary" : "btn-secondary"}${isArrow ? " airflow-pagination-arrow" : ""}`;
    button.type = "button";
    button.textContent = label;
    button.setAttribute("aria-label", ariaLabel);
    if (page === airflowRunPage) button.setAttribute("aria-current", "page");
    button.addEventListener("click", () => refreshAirflowOverview(page));
    airflowRunPagination.append(button);
  };
  const addDisabledArrow = (label, ariaLabel) => {
    const button = document.createElement("button");
    button.className = "btn btn-secondary airflow-pagination-arrow";
    button.type = "button";
    button.textContent = label;
    button.disabled = true;
    button.setAttribute("aria-label", ariaLabel);
    airflowRunPagination.append(button);
  };

  if (airflowRunPage > 1) addPageButton("‹", airflowRunPage - 1, "Previous run page", true);
  else addDisabledArrow("‹", "No previous run page");
  for (let page = firstPage; page <= lastPage; page += 1) {
    addPageButton(String(page), page, `Run page ${page}`);
  }
  if (airflowRunPage < totalPages) addPageButton("›", airflowRunPage + 1, "Next run page", true);
  else addDisabledArrow("›", "No next run page");
}

function updateDagRow(dag) {
  const stateElement = Array.from(document.querySelectorAll(".airflow-dag-state"))
    .find((state) => state.dataset.dagState === dag.dag_id);
  if (!stateElement) return;

  stateElement.textContent = !dag.available
    ? "NOT DEPLOYED"
    : dag.is_paused
      ? "PAUSED"
      : dag.is_active
        ? "ACTIVE"
        : "INACTIVE";
  stateElement.classList.toggle("airflow-status-ready", dag.available && dag.is_active && !dag.is_paused);

  const schedule = Array.from(document.querySelectorAll(".airflow-schedule"))
    .find((item) => item.dataset.dagSchedule === dag.dag_id);
  if (schedule) schedule.textContent = dag.schedule || "Unknown";

  const trigger = Array.from(document.querySelectorAll(".airflow-trigger"))
    .find((button) => button.dataset.dagId === dag.dag_id);
  if (trigger) {
    trigger.disabled = !dag.available || !dag.is_active;
    trigger.title = dag.is_paused
      ? "This manual run will remain queued until the DAG is resumed."
      : "";
  }

  const pause = Array.from(document.querySelectorAll(".airflow-pause"))
    .find((button) => button.dataset.dagId === dag.dag_id);
  if (pause) {
    pause.textContent = dag.is_paused ? "Resume DAG" : "Pause DAG";
    pause.disabled = !dag.available || !dag.is_active;
  }
}

async function refreshAirflowOverview(page = airflowRunPage) {
  if (!airflowConfigured) return;
  if (!Number.isInteger(page) || page < 1) page = airflowRunPage;
  airflowError.hidden = true;
  airflowApiStatus.textContent = "Refreshing…";

  try {
    const result = await requestJson(`/api/airflow/overview?page=${encodeURIComponent(page)}`);
    airflowApiStatus.textContent = "Connected";
    airflowHealthComponents.textContent = Object.entries(result.health || {})
      .map(([name, state]) => `${name}: ${state}`)
      .join(" · ");
    (result.dags || []).forEach(updateDagRow);
    renderRunMonitor(result.runs || [], result.run_pagination);
  } catch (error) {
    airflowApiStatus.textContent = "Unavailable";
    airflowHealthComponents.textContent = "";
    document.querySelectorAll(".airflow-dag-state").forEach((state) => {
      state.textContent = "UNAVAILABLE";
      state.classList.remove("airflow-status-ready");
    });
    document.querySelectorAll(".airflow-trigger, .airflow-pause").forEach((button) => {
      button.disabled = true;
    });
    airflowError.textContent = error.message || "Unable to load Airflow status.";
    airflowError.hidden = false;
  }
}

async function triggerDag(button) {
  const dagId = button.dataset.dagId;
  button.disabled = true;
  button.textContent = "Triggering…";
  airflowError.hidden = true;
  try {
    const result = await requestJson(`/api/airflow/dags/${encodeURIComponent(dagId)}/runs`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
      body: JSON.stringify({}),
    });
    airflowApiStatus.textContent = `Triggered ${result.run.dag_run_id}`;
  } catch (error) {
    airflowError.textContent = error.message || "Unable to trigger this Airflow workflow.";
    airflowError.hidden = false;
  } finally {
    button.textContent = "Trigger run";
    await refreshAirflowOverview();
  }
}

async function setDagPaused(button) {
  const paused = button.textContent === "Pause DAG";
  button.disabled = true;
  try {
    await requestJson(`/api/airflow/dags/${encodeURIComponent(button.dataset.dagId)}/pause`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
      body: JSON.stringify({ paused }),
    });
    await refreshAirflowOverview();
  } catch (error) {
    airflowError.textContent = error.message || "Unable to update the DAG schedule.";
    airflowError.hidden = false;
    button.disabled = false;
  }
}

function setDialogStatus(message) {
  airflowGraphStatus.textContent = message;
}

function taskLevel(taskId, tasksById, levels, visiting) {
  if (levels.has(taskId)) return levels.get(taskId);
  if (visiting.has(taskId)) return 0;
  visiting.add(taskId);
  const task = tasksById.get(taskId);
  const parents = (task?.upstream_task_ids || []).filter((id) => tasksById.has(id));
  const level = parents.length
    ? Math.max(...parents.map((id) => taskLevel(id, tasksById, levels, visiting))) + 1
    : 0;
  visiting.delete(taskId);
  levels.set(taskId, level);
  return level;
}

function renderTaskGraph(tasks) {
  airflowGraphCanvas.replaceChildren();
  if (!tasks.length) {
    setDialogStatus("No task graph is available for this run.");
    return;
  }

  const tasksById = new Map(tasks.map((task) => [task.task_id, task]));
  const levels = new Map();
  tasks.forEach((task) => taskLevel(task.task_id, tasksById, levels, new Set()));
  const groups = new Map();
  tasks.forEach((task) => {
    const level = levels.get(task.task_id) || 0;
    if (!groups.has(level)) groups.set(level, []);
    groups.get(level).push(task);
  });

  const nodeWidth = 190;
  const nodeHeight = 70;
  const gapX = 84;
  const gapY = 26;
  const margin = 20;
  const orderedLevels = Array.from(groups.keys()).sort((left, right) => left - right);
  const positions = new Map();
  let maxRows = 1;
  orderedLevels.forEach((level) => {
    const group = groups.get(level);
    maxRows = Math.max(maxRows, group.length);
    group.forEach((task, index) => {
      positions.set(task.task_id, {
        x: margin + level * (nodeWidth + gapX),
        y: margin + index * (nodeHeight + gapY),
      });
    });
  });

  const width = margin * 2 + (orderedLevels.length * nodeWidth) + ((orderedLevels.length - 1) * gapX);
  const height = margin * 2 + (maxRows * nodeHeight) + ((maxRows - 1) * gapY);
  const stage = document.createElement("div");
  stage.className = "airflow-graph-stage";
  stage.style.width = `${width}px`;
  stage.style.height = `${height}px`;
  const edges = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  edges.setAttribute("class", "airflow-graph-edges");
  edges.setAttribute("width", String(width));
  edges.setAttribute("height", String(height));
  edges.setAttribute("viewBox", `0 0 ${width} ${height}`);

  tasks.forEach((task) => {
    const start = positions.get(task.task_id);
    (task.downstream_task_ids || []).forEach((downstreamId) => {
      const end = positions.get(downstreamId);
      if (!start || !end) return;
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      const x1 = start.x + nodeWidth;
      const y1 = start.y + nodeHeight / 2;
      const x2 = end.x;
      const y2 = end.y + nodeHeight / 2;
      const curve = Math.max(28, (x2 - x1) / 2);
      path.setAttribute("d", `M ${x1} ${y1} C ${x1 + curve} ${y1}, ${x2 - curve} ${y2}, ${x2} ${y2}`);
      edges.append(path);
    });
  });
  stage.append(edges);

  const states = new Set([
    "failed", "upstream_failed", "up_for_retry", "running", "queued", "scheduled",
    "success", "skipped", "deferred", "up_for_reschedule", "restarting",
    "shutdown", "removed",
  ]);
  tasks.forEach((task) => {
    const position = positions.get(task.task_id);
    const node = document.createElement("div");
    const state = states.has(task.state) ? task.state : "pending";
    node.className = `airflow-graph-node is-${state}`;
    node.style.left = `${position.x}px`;
    node.style.top = `${position.y}px`;
    const name = document.createElement("strong");
    name.textContent = task.task_id;
    const status = document.createElement("small");
    const stateLabel = task.state || state;
    status.textContent = task.try_number ? `${stateLabel} · try ${task.try_number}` : stateLabel;
    node.append(name, status);
    stage.append(node);
  });
  airflowGraphCanvas.append(stage);
  setDialogStatus(`Showing ${tasks.length} tasks. Progress refreshes every 15 seconds.`);
}

async function refreshRunGraph() {
  if (!selectedRun) return;
  try {
    const url = `/api/airflow/dags/${encodeURIComponent(selectedRun.dagId)}/runs/${encodeURIComponent(selectedRun.runId)}/graph`;
    const result = await requestJson(url);
    renderTaskGraph(result.tasks || []);
  } catch (error) {
    setDialogStatus(error.message || "Unable to load task progress.");
  }
}

async function openRunProgress(dagId, runId) {
  selectedRun = { dagId, runId };
  airflowLogsPanel.hidden = true;
  airflowLogs.replaceChildren();
  airflowGraphCanvas.replaceChildren();
  setDialogStatus("Loading task graph…");
  airflowDialog.showModal();
  await refreshRunGraph();
  window.clearInterval(graphRefreshTimer);
  graphRefreshTimer = window.setInterval(refreshRunGraph, 15000);
}

async function showRunLogs(dagId, runId) {
  selectedRun = { dagId, runId };
  airflowLogsPanel.hidden = false;
  airflowLogs.replaceChildren();
  setDialogStatus("Loading failed task logs…");
  airflowDialog.showModal();
  try {
    const url = `/api/airflow/dags/${encodeURIComponent(dagId)}/runs/${encodeURIComponent(runId)}/logs`;
    const result = await requestJson(url);
    if (!result.logs?.length) {
      const empty = document.createElement("p");
      empty.textContent = "No failed task logs are available for this run.";
      airflowLogs.append(empty);
    } else {
      result.logs.forEach((log) => {
        const details = document.createElement("details");
        details.className = "airflow-log-entry";
        const summary = document.createElement("summary");
        summary.textContent = `${log.task_id} · ${log.state} · try ${log.try_number}`;
        const content = document.createElement("pre");
        content.textContent = `${log.truncated ? "[Showing the last 24 KB of this log]\n" : ""}${log.content}`;
        details.append(summary, content);
        airflowLogs.append(details);
      });
    }
    const omitted = result.omitted_count || 0;
    setDialogStatus(
      `Loaded ${result.logs?.length || 0} failed task log(s).${omitted ? ` ${omitted} additional logs were omitted; open Airflow for the full run.` : ""}`,
    );
  } catch (error) {
    setDialogStatus(error.message || "Unable to load task logs.");
  }
  window.clearInterval(graphRefreshTimer);
  graphRefreshTimer = window.setInterval(refreshRunGraph, 15000);
}

async function retryRun(button) {
  const url = `/api/airflow/dags/${encodeURIComponent(button.dataset.dagId)}/runs/${encodeURIComponent(button.dataset.runId)}/retry`;
  button.disabled = true;
  button.textContent = "Retrying…";
  try {
    const result = await requestJson(url, {
      method: "POST",
      headers: { "X-CSRFToken": csrfToken },
    });
    airflowApiStatus.textContent = `Retrying ${result.retry.retried_task_ids.length} failed task(s)`;
    await refreshAirflowOverview();
    await openRunProgress(button.dataset.dagId, button.dataset.runId);
  } catch (error) {
    airflowError.textContent = error.message || "Unable to retry failed tasks.";
    airflowError.hidden = false;
    button.disabled = false;
    button.textContent = "Retry failed tasks";
  }
}

async function loadAvailableDags() {
  const select = document.getElementById("airflowDAGSelect");
  const status = document.getElementById("airflowRegistryStatus");
  const registerButton = document.getElementById("airflowRegisterDag");
  status.textContent = "Loading DAGs from Airflow…";
  select.disabled = true;
  registerButton.disabled = true;
  try {
    const result = await requestJson("/api/admin/airflow/dags");
    const available = result.dags.filter((dag) => !dag.registered);
    select.replaceChildren();
    if (!available.length) {
      select.add(new Option("No unregistered DAGs found", ""));
      status.textContent = "All currently discovered DAGs are registered.";
      return;
    }
    select.add(new Option("Select a DAG", ""));
    available.forEach((dag) => {
      select.add(new Option(`${dag.display_name} (${dag.dag_id}) · ${dag.schedule}`, dag.dag_id));
    });
    select.disabled = false;
    registerButton.disabled = false;
    status.textContent = `${available.length} unregistered DAG(s) found.`;
  } catch (error) {
    status.textContent = error.message || "Unable to load DAGs from Airflow.";
  }
}

async function registerSelectedDag() {
  const select = document.getElementById("airflowDAGSelect");
  const status = document.getElementById("airflowRegistryStatus");
  if (!select.value) {
    status.textContent = "Select a DAG to register.";
    return;
  }
  try {
    await requestJson("/api/admin/airflow/dags", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
      body: JSON.stringify({ dag_id: select.value }),
    });
    window.location.reload();
  } catch (error) {
    status.textContent = error.message || "Unable to register the DAG.";
  }
}

async function unregisterDag(button) {
  if (!window.confirm(`Remove ${button.dataset.dagId} from the frontend workflow list?`)) return;
  try {
    await requestJson(`/api/admin/airflow/dags/${encodeURIComponent(button.dataset.dagId)}`, {
      method: "DELETE",
      headers: { "X-CSRFToken": csrfToken },
    });
    button.closest("tr").remove();
    await refreshAirflowOverview();
  } catch (error) {
    airflowError.textContent = error.message || "Unable to remove the DAG.";
    airflowError.hidden = false;
  }
}

airflowPipelines.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.classList.contains("airflow-trigger")) triggerDag(button);
  else if (button.classList.contains("airflow-pause")) setDagPaused(button);
  else if (button.classList.contains("airflow-unregister")) unregisterDag(button);
});

airflowRunRows.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  if (button.dataset.action === "progress") openRunProgress(button.dataset.dagId, button.dataset.runId);
  else if (button.dataset.action === "logs") showRunLogs(button.dataset.dagId, button.dataset.runId);
  else if (button.dataset.action === "retry") retryRun(button);
});

document.getElementById("airflowRefresh")?.addEventListener("click", () => refreshAirflowOverview());
document.getElementById("airflowDiscoverDags")?.addEventListener("click", loadAvailableDags);
document.getElementById("airflowRegisterDag")?.addEventListener("click", registerSelectedDag);
document.getElementById("airflowCloseDialog")?.addEventListener("click", () => airflowDialog.close());
airflowDialog.addEventListener("close", () => {
  selectedRun = null;
  window.clearInterval(graphRefreshTimer);
});
window.addEventListener("hashchange", setAirflowView);
setAirflowView();

if (airflowConfigured) {
  refreshAirflowOverview();
  window.setInterval(() => refreshAirflowOverview(), 15000);
}
