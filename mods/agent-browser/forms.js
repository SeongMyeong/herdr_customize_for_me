import { div } from "gpui-kit";
import { Input, InputState, v_flex } from "gpui-base";
import { setShared, theme, run, hc, appHome, spaces, terminals } from "herdr";
import { parseCommand } from "./model.js";
import { profiles, storeKey, open, close, button, hint, line, column, text } from "./controls.js";

const adapters = { none:"터미널만", codex:"Codex", claude:"Claude Code", external:"외부 어댑터" };
const idFor = () => "p-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);
const field = (label, state) => v_flex().gap(4).child(hint(label))
  .child(Input.new(state).h(32).px(8).rounded(5).border_1().border_color(theme().input).bg(theme().background));

export class Forms {
  constructor(p) {
    this.mode = p.mode;
    this.p = p;
    this.error = "";
    this.busy = false;
    const profile = profiles().find(x => x.id === (p.editId || p.profileId));
    this.adapter = profile?.adapter || "none";
    this.profileId = profile?.id || "";
    if (this.mode === "edit") {
      this.name = InputState.new({value:profile?.name || ""});
      this.command = InputState.new({value:profile ? JSON.stringify(profile.argv) : ""});
      this.path = InputState.new({value:profile?.executable || ""});
    }
    if (this.mode === "bind") this.session = InputState.new({value:p.session || ""});
  }

  save(cx) {
    try {
      const name = this.name.value().trim();
      if (!name) throw new Error("표시 이름을 입력하세요.");
      const argv = parseCommand(this.command.value());
      const executable = this.path.value().trim();
      if (this.adapter === "external" && !executable.startsWith("/")) throw new Error("어댑터 실행 파일의 절대 경로를 입력하세요.");
      const list = profiles();
      const original = list.find(x => x.id === this.p.editId);
      const item = {id:original?.id || idFor(), name, argv, adapter:this.adapter, enabled:original?.enabled ?? true};
      if (this.adapter === "external") item.executable = executable;
      setShared(storeKey, original ? list.map(x => x.id === original.id ? item : x) : [...list,item]);
      close();
    } catch (error) { this.error = String(error.message || error); cx.notify(); }
  }

  bind(cx) {
    const profile = profiles().find(x => x.id === this.profileId && x.enabled && x.adapter !== "none");
    if (!profile) { this.error = "사용할 어댑터를 선택하세요."; cx.notify(); return; }
    const term = terminals().find(t => t.address === this.p.address && t.state === "live");
    if (!term || (term.labels?.["agent-browser.run"] || "") !== this.p.token) {
      this.error = "터미널 세션이 바뀌었습니다. 목록에서 다시 선택하세요."; cx.notify(); return;
    }
    const session = this.session.value().trim();
    if (!session || session.length > 250 || /[\u0000-\u001f]/.test(session)) {
      this.error = "연결할 세션 ID를 입력하세요."; cx.notify(); return;
    }
    if (this.busy) return;
    this.busy = true;
    cx.spawn(async cx => {
      try {
        const ref = JSON.stringify([profile.adapter, this.p.token, session]);
        const key = "agent-browser.session" + (this.p.token ? "." + this.p.token : "");
        const r = await hc(["label", this.p.address, "agent-browser.profile=" + profile.id, key + "=" + ref]);
        if (r.code !== 0) throw new Error(r.stderr || "세션을 연결할 수 없습니다.");
      } catch (err) { this.error = err.message || String(err); this.busy = false; cx.notify(); return; }
      close();
    });
  }

  launch(profile, cx) {
    try {
      const space = spaces().find(s => s.id === this.p.spaceId);
      if (!space) throw new Error("Space를 다시 선택하세요.");
      const argv = space.machine ? profile.argv : ["python3", appHome() + "/mods/agent-browser/bridge.py",
        "launch", profile.id, profile.adapter, JSON.stringify(profile.argv)];
      const result = run("tab.new", {space:space.id, name:profile.name, argv});
      if (result?.error) throw new Error(result.error);
      close();
    } catch (err) { this.error = err.message || String(err); cx.notify(); }
  }

  render() {
    const c = column().bg(theme().popover).p(16);
    const titles = {profiles:"등록한 AI", edit:this.p.editId ? "AI 편집" : "AI 추가", launch:"이 Space에서 실행", bind:"세션 연결"};
    c.child(line().child(text(titles[this.mode],16).font_semibold().flex_1()).child(button("close","닫기",close)));
    const body = v_flex().id("form-body").flex_1().min_h(0).overflow_y_scrollbar().gap(8);
    if (this.mode === "profiles") {
      for (const p of profiles()) {
        body.child(line().child(text(p.name).flex_1()).child(hint(adapters[p.adapter]))
          .child(button("toggle-" + p.id, p.enabled ? "사용 중" : "꺼짐", () =>
            setShared(storeKey, profiles().map(x => x.id === p.id ? {...x, enabled:!x.enabled} : x))))
          .child(button("edit-" + p.id, "편집", () => open("edit",{editId:p.id}))));
      }
      body.child(button("add","＋ AI 추가", () => open("edit")));
    }
    if (this.mode === "edit") {
      body.child(field("표시 이름", this.name)).child(field("실행 명령과 인수", this.command));
      body.child(hint("서브에이전트 어댑터"));
      const options = line();
      for (const [key, title] of Object.entries(adapters)) options.child(button("adapter-" + key,
        (this.adapter === key ? "✓ " : "") + title, (_e,cx) => { this.adapter = key; cx.notify(); }));
      body.child(options);
      if (this.adapter === "external") body.child(field("어댑터 실행 파일의 절대 경로", this.path));
      body.child(button("save","저장", (_e,cx) => this.save(cx)));
    }
    if (this.mode === "launch") {
      const enabled = profiles().filter(x => x.enabled);
      for (const p of enabled) body.child(button("launch-" + p.id, p.name, (_e,cx) => this.launch(p,cx)));
      if (!enabled.length) body.child(hint("사용할 AI를 등록하세요."));
      if (spaces().find(s => s.id === this.p.spaceId)?.machine) body.child(hint("원격 Space는 Herdr 터미널 트리로 표시합니다."));
      body.child(button("manage","AI 관리", () => open("profiles")));
    }
    if (this.mode === "bind") {
      body.child(hint("이 터미널에서 실행 중인 AI와 세션 ID를 선택하세요."));
      for (const p of profiles().filter(x => x.enabled && x.adapter !== "none")) body.child(button("bind-" + p.id,
        (this.profileId === p.id ? "✓ " : "") + p.name, (_e,cx) => { this.profileId = p.id; cx.notify(); }));
      body.child(field("세션 ID", this.session));
      body.child(button("connect",this.busy ? "연결 중…" : "연결", (_e,cx) => this.bind(cx)));
    }
    c.child(body);
    if (this.error) c.child(hint(this.error).text_color(theme().blocked));
    return c;
  }
}
