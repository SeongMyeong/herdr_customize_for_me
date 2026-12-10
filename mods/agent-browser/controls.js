import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { theme, openOverlay, props, closeOverlay, shared } from "herdr";
import { defaultProfiles } from "./model.js";

export const storeKey = "agent-browser.providers.v1";
export const profiles = () => shared(storeKey) ?? defaultProfiles;
export const text = (value, size = 12) => div().text_size(size).child(String(value));
export const hint = value => text(value, 11.5).text_color(theme().muted);
export const line = () => h_flex().w_full().items_center().gap(6);
export const column = () => v_flex().size_full().min_h(0).p(10).gap(6).text_color(theme().foreground);
export function button(id, title, action, help = title) {
  const t = theme();
  return div().id(id).px(6).py(3).rounded(4).cursor_pointer().text_size(12)
    .text_color(t.accent).hover(s => s.bg(t.hover)).tooltip(help).on_click(action).child(title);
}
export function open(mode, data = {}) {
  const wide = mode === "detail" || mode === "processes";
  openOverlay({mod:"agent-browser", kind:"dialog", width:wide ? 650 : 450,
    height: wide ? 470 : 390, props:{...data, mode}});
}
export const close = () => closeOverlay(props().overlay);
