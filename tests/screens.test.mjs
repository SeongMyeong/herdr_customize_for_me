import assert from "node:assert/strict";
import { test } from "node:test";
import { register } from "node:module";
import { state } from "./herdr-host.mjs";

const host = new URL("./herdr-host.mjs",import.meta.url).href;
const loader = 'export function resolve(id,ctx,next){ if (["gpui-base","gpui-kit","herdr"].includes(id)) return {url:'+ JSON.stringify(host) +',shortCircuit:true}; return next(id,ctx); }';
register("data:text/javascript," + encodeURIComponent(loader));
const {default: Browser} = await import("../mods/agent-browser/main.js");
const key = "agent-browser.providers.v1";
const jobs = [];
const cx = {timer:{every(){},after(){}}, notify(){}, spawn(fn){jobs.push(fn(cx));}};
function view(mode={}) { state.props = mode; const v = new Browser(); v.init(mode,cx); return v; }
function elements(el) { return typeof el === "object" && el ? [el,...el.items.flatMap(elements)] : []; }
function click(screen, id) {
  const b = elements(screen.render()).find(el => el.identifier === id);
  assert.ok(b, "button " + id); b.click({}, cx);
}
function texts(el) { return typeof el === "string" ? [el] : el.items.flatMap(texts); }

test("register a custom AI, launch into the chosen Space, view its children and record",async () => {
  state.spaces = [{id:"s1",name:"One",tabs:[]},{id:"s2",name:"Two",tabs:[]}];
  const form = view({mode:"edit"});
  form.form.name.set("Local AI");
  form.form.command.set('agent --label "a b"');
  form.form.path.set("/opt/my-adapter");
  click(form,"adapter-external"); click(form,"save");
  const added = state.shared[key][1];
  const chooser = view({mode:"launch",spaceId:"s2"});
  click(chooser,"launch-" + added.id);
  const [action,args] = state.calls.at(-1);
  assert.equal(action,"tab.new"); assert.equal(args.space,"s2");
  assert.deepEqual(JSON.parse(args.argv.at(-1)),["agent","--label","a b"]);
  state.agents = [{address:"t1",space:"s2",app:"agent"}];
  state.terminals = [{address:"t1",state:"live",labels:{"agent-browser.profile":added.id,
    "agent-browser.session":JSON.stringify(["external","","root"])}},
    {address:"t2",parent:"t1",state:"live"}];
  state.data = {nodes:[{id:"child",parent:"root",title:"Reviewer",task:"Run tests",status:"working"},{id:"second",parent:"root",title:"Fixer",activity:"Updating tests",status:"working"}],detail:["Testing widgets"]};
  const screen = view();
  screen.poll(cx); await Promise.all(jobs.splice(0));
  assert.ok(texts(screen.render()).includes("Run tests"));
  assert.ok(texts(screen.render()).includes("Updating tests"));
  click(screen,"t:t2"); assert.equal(state.calls.at(-1)[0],"terminal.peek");
  const child = elements(screen.render()).find(el => el.identifier?.endsWith("/child")); child.click({},cx);
  const detail = view(state.calls.at(-1)[1].props); detail.poll(cx); await Promise.all(jobs.splice(0));
  assert.ok(texts(detail.render()).includes("Testing widgets"));
  state.terminals[0].labels["agent-browser.session"] = JSON.stringify(["external","","another"]);
  assert.ok(texts(detail.render()).some(s => s.includes("연결이 변경")));
  const manager = view({mode:"profiles"}); click(manager,"toggle-" + added.id);
  assert.equal(state.shared[key][1].enabled,false);
});

