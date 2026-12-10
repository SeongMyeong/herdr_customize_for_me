import { appHome, checking, exec, theme, window } from "herdr";
import { button, close, column, hint, line, text } from "./controls.js";

export class ProcessView {
  constructor(props) {
    this.props = props;
    this.data = null;
    this.selected = null;
    this.busy = false;
    this.error = "";
  }

  request(action, args = []) {
    const {address, program} = this.props;
    return exec("python3", [appHome() + "/mods/agent-browser/bridge.py", action, address, program, ...args], {timeout:10000});
  }

  update(cx, target = null) {
    if (this.busy || checking() || window()?.visible === false) return false;
    this.busy = true;
    this.error = "";
    cx.spawn(async cx => {
      try {
        if (target) {
          const result = await this.request("process-stop", [String(target.pid), target.identity, target.mode]);
          if (result.code !== 0) throw new Error(result.stderr || "프로세스 종료 실패");
        }
        const result = await this.request("process-list");
        if (result.code !== 0) throw new Error(result.stderr || "프로세스 조회 실패");
        this.data = JSON.parse(result.stdout);
      } catch (error) {
        this.error = String(error.message || error).trim().slice(0,350);
      } finally {
        this.busy = false;
        cx.notify();
      }
    });
    return true;
  }

  select(item, mode, cx) {
    this.selected = {...item, mode};
    cx.notify();
  }

  render() {
    const view = column().p(16).bg(theme().popover);
    view.child(line().child(text(this.props.title,15).font_semibold().flex_1().truncate())
      .child(button("close-processes", "닫기", close)));
    if (this.data) view.child(hint(`${this.data.machine} · ${this.props.address}`));
    if (this.error) view.child(hint(this.error).text_color(theme().blocked));

    if (this.selected) {
      const {pid, command, mode} = this.selected;
      const action = mode === "kill" ? "강제 종료" : "종료";
      return view.child(text(`PID ${pid}을(를) ${action}할까요?`)).child(hint(command).truncate().tooltip(command))
        .child(line().child(button("cancel-process-stop", "취소", (_e,cx) => {
          this.selected = null;
          cx.notify();
        })).child(button("confirm-process-stop", action, (_e,cx) => {
          const target = this.selected;
          if (!target || !this.update(cx, target)) return;
          this.selected = null;
          cx.notify();
        }).text_color(theme().blocked)));
    }

    if (!this.data) return this.error ? view : view.child(hint("프로세스 조회 중…"));
    if (!this.data.processes.length) return view.child(hint("이 에이전트에서 실행 중인 프로세스 없음"));

    const list = column().id("owned-processes").p(0).flex_1().overflow_y_scrollbar();
    for (const item of this.data.processes) {
      const {pid, command} = item;
      const row = line().h(32).flex_none().child(text(command).truncate().tooltip(command).flex_1().min_w(0))
        .child(hint(`PID ${pid}`).flex_none());
      if (!this.busy && !this.error) {
        row.child(button(`stop-${pid}`, "종료", (_e,cx) => this.select(item, "term", cx)))
          .child(button(`force-${pid}`, "강제 종료", (_e,cx) => this.select(item, "kill", cx)));
      }
      list.child(row);
    }
    return view.child(list);
  }
}
