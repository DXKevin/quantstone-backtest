import { simulationFailure } from "./simulation-status";
import {confirmDeletion, trashIcon} from "./confirm-delete";
type Row=Record<string,any>;
interface Simulation extends Row {id:string;name:string;strategy_name:string;source_run_id:string;start_mode:"continue"|"fresh";run_mode:"manual"|"auto";scheduled_time:string;start_date:string;source_end:string;last_completed_date?:string|null;status:string;run_count:number;last_error?:string|null;result?:Row|null;executions?:Row[];job?:Row}
interface ApiError {detail?:string|Array<{loc:Array<string|number>;msg:string}>}
const $=<T extends HTMLElement=HTMLElement>(id:string)=>{const item=document.getElementById(id);if(!item)throw new Error(`页面缺少元素 #${id}`);return item as T};
const node=<K extends keyof HTMLElementTagNameMap>(tag:K,className="",text?:string)=>{const item=document.createElement(tag);if(className)item.className=className;if(text!==undefined)item.textContent=text;return item};
const fmt=(value:any,places=2)=>Number(value).toLocaleString("zh-CN",{minimumFractionDigits:places,maximumFractionDigits:places});
const states:Record<string,string>={idle:"等待运行",running:"运行中",error:"运行失败",completed:"已完成",failed:"失败",cancelled:"已取消",interrupted:"已中断"};
async function api<T>(path:string,options:RequestInit={}):Promise<T>{const response=await fetch(path,{...options,headers:{"Content-Type":"application/json","X-Quantstone-Client":"workbench",...options.headers}}),body=await response.json() as T&ApiError;if(!response.ok){let detail=body.detail;if(Array.isArray(detail))detail=detail.map(item=>`${item.loc.join(".")}: ${item.msg}`).join("\n");throw new Error(detail||"请求失败")}return body}
function notice(message=""){$("simulation-notice").textContent=message;$("simulation-notice").hidden=!message}
function table(target:HTMLElement,headers:string[],rows:Array<Array<string|Node>>){target.replaceChildren();if(!rows.length){target.append(node("p","hint","暂无记录"));return}const element=node("table"),head=node("thead"),headRow=node("tr");headers.forEach(label=>headRow.append(node("th","",label)));head.append(headRow);element.append(head);const body=node("tbody");rows.forEach(values=>{const row=node("tr");values.forEach(value=>{const cell=node("td");value instanceof Node?cell.append(value):cell.textContent=value;row.append(cell)});body.append(row)});element.append(body);target.append(element)}
function renderList(items:Simulation[]){$("simulation-count").textContent=`${items.length} 个模拟盘`;$('simulation-empty').hidden=items.length>0;const body=$<HTMLTableSectionElement>("simulation-list");body.replaceChildren();items.forEach(item=>{const row=node("tr","strategy-row");row.tabIndex=0;const open=()=>location.assign(`/simulations?id=${item.id}`);row.onclick=open;row.onkeydown=event=>{if(event.key==="Enter"||event.key===" "){event.preventDefault();open()}};const name=node("td"),wrap=node("div","strategy-name");wrap.append(node("strong","",item.name),node("p","",`创建于 ${new Date(item.created_at).toLocaleString("zh-CN")}`));name.append(wrap);const preview=node("td");preview.append(sparkline(item.recent_returns||[]));const actions=node("td","row-actions"),remove=node("button","row-delete-button");remove.type="button";remove.title="删除模拟盘";remove.setAttribute("aria-label",`删除 ${item.name}`);remove.append(trashIcon());remove.onkeydown=event=>event.stopPropagation();remove.onclick=event=>{event.stopPropagation();void (async()=>{if(!await confirmDeletion(`删除模拟盘“${item.name}”？`,"将删除累计报告、历史持仓、交易记录、日志和运行检查点。"))return;remove.disabled=true;try{await api(`/api/simulations/${item.id}`,{method:"DELETE"});await load();}catch(reason){notice(reason instanceof Error?reason.message:String(reason));remove.disabled=false;}})();};actions.append(remove);row.append(name,node("td","",item.strategy_name||"—"),preview,node("td","",item.start_mode==="continue"?"接续回测":"空仓启动"),node("td","",item.run_mode==="auto"?`自动 · ${item.scheduled_time}`:"手工运行"),node("td","",item.last_completed_date||"尚未开始"),node("td",`simulation-state ${item.status}`,item.catchup_active?"更新中":simulationFailure(item.last_error)?.label||states[item.status]||item.status),actions);body.append(row)})}

function sparkline(points: Row[]): HTMLElement {
  const box = node("div", "simulation-sparkline");
  if(!points.length) { box.textContent = "暂无收益数据"; return box; }
  const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns,"svg");
  svg.setAttribute("viewBox","0 0 220 58"); svg.setAttribute("role","img");
  svg.setAttribute("aria-label",`近期策略与基准收益：${points[0].date} 至 ${points.at(-1)!.date}`);
  const values = points.flatMap(point => [point.strategy,point.benchmark]).filter((v):v is number => typeof v === "number" && Number.isFinite(v));
  const low = Math.min(0,...values), high = Math.max(0,...values), spread = Math.max(high-low,.001);
  const x = (i:number) => 4+i/Math.max(1,points.length-1)*212, y = (v:number) => 51-(v-low)/spread*44;
  const zero = document.createElementNS(ns,"line");
  for(const [key,value] of Object.entries({x1:4,x2:216,y1:y(0),y2:y(0),stroke:"#dce3ed"})) zero.setAttribute(key,String(value));
  svg.append(zero);
  for(const [key,color,label] of [["strategy","#e85c57","策略"],["benchmark","#7f9fbd","基准"]]) {
    let drawing = false, path = "";
    points.forEach((point,index) => { const value = point[key]; if(typeof value !== "number" || !Number.isFinite(value)) {drawing=false;return;} path += `${drawing?"L":"M"}${x(index)},${y(value)} `; drawing=true; });
    if(path) { const line = document.createElementNS(ns,"path"); line.setAttribute("d",path); line.setAttribute("fill","none"); line.setAttribute("stroke",color); line.setAttribute("stroke-width","1.3"); svg.append(line); }
  }
  const tooltip = document.createElementNS(ns,"title");
  tooltip.textContent = points.map(point=>`${point.date}  策略 ${point.strategy==null?"—":fmt(point.strategy*100)+"%"}  基准 ${point.benchmark==null?"—":fmt(point.benchmark*100)+"%"}`).join("\n"); svg.append(tooltip);
  const legend = node("div", "simulation-sparkline-legend");
  for(const [key,label] of [["strategy","策略"],["benchmark","基准"]]) {
    const value = points.at(-1)![key]; legend.append(node("span",key,`${label} ${value==null?"—":fmt(value*100)+"%"}`));
  }
  box.append(svg,legend); box.title = `${points[0].date} 至 ${points.at(-1)!.date}，区间累计收益`; return box;
}
let refreshTimer:ReturnType<typeof setTimeout>|undefined;
async function load() {
  clearTimeout(refreshTimer);
  try { renderList(await api<Simulation[]>("/api/simulations")); notice(""); }
  catch(reason) { notice(reason instanceof Error?reason.message:String(reason)); }
  finally { refreshTimer=window.setTimeout(load,10000); }
}
void load();
export {};
