import { View, div } from "gpui-kit";
import { v_flex } from "gpui-base";
import { spaces, agents, terminals, panes, run, checking, window, exec, appHome, props, theme, shared, setShared } from "herdr";
import { groupSpaces, childRows } from "./model.js";
import { profiles, text, hint, button, line, column, open, close } from "./controls.js";
import { Forms } from "./forms.js";
import { ProcessView } from "./process-view.js";

const statusText = {working:"작업 중", blocked:"요청중", idle:"대기", done:"완료", error:"오류", unknown:"상태 미확인"};
const keyOf = (row, detail = "") => JSON.stringify([row.address, row.session, row.profile.id,
  row.term.labels?.["agent-browser.run"] || "", row.profile.adapter, row.profile.argv[0], row.profile.executable || "", detail]);
const rootKey = row => "t:" + row.address;
const spaceKey = s => "s:" + s.id;
const groups = () => groupSpaces(spaces(), agents(), terminals(), profiles(), panes());
const pinKey = "agent-browser.pinned-spaces.v1";
const otherSection = "section:other-spaces";
function pinnedIds() {
  const saved = shared(pinKey);
  return new Set(Array.isArray(saved) ? saved : []);
}
function spaceSections() {
  const pinned = [], others = [], saved = pinnedIds();
  for (const group of groups()) (saved.has(group.space.id) ? pinned : others).push(group);
  return {pinned, others};
}
function togglePin(spaceId) {
  const saved = pinnedIds();
  if (saved.has(spaceId)) saved.delete(spaceId);
  else saved.add(spaceId);
  setShared(pinKey, [...saved]);
}
function canRead(row) { return Boolean(row.session && row.profile && !row.address.includes("/")); }
function badge(status) {
  const s = statusText[status] ? status : "unknown";
  return text(statusText[s], 10).text_color(theme()[s === "error" ? "blocked" : s] || theme().dim);
}
function nameButton(id, label, action, tip = label) {
  return div().id(id).flex_1().min_w(0).truncate().text_size(12.5).cursor_pointer()
    .hover(s => s.text_color(theme().accent)).tooltip(tip).on_click(action).child(label);
}
function walk(roots, fn) {
  for (const row of roots) if (fn(row) !== false) walk(row.children,fn);
}

export default class AgentBrowser extends View {
  init(_props, cx) {
    this.p = props() || {};
    this.folded = new Set();
    this.cache = new Map();
    this.loading = new Set();
    if (this.p.mode === "processes") this.processes = new ProcessView(this.p);
    else if (this.p.mode && this.p.mode !== "detail") {
      this.form = new Forms(this.p);
      return;
    }
    if (!checking()) {
      cx.timer.after(100, cx => this.poll(cx));
      cx.timer.every(4000, cx => this.poll(cx));
    }
  }

  requests() {
    const records = [];
    const detail = this.p.mode === "detail";
    const {pinned, others} = spaceSections();
    const hideOthers = !detail && pinned.length > 0 && this.folded.has(otherSection);
    for (const {space, roots} of (hideOthers ? pinned : pinned.concat(others))) {
      if (!detail && this.folded.has(spaceKey(space))) continue;
      walk(roots, row => {
        if (canRead(row) && (!detail || (row.address === this.p.address && row.session === this.p.session && row.profile.id === this.p.profileId))) {
          records.push({row, detail:detail ? this.p.nodeId : ""});
        }
        // The collapsed row itself still shows a live status badge.
        return detail || !this.folded.has(rootKey(row));
      });
    }
    return records;
  }

  poll(cx) {
    if (this.processes) {
      if (!this.processes.selected) this.processes.update(cx);
      return;
    }
    if (checking() || window()?.visible === false) return;
    const wanted = this.requests();
    const current = new Set(wanted.map(x => keyOf(x.row,x.detail)));
    for (const key of this.cache.keys()) if (!current.has(key)) this.cache.delete(key);
    // Start the least recently checked roots first when several Spaces are expanded.
    wanted.sort((a,b) => (this.cache.get(keyOf(a.row,a.detail))?.at || 0) - (this.cache.get(keyOf(b.row,b.detail))?.at || 0));
    for (const {row,detail} of wanted) {
      const key = keyOf(row,detail);
      if (this.loading.size >= 3) break;
      if (this.loading.has(key)) continue;
      this.loading.add(key);
      cx.spawn(async cx => {
        let result;
        try {
          const r = await exec("python3", [appHome() + "/mods/agent-browser/bridge.py", "snapshot",
            row.profile.adapter, row.session, detail, row.profile.adapter === "codex" ? row.profile.argv[0] : row.profile.executable || ""], {timeout:15000});
          if (r.code !== 0) throw new Error((r.stderr || r.stdout || "어댑터 조회 실패").trim());
          const data = JSON.parse(r.stdout);
          result = {data, hostStatus:row.status};
        } catch (e) {
          result = {error:String(e.message || e).slice(0,350)};
        } finally {
          this.loading.delete(key);
        }
        this.cache.set(key, {...result, at:Date.now()});
        cx.notify();
      });
    }
  }

  toggle(key, cx) {
    if (this.folded.has(key)) { this.folded.delete(key); this.poll(cx); }
    else this.folded.add(key);
    cx.notify();
  }

