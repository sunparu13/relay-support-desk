// Exercise the recorded page without credentials, network or live inference.
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const makeNode = () => ({
  children:[], dataset:{}, append(...nodes){this.children.push(...nodes)},
  replaceChildren(){this.children=[]}, setAttribute(key,value){this[key]=value}
});
const elements = {};
for (const match of fs.readFileSync("showcase/index.html","utf8").matchAll(/id="([^"]+)"/g)) elements[match[1]]=makeNode();
const document = {getElementById:id=>elements[id],createElement:makeNode};
const data = JSON.parse(fs.readFileSync("showcase/runs.json","utf8"));
const fetch = async path => {
  assert.equal(path,"/demo/runs.json");
  return {ok:true,json:async()=>data};
};
(async()=>{
  await vm.runInNewContext(fs.readFileSync("showcase/app.js","utf8"),{document,fetch});
  assert.equal(elements.cases.children.length,4);
  assert.equal(elements.results.children.length,4);
  for (const button of elements.cases.children) {
    button.onclick();
    assert.equal(elements.runs.children.length,4);
    for (const row of elements.runs.children) {
      row.onclick();
      assert.equal(row["aria-pressed"],true);
      assert.ok(elements.tools.children.length);
      if (button.dataset.key === "export") {
        elements.review.onclick();
        assert.equal(elements.outcome.hidden,false);
        assert.match(elements.outcome.textContent,/Blocked/);
      }
      if (button.dataset.key === "resolved") assert.equal(elements.target.textContent,"Manual review");
    }
  }
  console.log("Passed recorded playground interactions");
})().catch(error=>{console.error(error);process.exitCode=1});
