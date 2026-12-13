const $ = id => document.getElementById(id);
const modes = {baseline:"Baseline", workflow:"LLM Workflow", agent:"LLM Agent", auto:"Auto"};
const modelHelp = "LLM Workflow, LLM Agent and Auto need a server-side model. Configure Gemini or another chat provider and restart or redeploy.";
function routeLabel(ticket) {
  if (!ticket.requested_mode) return ticket.mode === "agent" ? "Agent" : "Legacy baseline";
  return (ticket.requested_mode === "auto" && ticket.mode !== "auto" ? "Auto → " : "") + modes[ticket.mode];
}
const labels = {
  investigating: "In progress", waiting_approval: "Needs approval", waiting_customer: "Waiting for reply",
  manual: "Manual review", assigned: "Assigned", linked: "Linked", error: "Failed"
};
const eventNames = {investigated:"Investigation", approve:"Approved", reject:"Rejected",
  assign:"Assigned by reviewer", feedback:"Feedback saved", reply:"Customer replied", retry:"Retried"};
let data = {tickets: [], services: [], queues: []};
let active, timer, requestKey;
const escapeText = text => String(text ?? "").replace(/[&<>"']/g, char =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[char]);
const serviceNames = {Workspace:"Workspace · sign-in & collaboration", Analytics:"Analytics · reports & exports"};
const serviceOptions = choices => choices.map(q =>
  `<option value="${escapeText(q)}">${escapeText(serviceNames[q] || q)}</option>`).join("");
const options = choices => choices.map(q => `<option>${escapeText(q)}</option>`).join("");
const badge = ticket => `<span class="badge ${ticket.status}">${labels[ticket.status]}</span>`;
const date = value => new Date(value).toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});

function notice(message) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => $("toast").hidden = true, 4300);
}

async function api(url, body, key) {
  const headers = {"Content-Type":"application/json"};
  if (key) headers["Idempotency-Key"] = key;
  const response = await fetch(url, body ? {method:"POST", headers, body:JSON.stringify(body)} : {});
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Request failed");
  return result;
}

function renderInbox() {
  const query = $("search").value.toLowerCase();
  const status = $("filter").value;
  const tickets = data.tickets.filter(t => (!status || t.status === status) &&
      (t.subject + " #" + t.id).toLowerCase().includes(query));
  const urgent = t => t.assessment?.priority === "high" && !t.operation;
  tickets.sort((a,b) => Number(urgent(b)) - Number(urgent(a)));
  $("total").textContent = tickets.length;
  $("inbox").innerHTML = tickets.map(t => `
    <button class="item ${active === t.id ? 'selected' : ''}" data-id="${escapeText(t.id)}">
      <div class="row"><small>#${escapeText(t.id.slice(0,12))}</small>${badge(t)}</div>
      <strong>${escapeText(t.subject)}</strong>
      <small>${urgent(t) ? "High priority · " : ""}${escapeText(t.service || "Service unknown")} · ${escapeText(t.language.toUpperCase())}</small>
    </button>`).join("") || '<p class="empty">No matching tickets</p>';
}

