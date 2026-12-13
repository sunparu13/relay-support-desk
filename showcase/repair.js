const $ = id => document.getElementById(id);
const labels = {finance:"Finance · by region",audit:"Audit · preserve text",sales:"Sales · by channel"};
const live = location.pathname === "/repair";
const node = (tag,text) => {
  const item = document.createElement(tag);
  item.textContent = text;
  return item;
};

function download(id, blob) {
  if ($(id).href) URL.revokeObjectURL($(id).href);
  $(id).href = URL.createObjectURL(blob);
}

function show(source, request, result, title) {
  $("notice").textContent = "";
  $("subject").textContent = title;
  $("message").textContent = request;
  $("original").textContent = source.split("\n").slice(0,5).join("\n");
  download("raw",new Blob([source],{type:"text/csv;charset=utf-8"}));
  const bytes = Uint8Array.from(atob(result.xlsx), c => c.charCodeAt(0));
  download("download",new Blob([bytes],{type:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}));
  const numbers = Object.keys(result.decimals);
  const summary = Boolean(result.group);
  $("title").textContent = summary ? result.measure + " by " + result.group : numbers.length ? "Numeric columns ready" : "Original text preserved";
  $("checks").textContent = result.rows + " rows · " + result.columns.length + " columns · " +
    (numbers.length ? "Numeric: " + numbers.join(", ") + ". Other fields kept as text." : "All cells kept as text.") +
    (summary ? " Source records included." : " First four records shown.");
  const table = document.createElement("table");
  const rows = summary ? [[result.group,result.measure], ...Object.entries(result.totals).slice(0,6)] :
    [result.columns, ...result.sample];
  rows.forEach((row,index) => {
    const line = document.createElement("tr");
    row.forEach(value => line.append(node(index ? "td" : "th",value)));
    table.append(line);
  });
  $("preview").replaceChildren(table);
  if (summary && Object.keys(result.totals).length > 6) $("preview").append(node("p","First six groups shown."));
  const steps = $("steps");
  steps.replaceChildren(node("p",result.calls.length + " model calls · " + (result.calls[0]?.model || "configured provider")));
  for (const {action,result:observation} of result.history) {
    if (observation.error) {
      steps.append(node("p",observation.error));
    } else if (action.tool === "inspect") {
      const zeros = observation.columns.filter(c=>c.leading_zeros).map(c=>c.header);
      steps.append(node("p","Parsed using " + action.separator + " delimiters." +
        (zeros.length ? " Leading zeros found in " + zeros.join(", ") + "." : "")));
    } else if (action.tool === "learn" && observation.url.startsWith("https://learn.microsoft.com/")) {
      const link = node("a","Microsoft Learn MCP · " + observation.title + " ↗");
      link.href = observation.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      steps.append(link);
    }
  }
  steps.append(node("p","Reopened the workbook and compared every cell against the conversion plan. This checks file integrity. Confirm that the plan matches the request."));
  $("result").hidden = false;
}

async function start() {
  const data = await (await fetch("/demo/repair.json")).json();
  if (!live) {
    $("examples").hidden = false;
    for (const [name, result] of Object.entries(data.cases)) {
      const button = node("button",labels[name]);
      button.onclick = () => {
        for (const choice of $("choices").children) choice.setAttribute("aria-pressed",choice===button);
        show(data.source,result.request,result,labels[name]);
      };
      $("choices").append(button);
    }
    $("choices").firstElementChild.click();
    return;
  }
  $("status").textContent = "EXPORT SUPPORT / LIVE";
  $("lead").textContent = "Describe what you need, attach a CSV, then check and download the result.";
  $("live").textContent = "View examples";
  $("live").href = "/demo";
  $("form").hidden = false;
  $("form").oninput = () => { $("result").hidden = true; };
  $("sample").onclick = () => {
    $("task").value = data.cases.finance.request;
    $("source").value = data.source;
    $("input").open = true;
    $("file").value = "";
    $("result").hidden = true;
  };
  $("file").onchange = async () => {
    $("source").value = "";
    const file = $("file").files[0];
    if (!file) return;
    if (file.size > 300000) {
      $("notice").textContent = "Choose a file up to 300 KB.";
      return;
    }
    $("source").value = await file.text();
    $("input").open = true;
  };
  $("form").onsubmit = async event => {
    event.preventDefault();
    const csv = $("source").value, request = $("task").value;
    $("result").hidden = true;
    $("notice").textContent = "Investigating the file and checking the workbook…";
    const controls = [...$("form").elements];
    controls.forEach(c=>c.disabled=true);
    try {
      const response = await fetch("/api/repair",{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({csv,request})});
      const result = await response.json();
      if (!response.ok || result.question) {
        $("notice").textContent = result.question || result.error || "Could not build the workbook.";
        return;
      }
      show(csv,request,result,"Your export");
      $("result").scrollIntoView({block:"start"});
    } catch {
      $("notice").textContent = "No verified result. Check your connection and try again.";
    } finally {
      controls.forEach(c=>c.disabled=false);
    }
  };
  const id = new URLSearchParams(location.search).get("ticket");
  if (id) {
    const desk = await (await fetch("/api/tickets",{cache:"no-store"})).json();
    const ticket = desk.tickets.find(t=>t.id===id);
    if (ticket) $("task").value = [ticket.subject,ticket.body,ticket.customer_message].filter(Boolean).join("\n").slice(0,2000);
  }
}
start().catch(()=>{ $("notice").textContent = "Cannot load the case. Refresh and retry."; });
