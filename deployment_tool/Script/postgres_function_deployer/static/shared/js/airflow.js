const airflowPage = document.querySelector(".airflow-page");
const airflowApiStatus = document.getElementById("airflowApiStatus");
const airflowHealthComponents = document.getElementById("airflowHealthComponents");
const airflowError = document.getElementById("airflowError");
const airflowPipelines = document.getElementById("pipelines");
const airflowRunMonitor = document.getElementById("run-monitor");
const airflowPageTitle = document.getElementById("airflowPageTitle");
const airflowRunRows = document.getElementById("airflowRunRows");
const canManageAirflow = airflowPage.dataset.canManageAirflow === "true";
const airflowConfigured = airflowPage.dataset.airflowConfigured === "true";
const csrfToken = document.querySelector('meta[name="csrf-token"]').content;

function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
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

function renderRunMonitor(dags) {
  airflowRunRows.replaceChildren();
  const runs = dags.flatMap((dag) => (dag.runs || []).map((run) => ({ ...run, dag_id: dag.dag_id })));
  if (!runs.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 6;
    cell.textContent = airflowConfigured && canManageAirflow
      ? "No runs yet."
      : "Configure Airflow access to load run history.";
    row.append(cell);
    airflowRunRows.append(row);
    return;
  }

  runs.forEach((run) => {
    const row = document.createElement("tr");
    [run.dag_id, run.dag_run_id || "—"].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = value;
      row.append(cell);
    });

    const stateCell = document.createElement("td");
    const state = document.createElement("span");
    const stateName = (run.state || "unknown").toLowerCase();
    state.className = `airflow-run-state${stateName === "success" ? " is-success" : ""}${stateName === "failed" ? " is-failed" : ""}`;
    state.textContent = stateName;
    stateCell.append(state);
    row.append(stateCell);

    [run.logical_date, run.start_date, run.end_date].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = formatDate(value);
      row.append(cell);
    });
    airflowRunRows.append(row);
  });
}

async function refreshAirflowOverview() {
  if (!airflowConfigured || !canManageAirflow) return;
  airflowError.hidden = true;
  airflowApiStatus.textContent = "Refreshing…";

  try {
    const response = await fetch("/api/airflow/overview", {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Unable to load Airflow status.");

    airflowApiStatus.textContent = "Connected";
    airflowHealthComponents.textContent = Object.entries(result.health)
      .map(([name, state]) => `${name}: ${state}`)
      .join(" · ");

    result.dags.forEach((dag) => {
      const stateElement = document.querySelector(`[data-dag-state="${dag.dag_id}"]`);
      const triggerButton = document.querySelector(`.airflow-trigger[data-dag-id="${dag.dag_id}"]`);
      stateElement.textContent = !dag.available
        ? "NOT DEPLOYED"
        : dag.is_paused
          ? "PAUSED"
          : dag.is_active
            ? "ACTIVE"
            : "INACTIVE";
      stateElement.classList.toggle("airflow-status-ready", dag.available && dag.is_active && !dag.is_paused);
      triggerButton.disabled = !dag.available || !dag.is_active || dag.is_paused;
    });
    renderRunMonitor(result.dags);
  } catch (error) {
    airflowApiStatus.textContent = "Unavailable";
    airflowHealthComponents.textContent = "";
    document.querySelectorAll(".airflow-dag-state").forEach((state) => {
      state.textContent = "UNAVAILABLE";
      state.classList.remove("airflow-status-ready");
    });
    document.querySelectorAll(".airflow-trigger").forEach((button) => {
      button.disabled = true;
    });
    airflowError.textContent = error.message || "Unable to load Airflow status.";
    airflowError.hidden = false;
  }
}

document.querySelectorAll(".airflow-trigger").forEach((button) => {
  button.addEventListener("click", async () => {
    const dagId = button.dataset.dagId;
    button.disabled = true;
    button.textContent = "Triggering…";
    airflowError.hidden = true;
    try {
      const response = await fetch(`/api/airflow/dags/${encodeURIComponent(dagId)}/runs`, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
        },
        body: JSON.stringify({}),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Unable to trigger this Airflow workflow.");
      airflowApiStatus.textContent = `Triggered ${result.run.dag_run_id}`;
    } catch (error) {
      airflowError.textContent = error.message || "Unable to trigger this Airflow workflow.";
      airflowError.hidden = false;
    } finally {
      button.textContent = "Trigger run";
      await refreshAirflowOverview();
    }
  });
});

document.getElementById("airflowRefresh")?.addEventListener("click", refreshAirflowOverview);
window.addEventListener("hashchange", setAirflowView);
setAirflowView();

if (airflowConfigured && canManageAirflow) {
  refreshAirflowOverview();
  window.setInterval(refreshAirflowOverview, 30000);
}