function evidence(ticket) {
  return ticket.trace.map(entry => {
    const r = entry.result;
    if (entry.tool === "query_prometheus") {
      const reading = r.status === "ok" ? r.open_tickets + " open tickets · " + date(r.timestamp * 1000)
        : "No verified reading · " + r.status;
      return `<div class="log"><strong>Grafana MCP · ${escapeText(r.service)}</strong><p>${escapeText(reading)}</p></div>`;
    }
    if (r.status === "unavailable") return '<div class="log">Lookup failed · ' + escapeText(entry.tool) + '</div>';
    if (entry.tool === "count_related_reports") {
      return `<div class="log"><strong>${escapeText(r.code)} · ${r.count} other reports in 24h</strong>
        <p>Same product and exact code. This count alone cannot confirm an outage.</p></div>`;
    }
    if (entry.tool === "match_incident_code") {
      const match = r.incident ? r.incident.id + " · " + r.incident.error_code : "No unique verified match";
      return `<div class="log"><strong>Incident code</strong><p>${escapeText(match)}</p></div>`;
    }
    if (r.by_topic) return Object.entries(r.by_topic).map(([topic,row]) =>
      `<div class="log"><strong>Incident register · ${escapeText(topic)}</strong>
       <p>${escapeText(row.incident?.summary || row.count + " active matches")}</p></div>`).join("");
    if (entry.tool === "find_active_incidents") {
      const incident = r.incident;
      const text = incident ? [incident.id, incident.summary, incident.state].join(" · ") : r.count > 1 ? "Multiple candidates" : "No matching incident in register";
      return `<div class="log"><strong>Incident register · ${escapeText(r.service)}</strong><p>${escapeText(text)}</p></div>`;
    }
    if (!r.hits) return '<div class="log">Legacy evidence · ' + escapeText(r.id) + '</div>';
    if (!r.hits.length) return '<div class="log">No matching approved guide</div>';
    return r.hits.map(hit => `<div class="log"><strong>Knowledge base · ${escapeText(hit.id)}</strong>
      <p>${escapeText(hit.title)}</p><p>${escapeText(hit.steps.join(" · "))}</p>
      <small>Revision ${hit.revision} · ${escapeText(hit.method || "BM25")} ${hit.score}</small></div>`).join("");
  }).join("");
}