test("pinning an open Space keeps its tree at the top across renames and view reloads", () => {
  state.shared = {}; state.calls = [];
  state.spaces = [{id:"s1",name:"Same"}, {id:"s2",name:"Same"}, {id:"s3",name:"Other"}];
  state.terminals = [{address:"t7",state:"live",name:"Review"}];
  state.agents = [{address:"t7",space:"s2"}];
  let screen = view();
  const ids = () => elements(screen.render()).map(el=>el.identifier).filter(Boolean);
  const spacesInOrder = () => ids().filter(id=>id.startsWith("s:"));
  click(screen,"pin-s:s2");
  assert.deepEqual(spacesInOrder(),["s:s2","s:s1","s:s3"]);
  const pins = elements(screen.render()).find(el=>el.identifier==="pinned-spaces");
  assert.ok(texts(pins).includes("Review"));
  assert.deepEqual(state.calls, []);
  state.spaces[1].name = "Renamed";
  screen = view();
  assert.equal(spacesInOrder()[0],"s:s2");
  click(screen,"fold-other-spaces");
  assert.deepEqual(spacesInOrder(),["s:s2"]);
  click(screen,"pin-s:s2");
  assert.deepEqual(spacesInOrder(),["s:s1","s:s2","s:s3"]);
  click(screen,"pin-s:s2");
  state.spaces = state.spaces.filter(s=>s.id!=="s2");
  assert.deepEqual(spacesInOrder(),["s:s1","s:s3"]);
  assert.ok(!texts(screen.render()).includes("즐겨찾기"));
});

test("a reported input request wins over an unread completion, including for a folded root",async () => {
  state.shared = {}; state.calls = [];
  state.spaces = [{id:"s", name:"Project"}];
  state.agents = [{address:"t",space:"s",app:"codex",status:"done"}];
  state.terminals = [{address:"t",state:"live",status:"blocked",
    labels:{"agent-browser.session":JSON.stringify(["codex","","session"])}}];
  const screen = view();
  assert.ok(texts(screen.render()).includes("요청중"));
  state.terminals[0].status = "idle";
  assert.ok(texts(screen.render()).includes("완료"));
  click(screen,"fold-t:t");
  state.data = {nodes:[],detail:[],rootStatus:"blocked"};
  screen.poll(cx); await Promise.all(jobs.splice(0));
  assert.ok(texts(screen.render()).includes("요청중"));
  state.agents[0].status = "working";
  assert.ok(texts(screen.render()).includes("작업 중"));
  state.agents[0].status = "done";
  state.data = {nodes:[],detail:[]};
  screen.poll(cx); await Promise.all(jobs.splice(0));
  assert.ok(texts(screen.render()).includes("완료"));
});

test("the process dialog queries only the selected local agent and confirms a specific PID", async t => {
  state.shared = {}; state.calls = [];
  state.spaces = [{id:"local", name:"Project"}, {id:"ssh/remote", name:"Remote", machine:"ssh"}];
  state.agents = [{address:"t3", space:"local", app:"codex"}, {address:"ssh/t4", space:"ssh/remote", app:"codex"}];
  state.terminals = [{address:"t3", state:"live"}, {address:"ssh/t4", state:"live"},
    {address:"t5", state:"live", labels:{"herdr.space":"local"}, program:{shell:true}}];
  let jobsForAgent = [{pid:70, command:"node vite", identity:"vite-instance"}];
  state.exec = (_cmd, args) => {
    if (args[1] === "process-list") {
      assert.deepEqual(args.slice(2), ["t3", "codex"]);
      return {code:0, stdout:JSON.stringify({machine:"local-mac", processes:jobsForAgent})};
    }
    assert.deepEqual(args.slice(1), ["process-stop", "t3", "codex", "70", "vite-instance", "kill"]);
    jobsForAgent = [];
    return {code:0, stdout:""};
  };
  t.after(() => { delete state.exec; });
  const screen = view();
  const ids = elements(screen.render()).map(el => el.identifier);
  assert.ok(ids.includes("processes-t:t3"));
  assert.ok(!ids.includes("processes-t:ssh/t4"));
  assert.ok(!ids.includes("processes-t:t5"));
  assert.equal(state.calls.length, 0);
  click(screen,"processes-t:t3");
  const dialog = view(state.calls.at(-1)[1].props);
  dialog.poll(cx); await Promise.all(jobs.splice(0));
  assert.ok(texts(dialog.render()).includes("node vite"));
  click(dialog,"force-70");
  assert.ok(texts(dialog.render()).some(label => label.includes("PID 70")));
  assert.ok(!state.calls.some(([,args]) => args?.[1] === "process-stop"));
  click(dialog,"confirm-process-stop"); await Promise.all(jobs.splice(0));
  assert.ok(!texts(dialog.render()).includes("node vite"));
});
