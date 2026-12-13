const $ = id => document.getElementById(id);
function node(tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  return element;
}
async function read(path) {
  const response = await fetch("/api/monitor" + path, {cache:"no-store"});
  if (!response.ok) throw new Error("Cannot read measurements · HTTP " + response.status);
  return response.json();
}
function bars(id, values) {
  const total = Object.values(values).reduce((a,b) => a+b, 0);
  $(id).replaceChildren();
  for (const [label, value] of Object.entries(values)) {
    const row = node("div", "");
    row.className = "log";
    const line = node("div", "");
    line.className = "row";
    line.append(node("span", (label || "Unspecified").replaceAll("_", " ")), node("strong", value));
    const bar = node("progress", "");
    bar.max = total || 1;
    bar.value = value;
    row.append(line, bar);
    $(id).append(row);
  }
}
async function refresh() {
  try {
    const data = await read("");
    $("updated").textContent = "Updated " + new Date().toLocaleTimeString() + " · refreshes every 30 seconds";
    const open = Object.values(data.backlog).reduce((a,b) => a+b, 0);
    const stats = [["Open tickets",open],["Awaiting approval",data.statuses.waiting_approval],
      ["Investigation p95",data.p95_ms == null ? "—" : data.p95_ms + " ms"],
      ["Active incidents",data.active_incidents],["Published guides",data.approved_articles]];
    $("stats").replaceChildren(...stats.map(([label, value]) => {
      const card = node("article", "");
      card.append(node("small", label), node("h2", value));
      if (label === "Investigation p95") card.append(node("small", "Last " + data.samples + " runs"));
      return card;
    }));
    bars("statuses", data.statuses);
    bars("backlog", data.backlog);
    const selected = $("service").value;
    $("service").replaceChildren(...data.services.map(s => Object.assign(node("option", ({Workspace:"Workspace · collaboration", Analytics:"Analytics · reports"})[s] || s), {value:s})));
    if (data.services.includes(selected)) $("service").value = selected;
    $("probe").disabled = !data.grafana_configured;
    $("connection").textContent = data.grafana_configured ? "Configured" : "Not configured";
    $("dashboard").hidden = !/^https?:\/\//i.test(data.dashboard);
    if (!$("dashboard").hidden) $("dashboard").href = data.dashboard;
    $("routes").replaceChildren();
    for (const r of data.routes) {
      const row = node("div", "");
      row.className = "log";
      row.append(node("strong", r.source + " · " + r.requested + " → " + r.actual),
        node("p", r.runs + " runs · " + r.calls + " model calls · " + r.input_tokens + " input tokens · " +
          r.output_tokens + " output tokens · " + r.unmetered + " calls with unknown usage"));
      $("routes").append(row);
    }
    $("calls").replaceChildren();
    if (!data.measurements.length) $("calls").append(node("p", "No investigations recorded yet."));
    for (const item of data.measurements) {
      const line = node("div", "");
      line.className = "row log";
      line.append(node("span", [item.mode,item.component,item.outcome].join(" · ")), node("strong",item.count));
      $("calls").append(line);
    }
  } catch (error) {
    $("updated").textContent = "Data may be stale. " + error.message;
  }
}
$("service").onchange = () => $("reading").textContent = "";
$("probe").onclick = async () => {
  $("probe").disabled = true;
  $("reading").textContent = "Querying Grafana…";
  try {
    const result = await read("/grafana?service=" + encodeURIComponent($("service").value));
    $("reading").textContent = result.service + " · " + (result.status === "ok"
      ? result.open_tickets + " open tickets · " + new Date(result.timestamp * 1000).toLocaleString()
      : "No verified reading · " + result.status);
  } catch (error) {
    $("reading").textContent = error.message;
  } finally {
    $("probe").disabled = false;
  }
};
$("refresh").onclick = refresh;
setInterval(refresh, 30000);
refresh();