  terminalRows(row, depth, remote) {
    const rows = [], key = rootKey(row), folded = this.folded.has(key);
    const t = theme(), padding = 4 + Math.min(depth,5) * 11;
    const body = line().pl(padding).pr(3).h(28).flex_none().rounded(4).hover(s => s.bg(t.hover));
    const connectable = !remote && profiles().some(p => p.enabled && p.adapter !== "none");
    const expand = row.children.length || canRead(row);
    if (expand) body.child(button("fold-" + key, folded ? "▸" : "▾", (_e,cx) => this.toggle(key,cx), "하위 작업 펼치기 또는 접기"));
    else body.child(div().w(17));
    const focus = () => run(row.hasPane ? "pane.focus" : "terminal.peek", {terminal:row.address});
    const cached = canRead(row) ? this.cache.get(keyOf(row)) : null;
    // New work clears the previous turn's cached request immediately.
    const waiting = cached?.data?.rootStatus === "blocked" && row.status !== "error" &&
      (row.status !== "working" || cached.hostStatus === "working");
    body.child(nameButton(key, row.title, focus, row.title + " · " + row.address)).child(badge(waiting ? "blocked" : row.status));
    if (row.isAgent && row.processProgram && !remote && !row.address.includes("/") && row.term.state === "live") {
      body.child(button("processes-" + key, "프로세스", () => open("processes", {
        address:row.address, program:row.processProgram, title:row.title,
      }), "이 에이전트가 실행한 프로세스"));
    }
    if (connectable) {
      const connect = () => open("bind", {address:row.address, token:row.term.labels?.["agent-browser.run"] || "",
        profileId:row.profile?.id, session:row.session});
      body.child(button("bind-" + key, row.session ? "⋯" : "연결", connect, "내부 작업 세션 연결"));
    }
    rows.push(body);
    if (folded) return rows;
    if (canRead(row)) {
      const key = keyOf(row), entry = cached;
      if (entry?.error) rows.push(hint(entry.error).pl(padding+17).text_color(t.blocked));
      else if (!entry) rows.push(hint("작업 조회 중…").pl(padding+17));
      else {
        const list = childRows(entry.data.nodes,row.session);
        for (const node of list) {
          const id = key + "/" + node.id;
          const title = node.title || node.id;
          const description = node.task || node.activity;
          const task = typeof description === "string" && description !== title ? description : "";
          const openRecord = () => open("detail", {address:row.address, profileId:row.profile.id,
            session:row.session, nodeId:node.id, title});
          const link = v_flex().id(id).flex_1().min_w(0).cursor_pointer().on_click(openRecord)
            .tooltip(task || title).child(text(title).truncate());
          if (task) link.child(hint(task).truncate());
          rows.push(line().pl(padding + 18 + Math.min(node.depth,5)*11).h(task ? 40 : 25).flex_none()
            .child(text("└",10).text_color(t.dim)).child(link).child(badge(node.status)));
        }
        if (!list.length) rows.push(hint("내부 서브에이전트 없음").pl(padding+17));
      }
    }
    for (const kid of row.children) rows.push(...this.terminalRows(kid,depth+1,remote));
    return rows;
  }

  detail() {
    const c = column().p(16).bg(theme().popover);
    c.child(line().child(text(this.p.title,15).font_semibold().flex_1().truncate()).child(button("close","닫기",close)));
    const target = this.requests()[0];
    const entry = target && this.cache.get(keyOf(target.row,target.detail));
    if (!target) return c.child(hint("터미널의 세션이 종료되었거나 연결이 변경되었습니다."));
    if (!entry || entry.error) return c.child(hint(entry?.error || "작업 기록 조회 중…"));
    const record = entry.data.detail;
    const body = v_flex().id("activity-log").flex_1().min_h(0).overflow_y_scrollbar().gap(8);
    if (!record.length) body.child(hint("아직 표시할 작업 기록이 없습니다."));
    for (const message of record) body.child(text(message).px(5).py(3));
    return c.child(body);
  }

  spaceList(items, pinned, limited = false) {
    const t = theme();
    const section = v_flex().id(pinned ? "pinned-spaces" : "space-tree").min_h(0);
    const list = (limited ? section.max_h("45%") : section.flex_1()).overflow_y_scrollbar();
    for (const {space,roots} of items) {
      const key = spaceKey(space), folded = this.folded.has(key);
      list.child(line().px(3).h(31).flex_none().rounded(5).bg(space.active ? t.selected : t.chrome)
        .child(button("toggle-"+key,folded ? "▸" : "▾",(_e,cx) => this.toggle(key,cx), "Space 펼치기 또는 접기"))
        .child(nameButton(key,space.name || space.folder || space.id,() => run("space.select",{id:space.id})))
        .child(button("pin-"+key, pinned ? "★" : "☆", () => togglePin(space.id), pinned ? "즐겨찾기 해제" : "즐겨찾기에 고정"))
        .child(button("new-"+key,"＋",() => open("launch",{spaceId:space.id}), "이 Space에서 AI 실행")));
      if (!folded) {
        for (const row of roots) list.children(this.terminalRows(row,0,Boolean(space.machine)));
        if (!roots.length) list.child(hint("실행 중인 터미널 없음").pl(23).py(4));
      }
    }
    return list;
  }

  render() {
    if (this.form) return this.form.render();
    if (this.processes) return this.processes.render();
    if (this.p.mode === "detail") return this.detail();
    const c = column().bg(theme().chrome).p(6);
    c.child(line().child(text("Spaces",14).font_semibold().flex_1()).child(button("manage","AI 관리",() => open("profiles")))
      .child(button("new-space","＋",() => run("space.new"),"Space 만들기")));
    const {pinned, others} = spaceSections();
    if (!pinned.length) return c.child(this.spaceList(others, false));
    const folded = this.folded.has(otherSection);
    c.child(hint("즐겨찾기")).child(this.spaceList(pinned, true, others.length > 0 && !folded));
    if (others.length) {
      c.child(button("fold-other-spaces", (folded ? "▸ " : "▾ ") + "나머지 Spaces", (_e,cx) => this.toggle(otherSection,cx)));
      if (!folded) c.child(this.spaceList(others, false));
    }
    return c;
  }
}
