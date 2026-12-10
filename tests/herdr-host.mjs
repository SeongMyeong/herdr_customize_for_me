// Minimal view host for exercising screen transitions without a desktop socket.
export const state = {spaces:[], agents:[], terminals:[], props:{}, shared:{}, calls:[], data:{nodes:[],detail:[]}};
export const spaces = () => state.spaces, agents = () => state.agents, terminals = () => state.terminals;
export const panes = () => state.panes || [];
export const props = () => state.props, shared = key => state.shared[key];
export const setShared = (key,value) => { state.shared[key] = value; };
export const theme = () => ({}), checking = () => false, window = () => ({visible:true});
export const appHome = () => "/fixture/herdr", closeOverlay = () => {};
export const run = (...args) => { state.calls.push(args); };
export const openOverlay = options => { state.calls.push(["overlay",options]); };
export const exec = async (...args) => {
  state.calls.push(args);
  return state.exec ? state.exec(...args) : {code:0, stdout:JSON.stringify(state.data)};
};
export const hc = async args => { state.calls.push(["hc",args]); return {code:0}; };
export class View {}
const fluent = new Set("p px py pl pr h w size_full w_full flex_1 flex_none min_h max_h min_w gap items_center overflow_y_scrollbar text_size text_color bg font_semibold cursor_pointer hover tooltip rounded truncate border_1 border_color".split(" "));
function element() {
  const value = {items:[]};
  const self = new Proxy(value,{get(target,key) {
    if (key in target) return target[key];
    if (key === "child") return el => { value.items.push(el); return self; };
    if (key === "children") return els => { value.items.push(...els); return self; };
    if (key === "id") return id => { value.identifier = id; return self; };
    if (key === "on_click") return fn => { value.click = fn; return self; };
    if (fluent.has(key)) return () => self;
    return undefined;
  }});
  return self;
}
export const v_flex = element, h_flex = element, div = element;
export const InputState = {new: ({value}) => ({value:()=>value, set(v) { value = v; }})};
export const Input = {new: element};