function renderDetail() {
  const ticket = data.tickets.find(t => t.id === active);
  if (!ticket) {
    $("detail").innerHTML = '<div class="card"><h2>Investigate a support request</h2><p>Create a ticket or select one from the inbox. Check evidence before approving an assignment or incident link.</p><a class="nav-link" href="/demo/compare">Explore recorded cases →</a></div>';
    return;
  }
  const done = Boolean(ticket.operation);
  const target = ticket.operation || ticket.proposal;
  const assessment = ticket.assessment;
  let title = {investigating:"Refresh for results. Recovery available after three minutes.",waiting_customer:"Customer clarification",manual:"Select a support team",error:"Investigation failed"}[ticket.status];
  if (target) {
    const link = target.action === "link_incident";
    title = (done ? (link ? "Linked to " : "Assigned to ") : (link ? "Link to " : "Assign to ")) + target.target;
  }
  const actions = {
    investigating:[["retry","Recover investigation"], ["edit","Reassign"]],
    waiting_approval:[["approve", "Approve & apply"], ["reject", "Reject"], ["edit","Reassign"], ["retry","Recheck"]],
    waiting_customer:[["reply","Submit customer reply"], ["edit","Reassign"]],
    manual:[["assign","Assign ticket"]], error:[["retry","Retry"],["edit","Reassign"]],
    assigned:[["feedback","Save feedback"]], linked:[["feedback","Save feedback"]]
  };
  const button = ([key,text], index) => `<button data-action="${key}" class="${index===0?'primary':''}">${text}</button>`;
  const service = ticket.status === "waiting_customer" ? `<label>Customer reply · affected service
    <select id="service"><option value="">Choose service</option>${serviceOptions(data.services)}</select></label>
    <label>Customer message (optional, shared with the selected model)
      <textarea id="customer-message" maxlength="2000" rows="2"></textarea></label>` : "";
  const manual = ticket.status === "manual";
  const assign = `<label>Receiving team<select id="queue"><option value="">Choose team</option>${options(data.queues)}</select></label>`;
  $("detail").innerHTML = `
    <article>
      <div class="row"><span class="muted">Ticket #${escapeText(ticket.id.slice(0,12))} · ${date(ticket.created_at)}</span>${badge(ticket)}</div>
      <h2>${escapeText(ticket.subject)}</h2>
      <div class="meta">${[routeLabel(ticket), ticket.service || "Service unknown", ticket.language.toUpperCase(), assessment.queue, assessment.priority, assessment.type].filter(Boolean).map(escapeText).join("　·　")}</div>
      ${/\b(csv|excel|xlsx)\b/i.test(ticket.subject + " " + ticket.body) ?
        `<a class="nav-link" href="/repair?ticket=${encodeURIComponent(ticket.id)}">Resolve with a verified Excel file →</a>` : ""}
      ${ticket.route_reason ? `<p class="muted">${escapeText(ticket.route_reason)} · ${ticket.model_calls.length} LLM calls</p>` : ""}
      <p class="message">${escapeText(ticket.body)}</p>
    </article>
    <div class="card proposal">
      <div class="kicker">${done ? "Verified write" : "Next step"}</div>
      <h3>${escapeText(title)}</h3>
      <p>${escapeText(done ? ticket.operation.note : ticket.reason)}</p>
      ${!done && ticket.proposal && ticket.review_warning ? `<p class="warning">${escapeText(ticket.review_warning)}</p>` : ""}
      ${ticket.customer_message ? `<p><strong>Customer update</strong> ${escapeText(ticket.customer_message)}</p>` : ""}
      ${assessment.reason ? `<p class="muted">Classification · ${escapeText(assessment.reason)}</p>` : ""}
      ${evidence(ticket)}
      ${ticket.attempted.length ? '<p class="muted">Already tried · ' + escapeText(ticket.attempted.join(", ")) + '</p>' : ''}
      ${service}
      ${manual ? assign : ''}
      ${done ? `<label>Outcome<select id="outcome"><option value="">Unrated</option>
        <option value="confirmed">Correct</option><option value="wrong_team">Wrong team</option>
        <option value="wrong_incident">Wrong incident</option><option value="missing_evidence">Missing evidence</option>
        <option value="other">Other</option></select></label>` : ""}
      <label>${done ? 'Reviewer feedback' : 'Internal review note'}
        <textarea id="note" rows="2" maxlength="1000" placeholder="${done ? 'Record how the decision worked out' : 'Add context. Required for rejection or manual assignment.'}">${escapeText(ticket.feedback)}</textarea>
      </label>
      <div class="buttons">${actions[ticket.status].map(button).join("")}</div>
      ${!done && !manual ? `<div id="assign" hidden>${assign}<div class="buttons">${button(["assign","Confirm reassignment"],0)}</div></div>` : ""}
    </div>
    <div class="card">
      <details open>
        <summary>Compare modes on this ticket</summary>
        <p class="muted">Read-only runs use current evidence. Model-backed modes may send ticket text to the configured endpoint and incur costs. Results clear when you leave this ticket.</p>
        ${data.agent_available ? "" : `<p class="muted">${modelHelp}</p>`}
        <div class="buttons">${Object.entries(modes).map(([key,label]) =>
          `<button data-preview="${key}" ${key !== "baseline" && !data.agent_available ? "disabled" : ""}>${label}</button>`).join("")}</div>
        <button id="compare-all" data-preview="all" ${!data.agent_available ? "disabled" : ""}>Compare all four · uses model quota</button>
        <div id="comparisons" aria-live="polite"></div>
      </details>
    </div>
    <div class="card">
      <div class="row"><h3>Activity</h3><span class="muted">Version ${ticket.version}</span></div>
      ${[...ticket.events].reverse().map(e => `<div class="log">
          <div class="row"><strong>${eventNames[e.action]}</strong><time>${date(e.at)}</time></div>
          <p>${escapeText([e.service, e.customer_message, e.target, e.outcome, e.note].filter(Boolean).join(" · "))}</p>
          ${e.review_warning ? `<p class="warning">${escapeText(e.review_warning)}</p>` : ""}
          ${e.route_reason ? `<p class="muted">${escapeText(routeLabel(e))} · ${escapeText(e.route_reason)} · ${e.model_calls.length} LLM calls</p>` : ""}
          ${e.trace ? `<small>${e.trace.length} tool calls · ${e.latency_ms} ms</small>` : ""}
        </div>`).join("")}
    </div>`;
  if ($("outcome")) $("outcome").value = ticket.outcome || "";
  if ($("queue")) $("queue").value = assessment.queue || "";
  $("detail").onclick = async event => {
    const mode = event.target.dataset.preview;
    if (mode) {
      if (mode === "all") {
        const panel = $("comparisons");
        event.target.disabled = true;
        panel.replaceChildren();
        try {
          for (const key of Object.keys(modes)) {
            if ($("comparisons") !== panel) break;
            await previewMode(key, panel);
          }
        } finally {
          event.target.disabled = false;
        }
        return;
      }
      event.target.disabled = true;
      try {
        await previewMode(mode, $("comparisons"));
      } finally {
        event.target.disabled = false;
      }
      return;
    }
    async function previewMode(mode, panel) {
      const row = document.createElement("div");
      row.className = "log";
      row.textContent = modes[mode] + " · running…";
      panel.append(row);
      try {
        const result = await api("/api/tickets/" + ticket.id + "/preview", {mode, version:ticket.version});
        const tools = result.trace.map(entry => entry.tool).join(" → ");
        row.textContent = [routeLabel(result), labels[result.status], result.proposal?.target || result.assessment.queue,
          result.model_calls.length + " LLM calls", result.latency_ms + " ms", tools, result.review_warning, result.note].filter(Boolean).join(" · ");
      } catch (error) {
        row.textContent = modes[mode] + " · " + error.message;
      }
    }
    const action = event.target.dataset.action;
    if (!action) return;
    if (action === "edit") {
      $("assign").hidden = !$("assign").hidden;
      if (!$("assign").hidden) $("queue").focus();
      return;
    }
    const body = {action, version:ticket.version, note:$("note").value};
    if (action === "reply") {
      body.service = $("service").value;
      body.customer_message = $("customer-message")?.value || "";
    }
    if (action === "feedback") body.outcome = $("outcome")?.value || null;
    if (action === "assign") body.queue = $("queue").value;
    const buttons = $("detail").querySelectorAll("button[data-action]");
    buttons.forEach(b => b.disabled = true);
    try {
      const result = await api("/api/tickets/" + ticket.id + "/review", body);
      data.tickets = data.tickets.map(t => t.id === result.id ? result : t);
      renderInbox();
      renderDetail();
      notice(eventNames[action]);
    } catch (error) {
      notice(error.message);
    } finally {
      buttons.forEach(b => b.disabled = false);
    }
  };
}

