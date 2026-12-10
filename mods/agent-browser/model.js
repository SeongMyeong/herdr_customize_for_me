// The host supplies terminal addresses; provider thread IDs are scoped to one root.
export const defaultProfiles = [
  { id: "codex", name: "Codex", argv: ["codex"], adapter: "codex", enabled: true },
];

export function parseCommand(text) {
  const source = text.trim();
  if (source.startsWith("[")) {
    const argv = JSON.parse(source);
    if (!Array.isArray(argv) || !argv.length || argv.some(x => typeof x !== "string") || !argv[0].trim())
      throw new Error("문자열로 된 실행 명령과 인수가 필요합니다.");
    return argv;
  }
  const argv = [];
  let value = "", quote = "", pending = false, escape = false;
  for (const ch of source) {
    if (escape) { value += ch; escape = false; }
    else if (ch === "\\" && quote !== "'") { escape = true; pending = true; }
    else if (quote) { if (ch === quote) quote = ""; else value += ch; }
    else if (ch === '"' || ch === "'") { quote = ch; pending = true; }
    else if (/\s/.test(ch)) {
      if (pending) argv.push(value);
      value = ""; pending = false;
    } else { value += ch; pending = true; }
  }
  if (quote || escape) throw new Error("실행 명령의 따옴표 또는 역슬래시를 확인하세요.");
  if (pending) argv.push(value);
  if (!argv[0]) throw new Error("실행 명령을 입력하세요.");
  return argv;
}

const label = (term, key) => term.labels?.["agent-browser." + key];
const basename = path => (path || "").split("/").pop().toLowerCase();
export function matchProfile(term, agent, profiles) {
  const enabled = profiles.filter(p => p.enabled);
  if (term.program?.shell && !agent) return null;
  const id = label(term, "profile");
  if (id) {
    const chosen = enabled.find(p => p.id === id);
    if (!chosen) return null;
    const app = agent?.app || term.report?.app || term.program?.key;
    const known = app === "claude-code" ? "claude" : app;
    const builtins = ["codex","claude"];
    if (!(builtins.includes(known) && builtins.includes(chosen.adapter) && known !== chosen.adapter)) return chosen;
  }
  const keys = [term.program?.key, agent?.app, term.argv?.[0], term.report?.app].filter(x => typeof x === "string").map(basename);
  const hits = enabled.filter(p => keys.includes(basename(p.argv[0])) ||
    (p.adapter === "claude" && keys.includes("claude-code")) ||
    (["claude","codex"].includes(p.adapter) && keys.includes(p.adapter)));
  return hits.length === 1 ? hits[0] : null;
}

export function readSession(term, profile) {
  if (!profile || profile.adapter === "none") return null;
  try {
    const token = label(term,"run");
    const binding = label(term,token ? "session." + token : "session");
    const [adapter, run, session] = JSON.parse(binding || "null");
    if (adapter === profile.adapter && run === (label(term,"run") || "") && typeof session === "string" && session) return session;
  } catch { /* No binding on this terminal yet. */ }
  return null;
}

function terminalStatus(term, agent, pane) {
  // Herdr can retain the attention marker "done" after a newer terminal report arrives.
  // A report can itself be historical when the core already has a newer status.
  const live = term.status || term.report?.state;
  if (live === "error") return "error";
  const statuses = [live, agent?.status, pane?.status];
  if (statuses.includes("blocked")) return "blocked";
  if (statuses.includes("working")) return "working";
  return agent?.status || live || pane?.status || "unknown";
}

export function groupSpaces(spaces, agents, terminals, profiles, panes = []) {
  const groups = new Map(spaces.map(space => [space.id, {space, roots: []}]));
  const spaceByTab = new Map(spaces.flatMap(space => (space.tabs || []).map(tab => [tab.id,space.id])));
  const byPane = new Map(panes.filter(p => p.terminal).map(p => [p.terminal,p]));
  const records = new Map();
  const live = terminals.filter(t => t.state === "live" || t.state === undefined);
  const byAddress = new Map(live.map(t => [t.address, t]));
  const byAgent = new Map(agents.map(a => [a.address, a]));
  for (const address of new Set([...byAddress.keys(), ...byAgent.keys()])) {
    const term = byAddress.get(address) || {address};
    const agent = byAgent.get(address);
    const profile = matchProfile(term, agent, profiles);
    const pane = byPane.get(address);
    const reportedSpace = term.labels?.["herdr.space"];
    const machine = address.includes("/") ? address.split("/")[0] : null;
    const labelSpace = machine && reportedSpace && !reportedSpace.startsWith(machine + "/") ? machine + "/" + reportedSpace : reportedSpace;
    const spaceId = spaceByTab.get(pane?.tab) || agent?.space || labelSpace;
    const row = { address, term, profile, spaceId, hasPane:Boolean(pane || agent), session:readSession(term, profile), children:[],
      isAgent: Boolean(agent || profile || pane?.program?.agent || term.program?.agent),
      processProgram: agent?.app || term.report?.app || profile?.argv[0] || term.program?.key,
      title: agent?.pane_name || pane?.name || term.name || agent?.title || profile?.name || term.program?.name || address,
      status: terminalStatus(term, agent, pane) };
    records.set(address, row);
  }
  function owner(row) {
    const seen = new Set();
    while (row && !row.spaceId && !seen.has(row)) {
      seen.add(row);
      row = records.get(row.term.parent);
    }
    return row?.spaceId;
  }
  for (const row of records.values()) {
    const parent = records.get(row.term.parent);
    if (parent && parent !== row && (!row.spaceId || owner(parent) === row.spaceId)) {
      parent.children.push(row);
    } else {
      groups.get(row.spaceId)?.roots.push(row);
    }
  }
  return [...groups.values()];
}

export function childRows(nodes, root) {
  const children = new Map();
  for (const n of nodes) {
    if (!n || typeof n.id !== "string" || typeof n.parent !== "string") continue;
    if (!children.has(n.parent)) children.set(n.parent, []);
    children.get(n.parent).push(n);
  }
  const seen = new Set([root]), rows = [];
  const stack = (children.get(root) || []).map(node => ({node, depth:0})).reverse();
  while (stack.length) {
    const {node, depth} = stack.pop();
    if (seen.has(node.id)) continue;
    seen.add(node.id);
    rows.push({...node, depth});
    const kids = children.get(node.id) || [];
    for (let i = kids.length - 1; i >= 0; --i) stack.push({node:kids[i], depth:depth+1});
  }
  return rows;
}
