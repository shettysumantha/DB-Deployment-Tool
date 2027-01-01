const assistantForm = document.getElementById("assistantForm");
const assistantPrompt = document.getElementById("assistantPrompt");
const assistantMessages = document.getElementById("assistantMessages");
const assistantError = document.getElementById("assistantError");
const assistantReviewError = document.getElementById("assistantReviewError");
const csrfToken = document.querySelector('meta[name="csrf-token"]').content;
const askView = document.getElementById("assistantAskView");
const reviewView = document.getElementById("assistantReviewView");
const reviewEmpty = document.getElementById("assistantReviewEmpty");
const reviewContent = document.getElementById("assistantReviewContent");
const auditView = document.getElementById("assistantAuditView");
const assistantSql = document.getElementById("assistantSql");
const assistantApproval = document.getElementById("assistantApproval");
const assistantExecute = document.getElementById("assistantExecute");
const assistantResults = document.getElementById("assistantResults");
const auditRows = document.getElementById("assistantAuditRows");
const auditError = document.getElementById("assistantAuditError");
const pageTitle = document.getElementById("assistantPageTitle");
let currentPrompt = "";

function appendMessage(role, text) {
  const message = document.createElement("article");
  message.className = `assistant-message assistant-message-${role}`;
  message.textContent = text;
  assistantMessages.append(message);
  assistantMessages.scrollTop = assistantMessages.scrollHeight;
}

function setWorkflowStep(view) {
  const activeStep = view === "review"
    ? !currentPrompt ? "review" : assistantApproval?.checked ? "approval" : "safety"
    : view === "audit" ? "audit" : "ask";
  document.querySelectorAll(".assistant-step[data-step]").forEach((step) => {
    const stepName = step.dataset.step;
    const active = stepName === activeStep;
    step.classList.toggle("is-current", active);
    step.classList.toggle(
      "is-complete",
      view === "review" && (
        stepName === "ask" || Boolean(currentPrompt) && stepName === "review"
      )
        || view === "review" && assistantApproval?.checked && stepName === "safety"
        || view === "audit" && ["ask", "review", "safety", "approval"].includes(stepName),
    );
  });
}

async function switchView() {
  const hash = window.location.hash.toLowerCase() || "#ask-ai";
  const view = hash === "#sql-review"
    ? "review"
    : hash === "#ai-audit-log"
      ? "audit"
      : "ask";

  if (askView) askView.hidden = view !== "ask";
  if (reviewView) reviewView.hidden = view !== "review";
  if (auditView) auditView.hidden = view !== "audit";
  if (pageTitle) pageTitle.textContent = view === "review" ? "SQL Review" : view === "audit" ? "AI Audit Log" : "Ask AI";
  setWorkflowStep(view);
  document.querySelectorAll(".workflow-nav-children a").forEach((link) => {
    const active = link.hash === hash && link.pathname === window.location.pathname;
    link.classList.toggle("active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  if (view === "audit") await loadAuditLog();
}

async function loadAuditLog() {
  auditError.hidden = true;
  auditRows.replaceChildren();
  const loading = document.createElement("tr");
  const loadingCell = document.createElement("td");
  loadingCell.colSpan = 5;
  loadingCell.textContent = "Loading audit events…";
  loading.append(loadingCell);
  auditRows.append(loading);

  try {
    const response = await fetch("/api/assistant/audit-log", {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Unable to load audit events.");
    auditRows.replaceChildren();
    if (!result.events.length) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 5;
      cell.textContent = "No AI SQL events have been recorded.";
      row.append(cell);
      auditRows.append(row);
      return;
    }

    result.events.forEach((event) => {
      const row = document.createElement("tr");
      const values = [
        event.action.replace("AI_SQL_", "").replaceAll("_", " "),
        event.database,
        event.row_count === null ? "—" : String(event.row_count ?? "—"),
        event.sql_sha256 ? event.sql_sha256.slice(0, 12) : "—",
        new Date(event.timestamp).toLocaleString(),
      ];
      values.forEach((value, index) => {
        const cell = document.createElement("td");
        if (index === 3) {
          const fingerprint = document.createElement("code");
          fingerprint.textContent = value;
          cell.append(fingerprint);
        } else {
          cell.textContent = value;
        }
        row.append(cell);
      });
      auditRows.append(row);
    });
  } catch (error) {
    auditRows.replaceChildren();
    auditError.textContent = error.message || "Unable to load audit events.";
    auditError.hidden = false;
  }
}

function renderResults(result) {
  assistantResults.replaceChildren();
  const heading = document.createElement("h3");
  heading.textContent = `${result.rows.length} row${result.rows.length === 1 ? "" : "s"} returned`;
  assistantResults.append(heading);

  const wrapper = document.createElement("div");
  wrapper.className = "table-wrap";
  const table = document.createElement("table");
  const head = document.createElement("thead");
  const headerRow = document.createElement("tr");
  result.columns.forEach((column) => {
    const cell = document.createElement("th");
    cell.textContent = column;
    headerRow.append(cell);
  });
  head.append(headerRow);
  table.append(head);

  const body = document.createElement("tbody");
  result.rows.forEach((values) => {
    const row = document.createElement("tr");
    values.forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = value === null ? "NULL" : String(value);
      row.append(cell);
    });
    body.append(row);
  });
  table.append(body);
  wrapper.append(table);
  assistantResults.append(wrapper);
  if (result.truncated) {
    const note = document.createElement("p");
    note.className = "assistant-audit-note";
    note.textContent = `Results were truncated at the ${result.row_limit}-row safety limit.`;
    assistantResults.append(note);
  }
  assistantResults.hidden = false;
}

if (assistantForm) {
  assistantForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const message = assistantPrompt.value.trim();
    if (!message) return;

    assistantError.hidden = true;
    assistantError.textContent = "";
    assistantResults.hidden = true;
    const submitButton = assistantForm.querySelector('button[type="submit"]');
    submitButton.disabled = true;
    appendMessage("user", message);

    try {
      const response = await fetch("/api/assistant/sql", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
        },
        body: JSON.stringify({ message }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "The SQL generation request failed.");
      currentPrompt = message;
      document.getElementById("assistantReviewPrompt").textContent = message;
      assistantSql.value = result.sql;
      reviewEmpty.hidden = true;
      reviewContent.hidden = false;
      assistantApproval.checked = false;
      assistantApproval.disabled = false;
      assistantExecute.disabled = true;
      appendMessage("assistant", "A read-only query is ready. Review it before approving execution.");
      window.location.hash = "sql-review";
      await switchView();
    } catch (error) {
      assistantError.textContent = error.message || "The SQL generation request failed.";
      assistantError.hidden = false;
    } finally {
      submitButton.disabled = false;
      assistantPrompt.focus();
    }
  });
}

