const $ = id => document.getElementById(id);
const modes = {baseline:"Baseline", workflow:"Workflow", agent:"Agent", auto:"Auto"};
const cases = {
  export:["Export · active", "Two open incidents affect Analytics. One closes between investigation and approval."],
  resolved:["Export · resolved", "Same message and prior reports. The export incident is already closed when the ticket arrives."],
  login:["Sign-in · simple", "Workspace handles sign-in and collaboration. One active sign-in incident is on file."],
  invoice:["Billing · German", "Analytics provides reports and exports. The billing team has an approved guide for duplicate charges."]
};
const titles = {find_active_incidents:"Incident register", match_incident_code:"Exact code check",
  count_related_reports:"Related reports", search_approved_kb:"Approved knowledge base"};
const paths = {baseline:"Rules and a fixed investigation sequence.",
  workflow:"One model classification followed by a fixed investigation sequence.",
  agent:"The model selects permitted tools after each observation."};
const node = (tag, text) => {
  const element = document.createElement(tag);
  element.textContent = text;
  return element;
};
const decision = target => ({manual:"Manual review", error:"Run failed", waiting_customer:"Clarify"})[target] || target;
const duration = ms => ms < 1000 ? Math.round(ms) + " ms" : (ms/1000).toFixed(1) + " s";

function observation(entry) {
  const r = entry.result;
  if (r.status === "unavailable") return "Source unavailable";
  if (entry.tool === "count_related_reports") return r.count + " other tickets with " + r.code + " in 24h. Corroboration only.";
  if (entry.tool === "match_incident_code") return r.incident ? r.incident.error_code + " → " + r.incident.id : "No unique active match";
  if (entry.tool === "search_approved_kb") return r.hits.map(hit => hit.id + " · " + hit.title).join(", ") || "No approved match";
  return r.incident ? r.incident.id + " · " + r.incident.summary : r.count + " active incidents";
}

function showRun(mode, run) {
  for (const button of $("runs").children) button.setAttribute("aria-pressed", button.dataset.mode === mode);
  $("path").textContent = mode === "auto" ? "Auto → " + modes[run.path] : modes[mode];
  const metered = run.calls.every(c => Number.isInteger(c.input_tokens) && Number.isInteger(c.output_tokens));
  const tokens = run.calls.reduce((sum,c) => sum + c.input_tokens + c.output_tokens, 0);
  $("route").textContent = (mode === "auto" ? run.route + " " : "") + paths[run.path] +
    (metered ? " " + tokens + " reported tokens." : " Token usage incomplete.");
  $("tools").replaceChildren();
  for (const entry of run.tools) {
    const item = document.createElement("li");
    item.append(node("strong", titles[entry.tool] || entry.tool), node("p", observation(entry)));
    if (entry.reason) item.append(node("p", entry.reason));
    $("tools").append(item);
  }
  $("kind").textContent = run.target.startsWith("INC-") ? "PROPOSED LINK" :
    ["manual","error","waiting_customer"].includes(run.target) ? "NO WRITE" : "PROPOSED ASSIGNMENT";
  $("target").textContent = decision(run.target);
  $("why").textContent = run.reason;
  $("outcome").textContent = run.review;
  $("review").hidden = run.review === "No proposed write";
  $("outcome").hidden = true;
  $("review").onclick = () => {
    $("outcome").hidden = false;
    $("review").hidden = true;
  };
}

function showCase(key, ticket) {
  for (const b of $("cases").children) b.setAttribute("aria-pressed", b.dataset.key === key);
  $("product").textContent = ticket.service.toUpperCase() + "  /  SYNTHETIC TICKET";
  $("subject").textContent = ticket.subject;
  $("message").textContent = ticket.body;
  $("context").textContent = cases[key][1];
  $("runs").replaceChildren();
  for (const [mode, run] of Object.entries(ticket.runs)) {
    const row = document.createElement("button");
    row.className = "grid";
    row.dataset.mode = mode;
    row.append(node("strong", modes[mode]), node("span",decision(run.target)),
      node("span",run.calls.length), node("span",duration(run.ms)));
    row.onclick = () => showRun(mode, run);
    $("runs").append(row);
  }
  const selected = ticket.runs.auto ? "auto" : "baseline";
  showRun(selected, ticket.runs[selected]);
}

async function start() {
  const response = await fetch("/demo/runs.json");
  if (!response.ok) throw new Error();
  const data = await response.json();
  for (const [key, ticket] of Object.entries(data)) {
    const button = node("button",cases[key][0]);
    button.dataset.key = key;
    button.onclick = () => showCase(key, ticket);
    $("cases").append(button);
  }
  const models = new Set();
  for (const [mode,label] of Object.entries(modes)) {
    const recorded = Object.values(data).filter(t => t.runs[mode]);
    const hits = recorded.filter(t => t.expected === t.runs[mode].target).length;
    const calls = recorded.flatMap(t => t.runs[mode].calls);
    calls.forEach(c => {if (c.model) models.add(c.model);});
    const card = document.createElement("div");
    card.append(node("strong",label),node("p",recorded.length ?
      hits + "/" + recorded.length + " expected decisions · " + calls.length + " LLM calls" : "No runs"));
    $("results").append(card);
  }
  $("model").textContent = "Recorded models · " + ([...models].join(", ") || "None") +
    ". Counts exclude approval rechecks. Expected decisions are scenario-specific targets.";
  showCase("export",data.export);
}
start().catch(() => $("subject").textContent = "Recording unavailable. Please reload.");
