#!/usr/bin/env python3
"""Zero-dependency, 100% synthetic dual-path B2B Risk Management demo web app."""

from __future__ import annotations

import argparse
import copy
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from typing import Any
from urllib.parse import parse_qs, urlparse


INITIAL_LIMITS: list[dict[str, Any]] = [
    {
        "id": "LIM-1001",
        "counterparty": "Northwind Holdings",
        "risk_tier": "Tier-1",
        "status": "Active",
        "credit_limit_usd": 5000000,
        "utilized_usd": 2150000,
        "expiry_date": "2027-06-30",
        "notes": "Quarterly exposure review passed.",
        "revision_reason": "Initial baseline",
    },
    {
        "id": "LIM-1002",
        "counterparty": "Solstice Trading",
        "risk_tier": "Tier-2",
        "status": "Active",
        "credit_limit_usd": 2500000,
        "utilized_usd": 1950000,
        "expiry_date": "2027-03-31",
        "notes": "High utilization watch.",
        "revision_reason": "Initial baseline",
    },
    {
        "id": "LIM-1003",
        "counterparty": "Harborline Logistics",
        "risk_tier": "Tier-2",
        "status": "Suspended",
        "credit_limit_usd": 1200000,
        "utilized_usd": 0,
        "expiry_date": "2026-12-31",
        "notes": "Pending annual financial statement.",
        "revision_reason": "Initial baseline",
    },
    {
        "id": "LIM-1004",
        "counterparty": "Aurora Capital",
        "risk_tier": "Tier-1",
        "status": "Active",
        "credit_limit_usd": 8000000,
        "utilized_usd": 3400000,
        "expiry_date": "2027-09-30",
        "notes": "Primary FX settlement counterparty.",
        "revision_reason": "Initial baseline",
    },
]

INITIAL_ALERTS: list[dict[str, Any]] = [
    {
        "alert_id": "ALT-2001",
        "counterparty": "Solstice Trading",
        "severity": "High",
        "metric": "Utilization 78%",
        "state": "Open",
    },
    {
        "alert_id": "ALT-2002",
        "counterparty": "Harborline Logistics",
        "severity": "Medium",
        "metric": "Renewal overdue",
        "state": "Acknowledged",
    },
]

INITIAL_APPROVALS: list[dict[str, Any]] = [
    {
        "approval_id": "APR-3001",
        "counterparty": "Aurora Capital",
        "requested_limit_usd": 9500000,
        "requested_by": "risk_analyst_demo",
        "status": "Pending",
    },
]


_HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Meridian Risk Desk — Counterparty Risk Management</title>
<style>
  * { box-sizing: border-box; font-family: system-ui, -apple-system, sans-serif; }
  body { margin: 0; background: #f4f6f9; color: #1e293b; }
  header { background: #0f172a; color: #fff; padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; }
  .badge { padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; background: #334155; }
  .badge.write { background: #047857; }
  .tabs { display: flex; gap: 8px; padding: 12px 24px 0; background: #fff; border-bottom: 1px solid #cbd5e1; }
  .tab { padding: 10px 16px; border: none; background: transparent; cursor: pointer; font-weight: 600; color: #475569; border-bottom: 2px solid transparent; }
  .tab.active { color: #0f172a; border-bottom-color: #2563eb; }
  main { padding: 20px 24px; max-width: 1280px; margin: 0 auto; }
  .card { background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; margin-bottom: 16px; }
  .filters { display: flex; gap: 12px; flex-wrap: wrap; align-items: flex-end; }
  .field { display: flex; flex-direction: column; gap: 4px; }
  .field label { font-size: 12px; color: #475569; font-weight: 600; }
  input, select, textarea { padding: 7px 10px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 14px; }
  button { padding: 8px 14px; border-radius: 6px; border: 1px solid #cbd5e1; background: #fff; cursor: pointer; font-size: 13px; font-weight: 600; }
  button.primary { background: #2563eb; color: #fff; border-color: #2563eb; }
  button.danger { background: #dc2626; color: #fff; border-color: #dc2626; }
  table { width: 100%; border-collapse: collapse; margin-top: 8px; }
  th, td { text-align: left; padding: 10px 12px; border-bottom: 1px solid #e2e8f0; font-size: 14px; }
  th { background: #f8fafc; color: #334155; }
  .hidden { display: none; }
  .toast { padding: 10px 14px; border-radius: 6px; margin-bottom: 14px; background: #eff6ff; border: 1px solid #93c5fd; color: #1e3a8a; }
  .toast.error { background: #fef2f2; border-color: #fca5a5; color: #991b1b; }
  .modal-backdrop { position: fixed; inset: 0; background: rgba(15, 23, 42, 0.45); display: flex; align-items: center; justify-content: center; }
  .modal-backdrop.hidden { display: none; }
  .modal { background: #fff; width: 480px; max-width: 92vw; border-radius: 10px; padding: 20px; box-shadow: 0 20px 40px rgba(0,0,0,0.2); }
  .modal h3 { margin-top: 0; }
  .modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 16px; }
</style>
</head>
<body>
<header>
  <div><strong>Meridian Risk Desk</strong> &middot; Risk Management</div>
  <div id="mode-badge" data-testid="mode-badge" class="badge">MODE: read_only</div>
</header>

<nav class="tabs">
  <button class="tab active" data-testid="tab-limits" onclick="switchTab('limits')">Counterparty Limits</button>
  <button class="tab" data-testid="tab-alerts" onclick="switchTab('alerts')">Exposure Alerts</button>
  <button class="tab" data-testid="tab-approvals" onclick="switchTab('approvals')">Approval Queue</button>
</nav>

<main>
  <div id="toast" data-testid="toast-status" class="toast hidden"></div>

  <section id="panel-limits">
    <div class="card">
      <div class="filters">
        <div class="field">
          <label for="filter-counterparty">Counterparty</label>
          <input id="filter-counterparty" data-testid="filter-counterparty" placeholder="Search counterparty..." />
        </div>
        <div class="field">
          <label for="filter-tier">Risk Tier</label>
          <select id="filter-tier" data-testid="filter-tier">
            <option value="">All Tiers</option>
            <option value="Tier-1">Tier-1</option>
            <option value="Tier-2">Tier-2</option>
          </select>
        </div>
        <div class="field">
          <label for="filter-status">Status</label>
          <select id="filter-status" data-testid="filter-status">
            <option value="">All Statuses</option>
            <option value="Active">Active</option>
            <option value="Suspended">Suspended</option>
          </select>
        </div>
        <button class="primary" data-testid="btn-query" onclick="loadLimits()">Query</button>
        <button data-testid="btn-reset" onclick="resetFilters()">Reset</button>
        <button class="primary" style="margin-left:auto" aria-haspopup="dialog" data-testid="btn-new-limit" onclick="openCreateModal()">+ New Limit</button>
      </div>
    </div>

    <div class="card">
      <table data-testid="limits-table">
        <thead>
          <tr>
            <th>ID</th><th>Counterparty</th><th>Tier</th><th>Status</th><th>Credit Limit (USD)</th><th>Utilized (USD)</th><th>Expiry</th><th>Actions</th>
          </tr>
        </thead>
        <tbody id="limits-tbody"></tbody>
      </table>
    </div>
  </section>

  <section id="panel-alerts" class="hidden">
    <div class="card">
      <table data-testid="alerts-table">
        <thead><tr><th>Alert ID</th><th>Counterparty</th><th>Severity</th><th>Metric</th><th>State</th></tr></thead>
        <tbody id="alerts-tbody"></tbody>
      </table>
    </div>
  </section>

  <section id="panel-approvals" class="hidden">
    <div class="card">
      <table data-testid="approvals-table">
        <thead><tr><th>Approval ID</th><th>Counterparty</th><th>Requested Limit (USD)</th><th>Requested By</th><th>Status</th><th>Action</th></tr></thead>
        <tbody id="approvals-tbody"></tbody>
      </table>
    </div>
  </section>
</main>

<div id="backdrop-detail" class="modal-backdrop hidden">
  <div class="modal" data-testid="modal-detail">
    <h3>Counterparty Limit Detail</h3>
    <div id="detail-body"></div>
    <div class="modal-actions">
      <button data-testid="btn-close-detail" onclick="closeModals()">Close</button>
    </div>
  </div>
</div>

<div id="backdrop-create" class="modal-backdrop hidden">
  <div class="modal" data-testid="modal-create">
    <h3>New Counterparty Limit</h3>
    <div class="field"><label>Counterparty Name *</label><input id="create-counterparty" data-testid="input-create-counterparty" /></div>
    <div class="field"><label>Risk Tier *</label>
      <select id="create-tier" data-testid="input-create-tier"><option value="Tier-1">Tier-1</option><option value="Tier-2">Tier-2</option></select>
    </div>
    <div class="field"><label>Credit Limit (USD) *</label><input id="create-limit" type="number" data-testid="input-create-limit" /></div>
    <div class="field"><label>Expiry Date *</label><input id="create-expiry" type="date" value="2027-12-31" data-testid="input-create-expiry" /></div>
    <div class="field"><label>Notes</label><textarea id="create-notes" data-testid="input-create-notes"></textarea></div>
    <div class="modal-actions">
      <button data-testid="btn-cancel-create" onclick="closeModals()">Cancel</button>
      <button class="primary" data-testid="btn-submit-create" onclick="submitCreate()">Submit</button>
    </div>
  </div>
</div>

<div id="backdrop-edit" class="modal-backdrop hidden">
  <div class="modal" data-testid="modal-edit">
    <h3>Edit Counterparty Limit</h3>
    <input type="hidden" id="edit-id" />
    <div class="field"><label>Counterparty Name (Locked)</label><input id="edit-counterparty" data-testid="input-edit-counterparty" disabled /></div>
    <div class="field"><label>Risk Tier *</label>
      <select id="edit-tier" data-testid="input-edit-tier"><option value="Tier-1">Tier-1</option><option value="Tier-2">Tier-2</option></select>
    </div>
    <div class="field"><label>Credit Limit (USD) *</label><input id="edit-limit" type="number" data-testid="input-edit-limit" /></div>
    <div class="field"><label>Revision Reason *</label><input id="edit-reason" data-testid="input-edit-reason" placeholder="Required audit justification" /></div>
    <div class="modal-actions">
      <button data-testid="btn-cancel-edit" onclick="closeModals()">Cancel</button>
      <button class="primary" data-testid="btn-submit-edit" onclick="submitEdit()">Save Revision</button>
    </div>
  </div>
</div>

<script>
const params = new URLSearchParams(window.location.search);
const DEFAULT_MODE = "__DEFAULT_MODE__";
const activeMode = params.get("mode") || DEFAULT_MODE;
const modeBadge = document.getElementById("mode-badge");
modeBadge.textContent = "MODE: " + activeMode;
if (activeMode === "controlled_write") modeBadge.classList.add("write");

let cachedLimits = [];

function showToast(msg, isError = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.className = "toast" + (isError ? " error" : "");
}

function closeModals() {
  for (const id of ["backdrop-detail", "backdrop-create", "backdrop-edit"]) {
    document.getElementById(id).classList.add("hidden");
  }
}

function switchTab(tab) {
  for (const name of ["limits", "alerts", "approvals"]) {
    document.getElementById("panel-" + name).classList.toggle("hidden", name !== tab);
    document.querySelector(`[data-testid="tab-${name}"]`).classList.toggle("active", name === tab);
  }
  if (tab === "alerts") loadAlerts();
  if (tab === "approvals") loadApprovals();
}

async function apiFetch(url, options = {}) {
  const headers = Object.assign({"Content-Type": "application/json", "X-Demo-Mode": activeMode}, options.headers || {});
  const resp = await fetch(url, Object.assign({}, options, {headers}));
  const body = await resp.json();
  if (!resp.ok) throw new Error(body.error || ("HTTP " + resp.status));
  return body;
}

async function loadLimits() {
  const q = new URLSearchParams({
    counterparty: document.getElementById("filter-counterparty").value.trim(),
    risk_tier: document.getElementById("filter-tier").value,
    status: document.getElementById("filter-status").value,
  });
  const data = await apiFetch("/api/limits?" + q.toString());
  cachedLimits = data.items;
  const tbody = document.getElementById("limits-tbody");
  tbody.replaceChildren(...cachedLimits.map(row => {
    const tr = dataRow([row.id, row.counterparty, row.risk_tier, row.status,
      row.credit_limit_usd.toLocaleString(), row.utilized_usd.toLocaleString(), row.expiry_date]);
    tr.dataset.limitId = row.id;
    const actions = tr.insertCell();
    actionButton(actions, "View Detail", "btn-detail-" + row.id, () => openDetail(row.id));
    actionButton(actions, "Edit", "btn-edit-" + row.id, () => openEdit(row.id));
    actionButton(actions, "Delete", "btn-delete-" + row.id, () => deleteLimit(row.id), "danger");
    return tr;
  }));
}

function dataRow(values) {
  const tr = document.createElement("tr");
  for (const value of values) tr.insertCell().textContent = value;
  return tr;
}

function actionButton(cell, label, testId, handler, className = "") {
  const button = document.createElement("button");
  button.textContent = label;
  button.className = className;
  button.dataset.testid = testId;
  button.addEventListener("click", handler);
  cell.append(button);
}

function resetFilters() {
  document.getElementById("filter-counterparty").value = "";
  document.getElementById("filter-tier").value = "";
  document.getElementById("filter-status").value = "";
  loadLimits();
}

function openDetail(id) {
  const row = cachedLimits.find(x => x.id === id);
  if (!row) return;
  const utilPct = row.credit_limit_usd > 0 ? ((row.utilized_usd / row.credit_limit_usd) * 100).toFixed(1) : "0.0";
  const fields = [
    ["ID", row.id], ["Counterparty", row.counterparty], ["Risk Tier", row.risk_tier],
    ["Status", row.status], ["Utilization", utilPct + "% (" + row.utilized_usd.toLocaleString()
      + " / " + row.credit_limit_usd.toLocaleString() + " USD)"],
    ["Expiry Date", row.expiry_date], ["Notes", row.notes],
  ];
  document.getElementById("detail-body").replaceChildren(...fields.map(([label, value]) => {
    const p = document.createElement("p");
    const strong = document.createElement("strong");
    strong.textContent = label + ": ";
    p.append(strong, document.createTextNode(value));
    return p;
  }));
  document.getElementById("backdrop-detail").classList.remove("hidden");
}

function openCreateModal() {
  document.getElementById("create-counterparty").value = "";
  document.getElementById("create-limit").value = "";
  document.getElementById("create-notes").value = "";
  document.getElementById("backdrop-create").classList.remove("hidden");
}

function openEdit(id) {
  const row = cachedLimits.find(x => x.id === id);
  if (!row) return;
  document.getElementById("edit-id").value = row.id;
  document.getElementById("edit-counterparty").value = row.counterparty;
  document.getElementById("edit-tier").value = row.risk_tier;
  document.getElementById("edit-limit").value = row.credit_limit_usd;
  document.getElementById("edit-reason").value = "";
  document.getElementById("backdrop-edit").classList.remove("hidden");
}

async function submitCreate() {
  try {
    const payload = {
      counterparty: document.getElementById("create-counterparty").value.trim(),
      risk_tier: document.getElementById("create-tier").value,
      credit_limit_usd: Number(document.getElementById("create-limit").value),
      expiry_date: document.getElementById("create-expiry").value,
      notes: document.getElementById("create-notes").value.trim(),
    };
    const created = await apiFetch("/api/limits", {method: "POST", body: JSON.stringify(payload)});
    closeModals();
    showToast("Created limit " + created.id + " for " + created.counterparty);
    await loadLimits();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function submitEdit() {
  try {
    const id = document.getElementById("edit-id").value;
    const payload = {
      risk_tier: document.getElementById("edit-tier").value,
      credit_limit_usd: Number(document.getElementById("edit-limit").value),
      revision_reason: document.getElementById("edit-reason").value.trim(),
    };
    const updated = await apiFetch("/api/limits/" + id, {method: "PUT", body: JSON.stringify(payload)});
    closeModals();
    showToast("Updated limit " + updated.id);
    await loadLimits();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function deleteLimit(id) {
  try {
    await apiFetch("/api/limits/" + id, {method: "DELETE"});
    showToast("Deleted limit " + id);
    await loadLimits();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function loadAlerts() {
  const data = await apiFetch("/api/alerts");
  document.getElementById("alerts-tbody").replaceChildren(...data.items.map(a =>
    dataRow([a.alert_id, a.counterparty, a.severity, a.metric, a.state])));
}

async function loadApprovals() {
  const data = await apiFetch("/api/approvals");
  document.getElementById("approvals-tbody").replaceChildren(...data.items.map(a => {
    const tr = dataRow([a.approval_id, a.counterparty, a.requested_limit_usd.toLocaleString(),
      a.requested_by, a.status]);
    actionButton(tr.insertCell(), "Approve", "btn-approve-" + a.approval_id,
      () => approveItem(a.approval_id), "primary");
    return tr;
  }));
}

async function approveItem(id) {
  try {
    const res = await apiFetch("/api/approvals/" + id + "/approve", {method: "POST", body: "{}"});
    showToast("Approval " + res.approval_id + " -> " + res.status);
    await loadApprovals();
  } catch (err) {
    showToast(err.message, true);
  }
}

loadLimits();
</script>
</body>
</html>
"""


class DemoStore:
    """In-memory synthetic risk desk store."""

    def __init__(self, default_mode: str = "read_only") -> None:
        if default_mode not in ("read_only", "controlled_write"):
            raise ValueError(f"Invalid demo mode: {default_mode!r}")
        self.default_mode = default_mode
        self.limits = copy.deepcopy(INITIAL_LIMITS)
        self.alerts = copy.deepcopy(INITIAL_ALERTS)
        self.approvals = copy.deepcopy(INITIAL_APPROVALS)
        self._next_limit_num = 1005


def _make_handler(store: DemoStore) -> type[BaseHTTPRequestHandler]:
    class DemoHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _require_write_mode(self) -> bool:
            header_mode = self.headers.get("X-Demo-Mode")
            effective = header_mode or store.default_mode
            if effective != "controlled_write":
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"error": "Write blocked: server is running in read_only demo mode."},
                )
                return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/":
                html = _HTML_PAGE.replace("__DEFAULT_MODE__", store.default_mode).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if parsed.path == "/api/limits":
                qs = parse_qs(parsed.query)
                cp = qs.get("counterparty", [""])[0].strip().lower()
                tier = qs.get("risk_tier", [""])[0].strip()
                status = qs.get("status", [""])[0].strip()
                items = [
                    row for row in store.limits
                    if (not cp or cp in row["counterparty"].lower())
                    and (not tier or row["risk_tier"] == tier)
                    and (not status or row["status"] == status)
                ]
                self._send_json(HTTPStatus.OK, {"items": items})
                return

            if parsed.path == "/api/alerts":
                self._send_json(HTTPStatus.OK, {"items": store.alerts})
                return

            if parsed.path == "/api/approvals":
                self._send_json(HTTPStatus.OK, {"items": store.approvals})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/limits":
                if not self._require_write_mode():
                    return
                data = self._read_json()
                cp = str(data.get("counterparty", "")).strip()
                limit_val = data.get("credit_limit_usd")
                expiry = str(data.get("expiry_date", "")).strip()
                if not cp or not isinstance(limit_val, (int, float)) or limit_val <= 0 or not expiry:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Missing required limit fields."})
                    return
                new_item = {
                    "id": f"LIM-{store._next_limit_num}",
                    "counterparty": cp,
                    "risk_tier": str(data.get("risk_tier") or "Tier-2"),
                    "status": "Active",
                    "credit_limit_usd": int(limit_val),
                    "utilized_usd": 0,
                    "expiry_date": expiry,
                    "notes": str(data.get("notes", "")).strip(),
                    "revision_reason": "Created via controlled_write",
                }
                store._next_limit_num += 1
                store.limits.append(new_item)
                self._send_json(HTTPStatus.CREATED, new_item)
                return

            if parsed.path.startswith("/api/approvals/") and parsed.path.endswith("/approve"):
                if not self._require_write_mode():
                    return
                apr_id = parsed.path.split("/")[3]
                for apr in store.approvals:
                    if apr["approval_id"] == apr_id:
                        apr["status"] = "Approved"
                        self._send_json(HTTPStatus.OK, apr)
                        return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Approval not found"})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_PUT(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/limits/"):
                if not self._require_write_mode():
                    return
                limit_id = parsed.path.split("/")[-1]
                data = self._read_json()
                reason = str(data.get("revision_reason", "")).strip()
                limit_val = data.get("credit_limit_usd")
                if not reason or not isinstance(limit_val, (int, float)) or limit_val <= 0:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "revision_reason and positive credit_limit_usd are required."},
                    )
                    return
                for row in store.limits:
                    if row["id"] == limit_id:
                        row["risk_tier"] = str(data.get("risk_tier") or row["risk_tier"])
                        row["credit_limit_usd"] = int(limit_val)
                        row["revision_reason"] = reason
                        self._send_json(HTTPStatus.OK, row)
                        return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Limit not found"})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path.startswith("/api/limits/"):
                if not self._require_write_mode():
                    return
                limit_id = parsed.path.split("/")[-1]
                for idx, row in enumerate(store.limits):
                    if row["id"] == limit_id:
                        removed = store.limits.pop(idx)
                        self._send_json(HTTPStatus.OK, {"deleted": removed["id"]})
                        return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Limit not found"})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    return DemoHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 0,
    default_mode: str = "read_only",
) -> ThreadingHTTPServer:
    """Create the synthetic dual-path B2B demo HTTP server."""
    store = DemoStore(default_mode=default_mode)
    return ThreadingHTTPServer((host, port), _make_handler(store))


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Meridian Risk Desk synthetic B2B demo.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--mode", choices=["read_only", "controlled_write"], default="read_only")
    args = parser.parse_args()
    server = create_server(host=args.host, port=args.port, default_mode=args.mode)
    print(f"Meridian Risk Desk running at http://{args.host}:{server.server_port} (mode={args.mode})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