assistantApproval?.addEventListener("change", () => {
  assistantExecute.disabled = !assistantApproval.checked;
  setWorkflowStep("review");
});

assistantSql?.addEventListener("input", () => {
  assistantApproval.checked = false;
  assistantExecute.disabled = true;
  assistantResults.hidden = true;
});

assistantExecute?.addEventListener("click", async () => {
  assistantReviewError.hidden = true;
  assistantReviewError.textContent = "";
  assistantExecute.disabled = true;
  assistantExecute.textContent = "Executing…";

  try {
    const response = await fetch("/api/assistant/execute", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrfToken,
      },
      body: JSON.stringify({ sql: assistantSql.value, approved: assistantApproval.checked }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "The query could not be executed.");
    renderResults(result);
    window.location.hash = "sql-review";
  } catch (error) {
    assistantReviewError.textContent = error.message || "The query could not be executed.";
    assistantReviewError.hidden = false;
  } finally {
    assistantExecute.textContent = "Approve and execute";
    assistantApproval.checked = false;
    assistantExecute.disabled = true;
  }
});

document.getElementById("assistantBack")?.addEventListener("click", () => {
  window.location.hash = "ask-ai";
});

document.getElementById("assistantRefreshAudit")?.addEventListener("click", loadAuditLog);

document.getElementById("assistantConnect")?.addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const select = document.getElementById("assistantDatabase");
  const status = document.getElementById("assistantConnectionStatus");
  const databaseId = select.value;
  if (!databaseId) {
    status.textContent = "Select a saved database connection first.";
    return;
  }

  button.disabled = true;
  status.textContent = "Connecting…";
  try {
    const response = await fetch(`/api/database-connections/${encodeURIComponent(databaseId)}/connect`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrfToken },
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Unable to connect to the database.");
    const option = select.selectedOptions[0];
    document.getElementById("assistantDatabaseName").textContent =
      `${option.dataset.name} (${option.dataset.environment})`;
    status.textContent = "Connected. Database queries remain read-only.";
    assistantForm.querySelector('button[type="submit"]').disabled = false;
  } catch (error) {
    document.getElementById("assistantDatabaseName").textContent = "Not connected";
    assistantForm.querySelector('button[type="submit"]').disabled = true;
    status.textContent = error.message || "Unable to connect to the database.";
  } finally {
    button.disabled = false;
  }
});

window.addEventListener("hashchange", switchView);
switchView();
