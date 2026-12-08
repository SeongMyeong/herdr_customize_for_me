import { test } from "node:test";
import assert from "node:assert/strict";
import { parseCommand, groupSpaces, childRows, readSession, matchProfile } from "../mods/agent-browser/model.js";

const providers = [{id:"c", name:"Codex", argv:["codex"], adapter:"codex", enabled:true}];
test("preserves quoted argv and never interprets shell syntax", () => {
  assert.deepEqual(parseCommand('"/opt/My Agent" --tag "a b"'), ["/opt/My Agent","--tag","a b"]);
  assert.deepEqual(parseCommand('["codex","--model","x"]'), ["codex","--model","x"]);
  assert.throws(() => parseCommand('tool "'));
});
test("two agents sharing a space get only their own Herdr children", () => {
  const s = [{id:"s",tabs:[]}];
  const a = ["t1","t2"].map(address=>({address, space:"s", app:"codex"}));
  const t = [{address:"t1",state:"live"},{address:"t2",state:"live"},{address:"t3",parent:"t1",state:"live"},{address:"t4",parent:"t3",state:"live"}];
  const roots = groupSpaces(s,a,t,providers)[0].roots;
  assert.deepEqual(roots.map(x=>x.address),["t1","t2"]);
  assert.equal(roots[0].children[0].children[0].address,"t4");
  assert.equal(roots[1].children.length,0);
});
test("does not cross-bind sessions across runs or ambiguous profiles",()=>{
  const term={labels:{"agent-browser.run":"current","agent-browser.session":JSON.stringify(["codex","old","other"])}};
  assert.equal(readSession(term,providers[0]),null);
  assert.equal(matchProfile({program:{key:"codex"}},null,[...providers,{...providers[0],id:"alt"}]),null);
  term.labels["agent-browser.session.current"]=JSON.stringify(["codex","current","session1"]);
  assert.equal(readSession(term,providers[0]),"session1");
});
test("provider children stay rooted and cycles and orphans are ignored",()=>{
  const nodes=[{id:"b",parent:"a"},{id:"other",parent:"outside"},{id:"a",parent:"root"},{id:"loop",parent:"loop"}];
  assert.deepEqual(childRows(nodes,"root").map(x=>[x.id,x.depth]),[["a",0],["b",1]]);
});
test("discovers a custom CLI by its pane and keeps a moved child in its own Space",()=>{
  const spaces=[{id:"s1",tabs:[{id:"tab1"}]},{id:"s2",tabs:[{id:"tab2"}]}];
  const ts=[{address:"t1",state:"live"},{address:"t2",state:"live",parent:"t1"}];
  const panes=[{terminal:"t1",tab:"tab1"},{terminal:"t2",tab:"tab2"}];
  assert.deepEqual(groupSpaces(spaces,[],ts,[],panes).map(s=>s.roots.map(r=>r.address)),[["t1"],["t2"]]);
});
test("after an AI exits, its kept shell does not retain the AI's child threads",()=>{
  const terminal={address:"t1",state:"live",program:{key:"shell",name:"zsh",shell:true},labels:{
    "herdr.space":"s","agent-browser.profile":"c","agent-browser.session":JSON.stringify(["codex","","ended"])}};
  const row=groupSpaces([{id:"s"}],[],[terminal],providers)[0].roots[0];
  assert.equal(row.session,null);
});
test("terminal and pane request signals outrank done, and historical reports do not", () => {
  const spaces = [{id:"s",tabs:[{id:"tab"}]}];
  const agents = [{address:"t",space:"s",status:"done"}];
  const panes = [{terminal:"t",tab:"tab",status:"blocked"}];
  function status(term) {
    return groupSpaces(spaces, agents, [{address:"t", state:"live", ...term}], [], panes)[0].roots[0].status;
  }
  assert.equal(status({status:"idle"}),"blocked");
  assert.equal(status({status:"error"}),"error");
  panes[0].status = "done";
  assert.equal(status({status:"done", report:{state:"blocked",kind:"question"}}),"done");
  assert.equal(status({report:{state:"blocked",kind:"permission"}}),"blocked");
});
