// Smoke-test the actual event handlers against an isolated ASGI service.
// The minimal DOM stand-in does not test browser rendering or layout.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const app = spawn(process.env.PYTHON || 'python',['-u','-c',`
import tempfile,sys,json
from starlette.testclient import TestClient
from app import create_app
from ticket_service import TicketService, TicketStore
from scenario_fixtures import seed_examples
with tempfile.TemporaryDirectory() as path:
    s = TicketService(TicketStore(path+'/test.db'))
    seed_examples(s)
    with TestClient(create_app(s)) as client:
        for line in sys.stdin:
            url,options = json.loads(line)
            r=client.request(options.get('method','GET'),url,content=options.get('body'),headers=options.get('headers'))
            print(json.dumps([r.status_code,r.json()]))
`],{stdio:['pipe','pipe','inherit']});
const lines = require('node:readline').createInterface({input:app.stdout})[Symbol.asyncIterator]();
const elements = {};
for(const match of fs.readFileSync('web/index.html','utf8').matchAll(/id="([^"]+)"/g))elements[match[1]]={value:''};
Object.assign(elements.detail, {querySelectorAll:()=>[]});
const context = vm.createContext({document:{getElementById:id=>elements[id]},console,setTimeout,clearTimeout,
  fetch:async (url,options={})=>{
    app.stdin.write(JSON.stringify([url,options])+'\n');
    const [status,data]=JSON.parse((await lines.next()).value);
    return {ok:status===200,json:async()=>data};
  }
});
(async()=>{
 const src=fs.readFileSync('web/app.js','utf8');
 await vm.runInContext(src,context);
 const click=action=>elements.detail.onclick({target:{dataset:{action}}});
 const select=id=>elements.inbox.onclick({target:{closest:()=>({dataset:{id}})}});
 elements.note={value:''};
 assert.match(elements.detail.innerHTML,/Link to INC-482/);
 context.document.createElement=()=>({});
 context.crypto=require('node:crypto').webcrypto;
 elements.create.showModal=()=>{};
 elements.new.onclick();
 assert.equal(elements['new-mode'].value,'baseline');
 let preview;
 elements.comparisons={append:row=>{preview=row}};
 await elements.detail.onclick({target:{dataset:{preview:'baseline'}}});
 assert.match(preview.textContent,/INC-482/);
 assert.match(preview.textContent,/0 LLM calls/);
 await click('approve');
 assert.match(elements.detail.innerHTML,/Linked to INC-482/);
 elements.note.value='Good <script>';
 elements.outcome={value:'confirmed'};
 await click('feedback');
 assert.match(elements.detail.innerHTML,/Good &lt;script&gt;/);
 assert.equal(elements.outcome.value,'confirmed');
 select('11483');
 assert.match(elements.detail.innerHTML,/Bei welchem/);
 elements.service={value:'Analytics'};
 elements['customer-message']={value:'Still broken <script>'};
 await click('reply');
 assert.match(elements.detail.innerHTML,/Still broken &lt;script&gt;/);
 assert.match(elements.detail.innerHTML,/KB-218/);
 elements.note.value='Wrong team';
 await click('reject');
 assert.match(elements.detail.innerHTML,/Select a support team/);
 elements.queue={value:'IT Support'};
 await click('assign');
 assert.match(elements.detail.innerHTML,/Assigned to IT Support/);
 elements.search.value='11483';
 elements.search.oninput();
 assert.equal(elements.total.textContent,1);
 assert.equal(elements["agent-choice"].disabled,true);
 assert.equal(elements["auto-choice"].disabled,true);
 assert.equal(elements["workflow-choice"].disabled,true);
 elements["new-mode"].value="workflow";
 elements["new-mode"].onchange();
 assert.match(elements["mode-help"].textContent,/One model classification/);
 const makeNode=()=>({value:"",children:[],append(...children){this.children.push(...children)},
   replaceChildren(...children){this.children=children}});
 const monitor={};
 for(const match of fs.readFileSync("web/monitor.html","utf8").matchAll(/id="([^"]+)"/g))monitor[match[1]]=makeNode();
 const view=vm.createContext({document:{getElementById:id=>monitor[id],createElement:makeNode},
   fetch:context.fetch,setInterval:()=>{}});
 await vm.runInContext(fs.readFileSync("web/monitor.js","utf8"),view);
 assert.equal(monitor.connection.textContent,"Not configured");
 assert.equal(monitor.probe.disabled,true);
 assert.equal(monitor.stats.children[0].children[1].textContent,3);
 assert.equal(monitor.stats.children[3].children[1].textContent,1);
 assert.ok(monitor.calls.children.length>=3);
 assert.equal(monitor.routes.children.length,2);
 console.log('Passed JS handlers against ASGI test client');
})().catch(err=>{console.error(err);process.exitCode=1}).finally(()=>{app.stdin.end();vm.runInContext("clearTimeout(timer)",context)});