async function refresh() {
  try {
    data = await api("/api/tickets");
    $("mode").textContent = data.agent_available ? "Four modes available" : data.mode;
    $("auto-choice").disabled = $("workflow-choice").disabled = !data.agent_available;
    $("agent-choice").disabled = !data.agent_available;
    $("model-help").textContent = data.agent_available ? "" : modelHelp;
    $("model-help").hidden = data.agent_available;
    active = active || data.tickets[0]?.id;
    $("new-service").innerHTML = '<option value="">Unknown · ask if needed</option>' + serviceOptions(data.services);
    renderInbox();
    renderDetail();
  } catch (error) {
    notice(error.message);
  }
}

$("filter").innerHTML = '<option value="">All statuses</option>' + Object.entries(labels)
  .map(([key,label]) => `<option value="${key}">${label}</option>`).join("");
$("refresh").onclick = refresh;
$("filter").onchange = renderInbox;
$("search").oninput = renderInbox;
$("inbox").onclick = event => {
  const item = event.target.closest("button");
  if (!item) return;
  active = item.dataset.id;
  renderInbox();
  renderDetail();
};
$("new-mode").onchange = () => {
  const help = {
    baseline:"No LLM calls. Uses the configured rules or traditional classifier.",
    workflow:"One model classification per investigation. Tools follow a fixed playbook.",
    agent:"The model classifies and chooses tools. It sees ticket text and evidence.",
    auto:"Simple requests stay local. Complex cases may send ticket text and evidence to the model."
  };
  $("mode-help").textContent = help[$("new-mode").value] + " A reviewer confirms all writes.";
};
$("new").onclick = () => {
  $("new-mode").value = data.agent_available ? "auto" : "baseline";
  $("new-mode").onchange();
  requestKey = crypto.randomUUID();
  $("form-error").textContent = "";
  $("create").showModal();
};
$("close").onclick = () => $("create").close();
$("create-form").onsubmit = async event => {
  event.preventDefault();
  event.submitter.disabled = true;
  try {
    const ticket = await api("/api/tickets", Object.fromEntries(new FormData(event.target)), requestKey);
    active = ticket.id;
    $("search").value = $("filter").value = "";
    $("create").close();
    event.target.reset();
    await refresh();
  } catch (error) {
    $("form-error").textContent = error.message;
  } finally {
    event.submitter.disabled = false;
  }
};
refresh();
