import {bindFolderCreation} from './folders';
import { tradingAxis } from "./trading-axis";
import { extremaIndices, nearestDateIndex } from "./chart-sampling";
import { simulationFailure } from "./simulation-status";
import {performanceMetrics} from "./performance";
import {confirmDeletion, trashIcon} from "./confirm-delete";
type RunStatus = "running" | "completed" | "failed" | "cancelled" | "interrupted" | string;
type StrategyScope = "all" | "running" | "archived";
type DetailTab = "positions" | "trades" | "logs";
type WorkTab = "code" | "results" | "history";
type ChartSeriesKey = "benchmark" | "strategy" | "excess";
type ChartScaleMode = "linear" | "log";
type ReturnPoint = {date: string; value: number};
type Row = Record<string, any>;

interface RunSummary extends Row {
  id: string; name: string; status: RunStatus; strategy_id?: string | null;
  market?: string; source: string; frequency: string; start: string; end: string; created_at: string;
}
interface Strategy extends Row {
  id: string; name: string; description: string; instrument_type: string; market: string;
  frequency: string; folder: string; tags: string[]; code: string; status: string;
  updated_at: string; run_count: number; last_run?: RunSummary;
}
interface BacktestResult extends Row {
  metrics: {total_return: string | number; max_drawdown: string | number; trade_count: number; annualized_return?: number; annualized_volatility?: number; sharpe?: number; positive_day_rate?: number; trading_days?: number; max_drawdown_start?: string; max_drawdown_end?: string; benchmark_return?: number | null; excess_return?: number | null};
  account: Row & {initial_cash: string; available_cash: string; market_value: string; equity: string; realized_pnl: string; unrealized_pnl: string; total_pnl: string; total_fees: string; net_value: string; positions: Row[]};
  equity_curve: Array<{date: string; equity?: string; net_value: string; benchmark_net_value?: string; excess_net_value?: string}>;
  orders: Row[]; trades: Row[]; position_history?: Array<{date: string; positions: Row[]; equity?: string; cash?: string; total_pnl?: string; market_value?: string}>; logs: Array<{time: string; message: string}>; data?: {note?: string}; benchmark?: {symbol: string} | null;
  simulation_schedule?: {suggested_time: string; timezone: string} | null;
}
interface Job extends RunSummary {
  live_details?: boolean; live_logs?: Array<{time:string;message:string}>;
  live_trade_totals?: Array<{date:string;buy:number;sell:number;trade_count:number}>;
  progress?: {stage?: string; completed?: number; total?: number; date?: string; detail?: string; preparation_seconds?: number; replay_seconds?: number};
  result?: BacktestResult; preview?: {trading_dates?: string[]; equity_curve: BacktestResult["equity_curve"]}; console?: string; error_console?: string; warning_console?: string; error?: string;
}
interface ApiErrorDetail {loc: Array<string | number>; msg: string}
interface ApiErrorResponse {detail?: string | ApiErrorDetail[]}
interface CompileResult {status: "ok"; message: string; callbacks: string[]}
type TableColumn<T extends Row> = [string, (row: T) => string | number | Node | null | undefined];

declare global {
  interface Window {
    quantstoneEditor?: {getValue(): string; setValue(value: string): void; focus(): void};
  }
}

const $ = <T extends HTMLElement = HTMLElement>(id: string): T => {
  const element = document.getElementById(id);
  if (!element) throw new Error(`页面缺少元素 #${id}`);
  return element as T;
};
const formValue = (id: string) => $<HTMLInputElement | HTMLSelectElement>(id).value;
const states: Record<string, string> = {running: "运行中", completed: "已完成", failed: "失败", cancelled: "已取消", interrupted: "已中断"};
const fields = ["frequency", "start", "end", "initial_cash"] as const;
let strategyFolders:string[]=[];
let strategies: Strategy[] = [], currentStrategy: Strategy | null = null, selected: string | null = null, job: Job | null = null;
let timer: ReturnType<typeof setTimeout> | undefined, previewTimer: ReturnType<typeof setTimeout> | undefined, previewJob: Job | null = null, activeTab: DetailTab = "positions", logMode: "normal"|"warning"|"error" = "normal", tradeDateStart = "", tradeDateEnd = "", exampleCode = "", dirty = false;
const chartRanges = new Map<string, {low: number; high: number}>(), dailyReturnLimits = new Map<string, number>();
const chartSeriesVisibility: Record<ChartSeriesKey, boolean> = {benchmark:true,strategy:true,excess:true};
let chartScaleMode:ChartScaleMode="linear";
let chartWindow = {start: 0, end: 1}, chartWindowJob: string | null = null, chartRangePreviewKey = "";
const periodChartWindows = new Map<string,{start:number;end:number}>();
let scope: StrategyScope = "all", collapsedFolders = new Set<string>();
try { collapsedFolders = new Set<string>(JSON.parse(localStorage.getItem("quantstone.strategyFolders.collapsed") || "[]")); } catch {}
try { if(localStorage.getItem("quantstone.chartScale")==="log")chartScaleMode="log" } catch {}
const simulationId = document.body.classList.contains("simulation-report") ? new URLSearchParams(location.search).get("id") : null;
document.querySelectorAll<HTMLAnchorElement>("[data-main-nav]").forEach(link => {
  const active=link.dataset.mainNav===(simulationId?"simulations":"research");
  link.classList.toggle("active",active);
  if(active)link.setAttribute("aria-current","page");else link.removeAttribute("aria-current");
  if(!simulationId&&link.dataset.mainNav==="research")link.onclick=event=>{
    event.preventDefault(); $("back-button").click();
  };
});
let simulationStatus = "等待运行";
const isStrategyPage = document.body.classList.contains("strategy-page");
const getStrategyCode = () => window.quantstoneEditor?.getValue() ?? $<HTMLTextAreaElement>("strategy").value;
const setStrategyCode = (value: string) => window.quantstoneEditor ? window.quantstoneEditor.setValue(value) : $<HTMLTextAreaElement>("strategy").value = value;
const errorMessage = (reason: unknown) => reason instanceof Error ? reason.message : String(reason);

function showError(message: string) {
  $("notice").textContent = message; $("notice").hidden = !message;
  if (message) scrollTo({top: 0, behavior: "smooth"});
}
let cachedDetail: {path: string; etag: string; value: unknown} | undefined;
async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const conditional = (!options.method || options.method === "GET") && /^\/api\/(runs|previews|simulations)\/[a-f0-9]{32}(\?view=summary)?$/.test(path);
  const cached = conditional && cachedDetail?.path === path ? cachedDetail : undefined;
  const response = await fetch(path, {...options, headers: {"Content-Type": "application/json", "X-Quantstone-Client": "workbench", ...(cached ? {"If-None-Match": cached.etag} : {}), ...options.headers}});
  if(response.status === 304 && cached) return cached.value as T;
  const result = await response.json() as T & ApiErrorResponse;
  if (!response.ok) {
    let detail = result.detail;
    if (Array.isArray(detail)) detail = detail.map(item => `${item.loc.join(".")}: ${item.msg}`).join("\n");
    throw new Error(detail || "请求失败");
  }
  if(conditional && response.headers.get("ETag")) cachedDetail = {path, etag: response.headers.get("ETag")!, value: result};
  return result;
}
const fmt = (value: string | number, places = 2) => Number(value).toLocaleString("zh-CN", {minimumFractionDigits: places, maximumFractionDigits: places});
const shortDate = (value?: string) => value ? new Date(value).toLocaleString("zh-CN", {year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit"}) : "—";
const marketTimestamp = (value: unknown) => String(value || "").slice(0, 19).replace("T", " ");
const marketTime = (value: unknown) => marketTimestamp(value).slice(11) || "—";
const securityLabel = (row: Row) => row.name ? `${row.symbol} ${row.name}` : row.symbol;
const tradeFees = (row: Row) => Object.values((row.fees || {}) as Record<string,string>).reduce((sum,value)=>sum+Number(value),0);
async function exportResultWorkbook(run:Job){
  const response=await fetch(simulationId ? `/api/simulations/${simulationId}/export.xlsx` : `/api/runs/${run.id}/export.xlsx`,{headers:{"X-Quantstone-Client":"workbench"}});
  if(!response.ok){let message="导出失败";try{message=(await response.json() as ApiErrorResponse).detail as string||message}catch{}throw new Error(message)}
  const anchor=node("a"),url=URL.createObjectURL(await response.blob());anchor.href=url;anchor.download=`quantstone-${run.id}.xlsx`;anchor.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function node<K extends keyof HTMLElementTagNameMap>(tag: K, className = "", text?: string): HTMLElementTagNameMap[K] {
  const element = document.createElement(tag); if (className) element.className = className;
  if (text !== undefined) element.textContent = text; return element;
}
function folderIcon() {
  const namespace = "http://www.w3.org/2000/svg", svg = document.createElementNS(namespace, "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true"); svg.classList.add("folder-icon");
  const path = document.createElementNS(namespace, "path");
  path.setAttribute("d", "M3.5 6.5c0-.83.67-1.5 1.5-1.5h4.2l2 2H19c.83 0 1.5.67 1.5 1.5v9c0 .83-.67 1.5-1.5 1.5H5c-.83 0-1.5-.67-1.5-1.5z");
  svg.append(path); return svg;
}
function pencilIcon() {
  const namespace = "http://www.w3.org/2000/svg", svg = document.createElementNS(namespace, "svg");
  svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(namespace, "path");
  path.setAttribute("d", "M15.7 5.3a2.4 2.4 0 0 1 3.4 3.4L9 18.8 4.5 19.5l.7-4.5zM14.3 6.7l3 3");
  svg.append(path); return svg;
}
function strategyStatus(lastRun?: RunSummary) {
  if (!lastRun) return {label: "尚未回测", className: ""};
  return {label: states[lastRun.status] || lastRun.status, className: lastRun.status};
}

function renderStrategyList() {
  const query = formValue("strategy-search").trim().toLowerCase(), market = formValue("market-filter"), frequency = formValue("frequency-filter"), status = formValue("status-filter"), instrument = formValue("instrument-filter");
  const filtered = strategies.filter(item => {
    const haystack = [item.name, item.description, ...item.tags].join(" ").toLowerCase();
    const inScope = scope === "all" || (scope === "running" ? item.last_run?.status === "running" : item.status === "archived");
    return inScope && (!query || haystack.includes(query)) && (!instrument || item.instrument_type === instrument) && (!market || item.market === market) && (!frequency || item.frequency === frequency) && (!status || item.status === status);
  });
  const body = $<HTMLTableSectionElement>("strategy-list"); body.replaceChildren();
  $("strategy-empty").hidden = filtered.length > 0; $("list-count").textContent = `显示 ${filtered.length} 个策略 / 共 ${strategies.length} 个`;
  const folders = new Map<string, Strategy[]>();
  if(!query&&!market&&!frequency&&!status&&!instrument&&scope==="all") for(const folder of strategyFolders) folders.set(folder,[]);
  for (const item of filtered) { const folder = item.folder || "默认目录"; if (!folders.has(folder)) folders.set(folder, []); folders.get(folder)!.push(item); }
  $("strategy-empty").hidden=folders.size>0;
  for (const [folder, items] of [...folders.entries()].sort((a, b) => a[0].localeCompare(b[0], "zh-CN"))) {
    const folderRow = node("tr", "folder-row"); folderRow.tabIndex = 0;
    const folderCell = node("td"); folderCell.colSpan = 7; const folderLine = node("div", "folder-line");
    const folderButton = node("button", "folder-toggle"); folderButton.type = "button";
    const collapsed = collapsedFolders.has(folder); folderButton.setAttribute("aria-expanded", String(!collapsed));
    folderButton.append(node("span", "folder-caret", collapsed ? "›" : "⌄"), folderIcon(), node("span", "folder-name", folder));
    const toggle = () => { collapsedFolders.has(folder) ? collapsedFolders.delete(folder) : collapsedFolders.add(folder); try { localStorage.setItem("quantstone.strategyFolders.collapsed", JSON.stringify([...collapsedFolders])); } catch {} renderStrategyList(); };
    folderButton.onclick = toggle; folderRow.onkeydown = event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); toggle(); } };
    const renameButton = node("button", "folder-rename"); renameButton.type = "button"; renameButton.title = "重命名目录"; renameButton.setAttribute("aria-label", `重命名 ${folder}`); renameButton.append(pencilIcon());
    renameButton.onclick = event => {
      event.stopPropagation();
      const form = node("form", "folder-rename-form"), input = node("input", "folder-rename-input"), save = node("button", "folder-rename-save", "保存"), cancel = node("button", "folder-rename-cancel", "取消");
      input.value = folder; input.maxLength = 120; input.setAttribute("aria-label", "新目录名称"); save.type = "submit"; cancel.type = "button";
      const restore = () => renderStrategyList(); cancel.onclick = restore;
      input.onkeydown = keyEvent => { if (keyEvent.key === "Escape") { keyEvent.preventDefault(); restore(); } };
      form.onsubmit = async submitEvent => {
        submitEvent.preventDefault(); const replacement = input.value.trim();
        if (!replacement || replacement === folder) { restore(); return; }
        save.disabled = true;
        try {
          await api<{strategy_count: number}>("/api/strategy-folders/rename", {method: "POST", body: JSON.stringify({current: folder, replacement})});
          if (collapsedFolders.delete(folder)) collapsedFolders.add(replacement);
          try { localStorage.setItem("quantstone.strategyFolders.collapsed", JSON.stringify([...collapsedFolders])); } catch {}
          await loadStrategies();
        } catch (reason) { showError(errorMessage(reason)); save.disabled = false; input.focus(); }
      };
      form.append(folderIcon(), input, save, cancel); folderCell.replaceChildren(form); input.focus(); input.select();
    };
    folderLine.append(folderButton, renameButton, node("span", "folder-count", String(items.length))); folderCell.append(folderLine); folderRow.append(folderCell); body.append(folderRow); if (collapsed) continue;
    for (const item of items) {
      const row = node("tr", "strategy-row"); row.tabIndex = 0; row.setAttribute("aria-label", `进入策略：${item.name}`);
      row.onclick = () => location.assign(`/strategies/${item.id}`); row.onkeydown = event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); row.click(); } };
      const first = node("td"), wrap = node("div", "strategy-name"), content = node("div"), link = node("a");
      link.textContent = item.name; link.href = `/strategies/${item.id}`; link.onclick = event => event.stopPropagation();
      content.append(link, node("p", "", item.description || "暂无策略说明")); wrap.append(content); first.append(wrap);
      const meta = node("td"), metaWrap = node("div", "metadata");
      metaWrap.append(node("span", "chip", item.instrument_type === "stock" ? "股票" : item.instrument_type), node("span", "chip", item.market), node("span", "chip", item.frequency)); meta.append(metaWrap);
      const tags = node("td"), tagWrap = node("div", "tag-list"); (item.tags.length ? item.tags : ["未标记"]).forEach(tag => tagWrap.append(node("span", "chip", tag))); tags.append(tagWrap);
      const recent = node("td"), state = strategyStatus(item.last_run); recent.append(node("span", `run-state ${state.className}`, state.label));
      const actions = node("td", "row-actions"), remove = node("button", "row-delete-button");
      remove.type = "button"; remove.title = "删除策略"; remove.setAttribute("aria-label", `删除 ${item.name}`); remove.append(trashIcon());
      remove.onkeydown = event => event.stopPropagation();
      remove.onclick = async event => {
        event.stopPropagation();
        if(!await confirmDeletion(`删除策略“${item.name}”？`, `将同时删除 ${item.run_count} 份正式回测记录；基于这些回测创建的模拟盘仍会保留。`)) return;
        remove.disabled = true;
        try { await api(`/api/strategies/${item.id}`, {method:"DELETE"}); await loadStrategies(); }
        catch(reason) { showError(errorMessage(reason)); remove.disabled = false; }
      };
      actions.append(remove); row.append(first, meta, tags, recent, node("td", "", String(item.run_count)), node("td", "", shortDate(item.updated_at)), actions); body.append(row);
    }
  }
}
function renderStats() {
  $("strategy-total").textContent = String(strategies.length); $("strategy-active").textContent = String(strategies.filter(item => item.status === "active").length);
  $("strategy-archived").textContent = String(strategies.filter(item => item.status === "archived").length); $("run-total").textContent = String(strategies.reduce((sum, item) => sum + item.run_count, 0));
  $("run-running").textContent = String(strategies.filter(item => item.last_run?.status === "running").length);
}
async function loadStrategies() { if (isStrategyPage) return; [strategies,strategyFolders] = await Promise.all([api<Strategy[]>("/api/strategies"),api<string[]>("/api/strategy-folders")]); renderStats(); renderStrategyList(); }
function showView(name: "strategies") { if (name === "strategies") { clearTimeout(timer); loadStrategies().catch(reason => showError(errorMessage(reason))); } scrollTo({top: 0}); }
function setWorktab(name: WorkTab) {
  document.body.classList.toggle("result-mode", name === "results");
  document.querySelectorAll<HTMLButtonElement>("[data-worktab]").forEach(button => button.classList.toggle("active", button.dataset.worktab === name));
  (["code", "results", "history"] as const).forEach(tab => $(`${tab}-pane`).hidden = tab !== name);
  if (name === "results") showResultPage("overview");
  if (name === "history") loadHistory().catch(reason => showError(errorMessage(reason)));
  if (name === "code" && job) requestAnimationFrame(render);
}
async function openStrategy(identifier: string) {
  try {
    showError(""); currentStrategy = await api<Strategy>(`/api/strategies/${identifier}`); dirty = false;
    $("strategy-title").textContent = currentStrategy.name; $("strategy-description").textContent = currentStrategy.description || "暂无策略说明"; setStrategyCode(currentStrategy.code);
    $("save-state").hidden = true; document.title = `${currentStrategy.name} · QuantStone`;
    $("strategy-instrument").textContent = `股票 / ${currentStrategy.market}`; $<HTMLSelectElement>("frequency").value = currentStrategy.frequency === "分钟" ? "1m" : "1d";
    job = null; previewJob = null; selected = null; clearTimeout(previewTimer); resetResult(); setWorktab("code");
  } catch (reason) { showError(errorMessage(reason)); }
}
function markDirty() { dirty = true; $("save-state").textContent = "未保存"; $("save-state").hidden = false; $("save-state").classList.add("unsaved"); }
async function saveStrategy() {
  if (!currentStrategy) return; const payload = {...currentStrategy, code: getStrategyCode()};
  currentStrategy = await api<Strategy>(`/api/strategies/${currentStrategy.id}`, {method: "PUT", body: JSON.stringify(payload)});
  dirty = false; $("save-state").hidden = true; $("save-state").classList.remove("unsaved");
}
function resetResult() {
  $("status").textContent = "尚未开始"; $("result-name").textContent = "等待运行"; $<HTMLProgressElement>("progress").value = 0; $("progress-text").textContent = "";
  $("status").className = "status"; $("result-period").textContent = "尚未选择回测区间"; $("result-environment").textContent = "—"; $("chart-summary").textContent = "每日收盘后的账户净值";
  $("demo-warning").hidden = true;
  document.querySelectorAll<HTMLElement>("[data-performance]").forEach(element=>{element.textContent="—"}); $("result-duration").textContent = "—"; $("result-elapsed").textContent = "耗时 —";
  $<HTMLButtonElement>("cancel-button").hidden = true; $<HTMLButtonElement>("export-button").disabled = true; $<HTMLButtonElement>("create-simulation-button").disabled = true; emptyChart("运行策略后，在这里查看累计收益。", "chart"); emptyChart("暂无日收益数据", "daily-return-chart"); emptyChart("暂无成交", "trade-chart");
  ["weekly-return-bars","weekly-return-distribution","monthly-return-bars","monthly-return-distribution","daily-return-bars","daily-return-distribution","weekly-return-heatmap","monthly-return-heatmap"].forEach(id=>emptyChart("暂无收益数据",id));$("return-analysis-count").textContent="0 个交易日";
  emptyChart("编译后显示临时回放曲线", "workspace-chart"); $("workspace-return").textContent = "—"; $("workspace-chart-caption").textContent = "编译后显示"; $("workspace-run-status").textContent = "尚未编译"; $("workspace-log").textContent = "编译后显示临时回放日志，不生成正式报告。";
  $("detail-content").replaceChildren(node("p", "hint", "运行回测后查看明细。"));
}
function emptyChart(message: string, target = "chart") { const div = node("div", "empty"); div.append(node("strong", "", message)); $(target).replaceChildren(div); }

function svgChart(target: string, label: string, height: number) {
  const namespace = "http://www.w3.org/2000/svg", container = $(target), svg = document.createElementNS(namespace, "svg"), width = container.clientWidth || 1000, canvasHeight = container.clientHeight || height;
  svg.setAttribute("viewBox", `0 0 ${width} ${canvasHeight}`); svg.setAttribute("role", "img"); svg.setAttribute("aria-label", label);
  const make = (name: string, attrs: Record<string, string | number>, text?: string) => { const item = document.createElementNS(namespace, name); Object.entries(attrs).forEach(([key, value]) => item.setAttribute(key, String(value))); if (text !== undefined) item.textContent = text; svg.append(item); return item; };
  container.replaceChildren(svg); return {svg, make, width, height: canvasHeight};
}
type SvgMake = (name: string, attrs: Record<string, string | number>, text?: string) => SVGElement;
function verticalChartGrid(make: SvgMake, left: number, right: number, top: number, bottom: number, divisions = 5) {
  for (let index = 0; index < divisions; index++) {
    const ratio = divisions === 1 ? 0 : index / (divisions - 1);
    make("line", {x1:left+(right-left)*ratio,y1:top,x2:left+(right-left)*ratio,y2:bottom,
      stroke:"#dbe3ed","stroke-width":1,"data-chart-grid":"vertical"});
  }
}
function workspaceChart(rows: BacktestResult["equity_curve"], run: Job | null = previewJob || job) {
  if(!rows.length&&!tradingDates(run).length){emptyChart("正在等待交易日数据","workspace-chart");return}
  const {svg,make,width,height}=svgChart("workspace-chart","编译预览收益曲线",240),left=48,right=width-14,top=18,bottom=height-30,scale=fixedDateScale(left,right,run),strategy=rows.map(row=>Number(row.net_value)-1),benchmark=rows.map(row=>row.benchmark_net_value===undefined?null:Number(row.benchmark_net_value)-1),all=[...strategy,...benchmark.filter((value):value is number=>value!==null)],low=Math.min(0,...all),high=Math.max(0,...all),padding=Math.max((high-low)*.12,.003),minimum=low-padding,maximum=high+padding,y=(value:number)=>bottom-(value-minimum)/(maximum-minimum)*(bottom-top);
  verticalChartGrid(make,left,right,top,bottom);for(let index=0;index<4;index++){const value=minimum+(maximum-minimum)*index/3;make("line",{x1:left,y1:y(value),x2:right,y2:y(value),stroke:"#dbe3ed","stroke-width":1,"data-chart-grid":"horizontal"});make("text",{x:left-7,y:y(value)+4,"text-anchor":"end","font-size":10,fill:"#8592a5"},`${fmt(value*100,1)}%`)}
  const ticks=Math.min(5,scale.dates.length);for(let index=0;index<ticks;index++){const ratio=ticks===1?0:index/(ticks-1),date=scale.dateAt(ratio);make("text",{x:scale.x(date),y:height-9,"text-anchor":index===0?"start":index===ticks-1?"end":"middle","font-size":10,fill:"#8592a5"},date)}
  const draw=(values:Array<number|null>,color:string)=>{let started=false,path="";values.forEach((value,index)=>{if(value===null)return;path+=`${started?" L":"M"} ${scale.x(rows[index].date)} ${y(value)}`;started=true});if(path)make("path",{d:path,fill:"none",stroke:color,"stroke-width":1.8,"stroke-linejoin":"round"})};draw(benchmark,"#7f9fbd");draw(strategy,"#e85c57");
  if(!rows.length)return;
  const guide=make("line",{x1:left,y1:top,x2:left,y2:bottom,stroke:"#7b8798","stroke-dasharray":"3 3",opacity:0}),overlay=make("rect",{x:left,y:top,width:right-left,height:bottom-top,fill:"transparent"}),tooltip=node("div","chart-tooltip chart-tooltip-detail");$("workspace-chart").append(tooltip);overlay.addEventListener("pointermove",event=>{const index=nearestRowIndex(event,svg,rows,width,left,right,scale),px=scale.x(rows[index].date);guide.setAttribute("x1",String(px));guide.setAttribute("x2",String(px));guide.setAttribute("opacity","1");showChartTooltip(tooltip,px,y(strategy[index]),width,height,`<strong>${rows[index].date}</strong><span><i class="strategy-dot"></i>策略收益：${fmt(strategy[index]*100,2)}%</span><span><i class="benchmark-dot"></i>基准收益：${benchmark[index]===null?"—":fmt(benchmark[index]!*100,2)+"%"}</span>`)});overlay.addEventListener("pointerleave",()=>{guide.setAttribute("opacity","0");tooltip.classList.remove("visible")});
}
function tradingDates(run: Job | null = job): string[] {
  return run?.preview?.trading_dates || run?.result?.equity_curve.map(row=>row.date) || run?.preview?.equity_curve.map(row=>row.date) || [];
}
function fixedDateScale(left: number, right: number, run: Job | null = job) {
  return tradingAxis(tradingDates(run), left, right);
}
let axisCache: {job:Job|null; start:number; end:number; axis:ReturnType<typeof tradingAxis>} | undefined;
function resultDateBounds() {
  if(!axisCache || axisCache.job!==job || axisCache.start!==chartWindow.start || axisCache.end!==chartWindow.end)
    axisCache={job,start:chartWindow.start,end:chartWindow.end,axis:tradingAxis(tradingDates(),0,1,chartWindow)};
  return axisCache.axis;
}
function resultDateScale(left:number,right:number){return tradingAxis(resultDateBounds().dates,left,right,chartWindow)}
function resultDateVisible(date:string){return resultDateBounds().visible(date)}
function visibleTradingDays(){const bounds=resultDateBounds();return bounds.endIndex-bounds.startIndex+1}
function syncChartRangeControl(){
  if(!isStrategyPage)return;const control=$("chart-range-control"),start=$<HTMLButtonElement>("chart-range-start"),end=$<HTMLButtonElement>("chart-range-end"),bounds=resultDateBounds(),startLabel=bounds.start,endLabel=bounds.end;control.style.setProperty("--range-left",`${chartWindow.start*100}%`);control.style.setProperty("--range-right",`${(1-chartWindow.end)*100}%`);start.setAttribute("aria-valuemin","0");start.setAttribute("aria-valuemax",String(Math.round(chartWindow.end*1000)));start.setAttribute("aria-valuenow",String(Math.round(chartWindow.start*1000)));start.setAttribute("aria-valuetext",startLabel);end.setAttribute("aria-valuemin",String(Math.round(chartWindow.start*1000)));end.setAttribute("aria-valuemax","1000");end.setAttribute("aria-valuenow",String(Math.round(chartWindow.end*1000)));end.setAttribute("aria-valuetext",endLabel);
}
function renderChartRangePreview(){
  if(!isStrategyPage)return;const rows=job?.result?.equity_curve||job?.preview?.equity_curve||[],svg=document.getElementById("chart-range-preview") as unknown as SVGSVGElement,key=`${job?.id||""}:${rows.length}:${rows.at(-1)?.net_value||""}`;if(key===chartRangePreviewKey)return;chartRangePreviewKey=key;svg.replaceChildren();if(!rows.length)return;const namespace="http://www.w3.org/2000/svg",values=rows.map(row=>Number(row.net_value)),low=Math.min(...values),high=Math.max(...values),spread=Math.max(high-low,.0001),x=fixedDateScale(0,1000).x,y=(value:number)=>31-(value-low)/spread*26,points=extremaIndices(values,1000).map((index,offset)=>`${offset?"L":"M"} ${x(rows[index].date).toFixed(2)} ${y(values[index]).toFixed(2)}`).join(" "),firstX=x(rows[0].date).toFixed(2),lastX=x(rows.at(-1)!.date).toFixed(2),area=document.createElementNS(namespace,"path"),line=document.createElementNS(namespace,"path");area.setAttribute("d",`M ${firstX} 35 ${points} L ${lastX} 35 Z`);area.setAttribute("class","chart-range-preview-area");line.setAttribute("d",points);line.setAttribute("class","chart-range-preview-line");svg.append(area,line);
}
function nearestRowIndex(event: PointerEvent, svg: SVGSVGElement, rows: BacktestResult["equity_curve"], width: number, left: number, right: number, scale: ReturnType<typeof fixedDateScale>) {
  const bounds=svg.getBoundingClientRect(),svgX=(event.clientX-bounds.left)/bounds.width*width,stamp=Date.parse(scale.dateAt((svgX-left)/(right-left)));
  return nearestDateIndex(rows, stamp);
}
function showChartTooltip(tooltip: HTMLElement, px: number, py: number, width: number, height: number, html: string) {
  tooltip.innerHTML=html;tooltip.style.left=`${Math.max(7,Math.min(93,px/width*100))}%`;tooltip.style.top=`${Math.max(12,Math.min(94,py/height*100))}%`;tooltip.classList.add("visible");
}
function chart(rows: BacktestResult["equity_curve"], metrics?: BacktestResult["metrics"], trades: Row[] = []) {
  const visibleRows=rows.filter(row=>resultDateVisible(row.date)),{svg, make, width, height} = svgChart("chart", "策略累计收益曲线", 330), left = 58, right = width - 15, top = 20, bottom = height - 38, scale = resultDateScale(left, right);
  const values = visibleRows.map(row => Number(row.net_value) - 1), benchmarks=visibleRows.map(row=>row.benchmark_net_value===undefined?null:Number(row.benchmark_net_value)-1),excess=visibleRows.map(row=>row.excess_net_value===undefined?null:Number(row.excess_net_value)-1),all=[...(chartSeriesVisibility.strategy?values:[]),...(chartSeriesVisibility.benchmark?benchmarks.filter((value):value is number=>value!==null):[]),...(chartSeriesVisibility.excess?excess.filter((value):value is number=>value!==null):[])],transform=(value:number)=>chartScaleMode==="log"?Math.log(Math.max(1e-6,1+value)):value,inverse=(value:number)=>chartScaleMode==="log"?Math.exp(value)-1:value,key = `${job?.id || "empty"}:${chartScaleMode}`, range = chartRanges.get(key) || {low: transform(-.05), high: transform(.05)};
  if (all.length) { const observedLow = Math.min(0, ...all.map(transform)), observedHigh = Math.max(0, ...all.map(transform)), padding = Math.max((observedHigh - observedLow) * .12, .002); range.low = Math.min(range.low, observedLow - padding); range.high = Math.max(range.high, observedHigh + padding); chartRanges.set(key, range); }
  const y = (value: number) => bottom - (transform(value) - range.low) / (range.high - range.low) * (bottom - top);
  if (metrics?.max_drawdown_start && metrics.max_drawdown_end && resultDateVisible(metrics.max_drawdown_start) && resultDateVisible(metrics.max_drawdown_end)) { const startX=scale.x(metrics.max_drawdown_start),endX=scale.x(metrics.max_drawdown_end);make("rect",{x:startX,y:top,width:Math.max(2,endX-startX),height:bottom-top,fill:"#edf3fb"});const days=new Set(rows.filter(row=>row.date>=metrics.max_drawdown_start!&&row.date<=metrics.max_drawdown_end!).map(row=>row.date)).size;make("text",{x:(startX+endX)/2,y:34,"text-anchor":"middle","font-size":12,"font-weight":550,fill:"#718096"},`最大回撤区间 · ${days} 个交易日`); }
  verticalChartGrid(make,left,right,top,bottom);for (let index = 0; index < 5; index++) { const axisValue = range.low + (range.high-range.low)*index/4,value=inverse(axisValue),py=bottom-(axisValue-range.low)/(range.high-range.low)*(bottom-top); make("line", {x1:left,y1:py,x2:right,y2:py,stroke:"#dbe3ed","stroke-width":1,"data-chart-grid":"horizontal"}); make("text", {x:left-9,y:py+4,"text-anchor":"end","font-size":12,"font-weight":500,fill:"#718096"}, `${fmt(value*100,1)}%`); }
  make("line", {x1:left,y1:y(0),x2:right,y2:y(0),stroke:"#aab4c2","stroke-dasharray":"4 4"});
  const tickCount=Math.min(5,visibleTradingDays());for(let index=0;index<tickCount;index++){const ratio=tickCount===1?0:index/(tickCount-1),date=scale.dateAt(ratio),px=scale.x(date);make("text",{x:px,y:height-10,"text-anchor":index===0?"start":index===tickCount-1?"end":"middle","font-size":12,"font-weight":500,fill:"#718096"},date);}
  if (!visibleRows.length) return;
  const series=[{key:"benchmark" as const,values:benchmarks,color:"#7f9fbd"},{key:"strategy" as const,values,color:"#e85c57"},{key:"excess" as const,values:excess,color:"#75a17e"}].filter(item=>chartSeriesVisibility[item.key]);for(const item of series){let drawing=false;const points=extremaIndices(item.values,Math.ceil(width*2)).map(index=>{const value=item.values[index];if(value===null){drawing=false;return ""}const command=drawing?"L":"M";drawing=true;return `${command} ${scale.x(visibleRows[index].date)} ${y(value)}`}).join(" ");if(points)make("path",{d:points,fill:"none",stroke:item.color,"stroke-width":1.25,"stroke-linejoin":"round","data-series":item.key});}
  const tradeDays=new Map<string,{buy:number;sell:number}>();for(const trade of trades){const date=String(trade.timestamp).slice(0,10);if(!resultDateVisible(date))continue;const day=tradeDays.get(date)||{buy:0,sell:0},amount=Number(trade.price)*Number(trade.quantity);day[trade.side==="buy"?"buy":"sell"]+=amount;tradeDays.set(date,day);}
  const guide=make("line",{x1:left,y1:top,x2:left,y2:bottom,stroke:"#8a97a9","stroke-dasharray":"3 3",opacity:0}),markers=series.map(item=>make("circle",{cx:left,cy:top,r:4,fill:item.color,stroke:"#fff","stroke-width":2,opacity:0})),overlay=make("rect",{x:left,y:top,width:right-left,height:bottom-top,fill:"transparent"}),tooltip=node("div","chart-tooltip chart-tooltip-detail");$("chart").append(tooltip);
  overlay.addEventListener("pointermove",event=>{const index=nearestRowIndex(event,svg,visibleRows,width,left,right,scale),row=visibleRows[index],originalIndex=nearestDateIndex(rows,Date.parse(row.date)),px=scale.x(row.date),py=y(values[index]),previous=originalIndex?Number(rows[originalIndex-1].net_value):1,daily=Number(row.net_value)/previous-1,day=tradeDays.get(row.date)||{buy:0,sell:0},seriesLines=[chartSeriesVisibility.benchmark?`<span><i class="benchmark-dot"></i>基准收益：${benchmarks[index]===null?"—":fmt(benchmarks[index]! *100,2)+"%"}</span>`:"",chartSeriesVisibility.strategy?`<span><i class="strategy-dot"></i>策略收益：${fmt(values[index]*100,2)}%</span>`:"",chartSeriesVisibility.excess?`<span><i class="excess-dot"></i>超额收益：${excess[index]===null?"—":fmt(excess[index]!*100,2)+"%"}</span>`:""].join("");guide.setAttribute("x1",String(px));guide.setAttribute("x2",String(px));guide.setAttribute("opacity","1");series.forEach((item,seriesIndex)=>{const value=item.values[index];if(value===null){markers[seriesIndex].setAttribute("opacity","0");return}markers[seriesIndex].setAttribute("cx",String(px));markers[seriesIndex].setAttribute("cy",String(y(value)));markers[seriesIndex].setAttribute("opacity","1")});showChartTooltip(tooltip,px,py,width,height,`<strong>${row.date}</strong>${seriesLines}<span>当日盈亏：${fmt(daily*100,2)}%</span><span class="buy-text">当日买入：${fmt(day.buy)}</span><span class="sell-text">当日卖出：${fmt(day.sell)}</span>`)});overlay.addEventListener("pointerleave",()=>{guide.setAttribute("opacity","0");markers.forEach(marker=>marker.setAttribute("opacity","0"));tooltip.classList.remove("visible")});
}
function dailyReturnChart(rows: BacktestResult["equity_curve"]) {
  const entries=rows.map((row,index)=>({row,value:index?Number(row.net_value)/Number(rows[index-1].net_value)-1:Number(row.net_value)-1})).filter(item=>resultDateVisible(item.row.date)),visibleRows=entries.map(item=>item.row),values=entries.map(item=>item.value),{svg,make,width,height}=svgChart("daily-return-chart","每日收益",130), left=58,right=width-15,axis=height/2,amplitude=height/2-17,scale=resultDateScale(left,right),key=job?.id||"empty",limit=Math.max(dailyReturnLimits.get(key)||.01,...values.map(Math.abs));dailyReturnLimits.set(key,limit);const y=(value:number)=>axis-value/limit*amplitude,barWidth=Math.max(.8,(right-left)/visibleTradingDays()*.72);
  verticalChartGrid(make,left,right,5,height-5);for(const ratio of [.25,.75])make("line",{x1:left,y1:height*ratio,x2:right,y2:height*ratio,stroke:"#dbe3ed","data-chart-grid":"horizontal"});make("line",{x1:left,y1:axis,x2:right,y2:axis,stroke:"#aeb8c7"}); extremaIndices(values,Math.ceil(width*2)).forEach(index=>{const value=values[index],px=scale.x(visibleRows[index].date),py=y(value);const bar=make("rect",{x:px-barWidth/2,y:Math.min(axis,py),width:barWidth,height:Math.max(1,Math.abs(py-axis)),fill:value>=0?"#e95a55":"#4fbd64"}); const title=document.createElementNS("http://www.w3.org/2000/svg","title");title.textContent=`${visibleRows[index].date} ${fmt(value*100,2)}%`;bar.append(title)}); make("text",{x:left-9,y:13,"text-anchor":"end","font-size":11,"font-weight":500,fill:"#718096"},`${fmt(limit*100,1)}%`);make("text",{x:left-9,y:height-6,"text-anchor":"end","font-size":11,"font-weight":500,fill:"#718096"},`-${fmt(limit*100,1)}%`);
  if(!visibleRows.length)return;const guide=make("line",{x1:left,y1:5,x2:left,y2:height-5,stroke:"#7b8798","stroke-dasharray":"3 3",opacity:0}),overlay=make("rect",{x:left,y:0,width:right-left,height,fill:"transparent"}),tooltip=node("div","chart-tooltip chart-tooltip-detail");$("daily-return-chart").append(tooltip);overlay.addEventListener("pointermove",event=>{const index=nearestRowIndex(event,svg,visibleRows,width,left,right,scale),px=scale.x(visibleRows[index].date);guide.setAttribute("x1",String(px));guide.setAttribute("x2",String(px));guide.setAttribute("opacity","1");showChartTooltip(tooltip,px,y(values[index]),width,height,`<strong>${visibleRows[index].date}</strong><span>当日收益：${fmt(values[index]*100,2)}%</span><span>收盘权益：${visibleRows[index].equity?fmt(visibleRows[index].equity):"—"}</span>`)});overlay.addEventListener("pointerleave",()=>{guide.setAttribute("opacity","0");tooltip.classList.remove("visible")});
}
function tradeChart(trades: Row[]) {
  trades=trades.filter(trade=>resultDateVisible(String(trade.timestamp).slice(0,10)));const {svg,make,width,height}=svgChart("trade-chart","每日成交金额",130),left=58,right=width-15,axis=(height-22)/2,scale=resultDateScale(left,right);
  const days=new Map<string,{buy:number;sell:number}>();
  for (const trade of trades) { const date=String(trade.timestamp).slice(0,10),amount=Number(trade.price)*Number(trade.quantity),day=days.get(date)||{buy:0,sell:0}; if(trade.side==="buy")day.buy+=amount;else day.sell+=amount;days.set(date,day); }
  const maximum=Math.max(1,...[...days.values()].flatMap(day=>[day.buy,day.sell])),barWidth=Math.max(.8,Math.min(12,(right-left)/visibleTradingDays()*.65));
  verticalChartGrid(make,left,right,3,height-18);for(const ratio of [.25,.75])make("line",{x1:left,y1:(height-22)*ratio,x2:right,y2:(height-22)*ratio,stroke:"#dbe3ed","data-chart-grid":"horizontal"});make("line",{x1:left,y1:axis,x2:right,y2:axis,stroke:"#b7c0cd"});
  for(const [date,day] of days) for(const side of ["buy","sell"] as const) { if(!day[side])continue;const barHeight=(axis-12)*day[side]/maximum,bar=make("rect",{x:scale.x(date)-barWidth/2,y:side==="buy"?axis-barHeight:axis,width:barWidth,height:barHeight,fill:side==="buy"?"#e95a55":"#4d8dd9"});const title=document.createElementNS("http://www.w3.org/2000/svg","title");title.textContent=`${date} ${side==="buy"?"买入":"卖出"} ${fmt(day[side])} 元`;bar.append(title); }
  const bounds=resultDateBounds();make("text",{x:left,y:height-4,"font-size":12,"font-weight":500,fill:"#718096"},bounds.start);make("text",{x:right,y:height-4,"text-anchor":"end","font-size":12,"font-weight":500,fill:"#718096"},bounds.end);
  if(!trades.length)make("text",{x:(left+right)/2,y:axis-12,"text-anchor":"middle","font-size":13,"font-weight":550,fill:"#718096"},job?.status==="completed"?"暂无成交":"等待成交结果");
  const dates=(job?.result?.equity_curve||job?.preview?.equity_curve||[]).map(row=>row.date).filter(resultDateVisible);if(!dates.length)return;const rows=dates.map(date=>({date,net_value:"1"})),guide=make("line",{x1:left,y1:3,x2:left,y2:height-8,stroke:"#7b8798","stroke-dasharray":"3 3",opacity:0}),overlay=make("rect",{x:left,y:0,width:right-left,height,fill:"transparent"}),tooltip=node("div","chart-tooltip chart-tooltip-detail");$("trade-chart").append(tooltip);overlay.addEventListener("pointermove",event=>{const index=nearestRowIndex(event,svg,rows,width,left,right,scale),date=dates[index],day=days.get(date)||{buy:0,sell:0},px=scale.x(date);guide.setAttribute("x1",String(px));guide.setAttribute("x2",String(px));guide.setAttribute("opacity","1");showChartTooltip(tooltip,px,axis,width,height,`<strong>${date}</strong><span class="buy-text">买入金额：${fmt(day.buy)}</span><span class="sell-text">卖出金额：${fmt(day.sell)}</span><span>成交总额：${fmt(day.buy+day.sell)}</span>`)});overlay.addEventListener("pointerleave",()=>{guide.setAttribute("opacity","0");tooltip.classList.remove("visible")});
}
function liveTradeRows(totals: Job["live_trade_totals"] = []): Row[] {
  const trades: Row[] = [];
  for (const row of totals || []) {
    if (row.buy > 0) trades.push({timestamp: `${row.date}T09:30:00+08:00`, side: "buy", price: row.buy, quantity: 1});
    if (row.sell > 0) trades.push({timestamp: `${row.date}T15:00:00+08:00`, side: "sell", price: row.sell, quantity: 1});
  }
  return trades;
}
function renderResultCharts(result: BacktestResult) { syncChartRangeControl();renderChartRangePreview();chart(result.equity_curve, result.metrics, result.trades); dailyReturnChart(result.equity_curve); tradeChart(result.trades); }

function dailyReturns(rows: BacktestResult["equity_curve"]): ReturnPoint[] {
  let previous=1;
  return rows.map(row=>{const current=Number(row.net_value),value=previous?current/previous-1:0;previous=current;return{date:row.date,value}});
}
function periodReturns(rows: ReturnPoint[], period: "week"|"month"): ReturnPoint[] {
  const grouped=new Map<string,{date:string;growth:number}>();
  for(const row of rows){
    const stamp=new Date(`${row.date}T00:00:00Z`);let key=row.date.slice(0,7),label=key;
    if(period==="week"){const weekday=(stamp.getUTCDay()+6)%7;stamp.setUTCDate(stamp.getUTCDate()-weekday);label=stamp.toISOString().slice(0,10);key=label;}
    const group=grouped.get(key)||{date:period==="week"?row.date:label,growth:1};group.growth*=1+row.value;grouped.set(key,group);
  }
  return [...grouped.values()].map(group=>({date:group.date,value:group.growth-1}));
}
function returnBarChart(target:string,points:ReturnPoint[],label:string,benchmark:ReturnPoint[]=[]){
  const rangeTarget=$(`${target}-range`),shortcutTarget=$(`${target}-shortcuts`);if(!points.length){emptyChart("暂无收益数据",target);rangeTarget.hidden=true;rangeTarget.replaceChildren();shortcutTarget.replaceChildren();return}
  const allPoints=points,rangeKey=`${job?.id||"empty"}:${target}`,window=periodChartWindows.get(rangeKey)||{start:0,end:1},startIndex=Math.min(allPoints.length-1,Math.floor(window.start*allPoints.length+1e-9)),endIndex=Math.max(startIndex+1,Math.min(allPoints.length,Math.ceil(window.end*allPoints.length-1e-9)));points=allPoints.slice(startIndex,endIndex);
  const {svg,make,width,height}=svgChart(target,label,250),left=50,right=width-12,top=18,bottom=height-34,values=[...points.map(point=>point.value),...benchmark.slice(startIndex,endIndex).map(point=>point.value)],minimum=Math.min(0,...values),maximum=Math.max(0,...values),spread=Math.max(maximum-minimum,.001),y=(value:number)=>bottom-(value-minimum)/spread*(bottom-top),zero=y(0),barWidth=Math.max(1,Math.min(16,(right-left)/points.length*.7));
  verticalChartGrid(make,left,right,top,bottom);for(let index=0;index<4;index++){const value=minimum+spread*index/3;make("line",{x1:left,y1:y(value),x2:right,y2:y(value),stroke:"#dbe3ed","data-chart-grid":"horizontal"});make("text",{x:left-7,y:y(value)+4,"text-anchor":"end","font-size":11,fill:"#718096"},`${fmt(value*100,1)}%`)}
  const tooltip=node("div","chart-tooltip chart-tooltip-detail");$(target).append(tooltip);
  points.forEach((point,index)=>{
    const x=left+(index+.5)/points.length*(right-left),base=benchmark[startIndex+index],paired=base!==undefined,bw=paired?barWidth/2:barWidth;
    const series=paired?[{value:point.value,color:"#e85c57",offset:-bw},{value:base.value,color:"#7f9fbd",offset:0}]:[{value:point.value,color:point.value>=0?"#e85c57":"#49a86b",offset:-bw/2}];
    for(const item of series)make("rect",{x:x+item.offset,y:Math.min(zero,y(item.value)),width:bw,height:Math.max(1,Math.abs(zero-y(item.value))),fill:item.color});
    const hit=make("rect",{x:left+index/points.length*(right-left),y:top,width:(right-left)/points.length,height:bottom-top,fill:"transparent"});
    hit.addEventListener("pointermove",()=>showChartTooltip(tooltip,x,y(point.value),width,height,`<strong>${point.date}</strong><span>策略收益：${fmt(point.value*100,2)}%</span>${base?`<span>基准收益：${fmt(base.value*100,2)}%</span><span>超额收益：${fmt(((1+point.value)/(1+base.value)-1)*100,2)}%</span>`:""}`));hit.addEventListener("pointerleave",()=>tooltip.classList.remove("visible"));
  });
  const ticks=Math.min(5,points.length);for(let index=0;index<ticks;index++){const pointIndex=Math.round(index*(points.length-1)/Math.max(1,ticks-1)),x=left+(pointIndex+.5)/points.length*(right-left);make("text",{x,y:height-10,"text-anchor":index===0?"start":index===ticks-1?"end":"middle","font-size":10,fill:"#718096"},points[pointIndex].date)}
  renderPeriodChartRange(target,allPoints,label,window,benchmark);
}
function renderPeriodChartRange(target:string,points:ReturnPoint[],label:string,window:{start:number;end:number},benchmark:ReturnPoint[]=[]){
  const control=$(`${target}-range`),shortcuts=$(`${target}-shortcuts`);control.hidden=false;control.replaceChildren();shortcuts.replaceChildren();const track=node("div","return-range-track"),preview=document.createElementNS("http://www.w3.org/2000/svg","svg"),leftMask=node("div","return-range-mask left"),rightMask=node("div","return-range-mask right"),selection=node("div","return-range-selection"),startHandle=node("button","return-range-handle start"),endHandle=node("button","return-range-handle end");preview.setAttribute("viewBox","0 0 1000 34");preview.setAttribute("preserveAspectRatio","none");preview.setAttribute("aria-hidden","true");startHandle.setAttribute("type","button");endHandle.setAttribute("type","button");startHandle.setAttribute("aria-label",`${label}范围开始`);endHandle.setAttribute("aria-label",`${label}范围结束`);selection.append(startHandle,endHandle);track.append(preview,leftMask,rightMask,selection);control.append(track);
  const namespace="http://www.w3.org/2000/svg",maximum=Math.max(.0001,...points.map(point=>Math.abs(point.value))),barWidth=Math.max(1,920/points.length*.7);points.forEach((point,index)=>{const x=(index+.5)/points.length*1000,height=Math.max(1,Math.abs(point.value)/maximum*14),bar=document.createElementNS(namespace,"rect");bar.setAttribute("x",String(x-barWidth/2));bar.setAttribute("y",String(point.value>=0?17-height:17));bar.setAttribute("width",String(barWidth));bar.setAttribute("height",String(height));bar.setAttribute("class",point.value>=0?"gain":"loss");preview.append(bar)});const axis=document.createElementNS(namespace,"line");axis.setAttribute("x1","0");axis.setAttribute("x2","1000");axis.setAttribute("y1","17");axis.setAttribute("y2","17");axis.setAttribute("class","axis");preview.prepend(axis);
  const rangeKey=`${job?.id||"empty"}:${target}`,minimumRange=1/points.length;let drag:null|{mode:"start"|"end"|"move";pointerId:number;originX:number;start:number;end:number}=null;
  const update=(start:number,end:number)=>{window.start=Math.max(0,Math.min(start,end-minimumRange));window.end=Math.min(1,Math.max(end,start+minimumRange));periodChartWindows.set(rangeKey,{...window});control.style.setProperty("--period-left",`${window.start*100}%`);control.style.setProperty("--period-right",`${(1-window.end)*100}%`);const startIndex=Math.min(points.length-1,Math.floor(window.start*points.length+1e-9)),endIndex=Math.max(startIndex,Math.min(points.length-1,Math.ceil(window.end*points.length-1e-9)-1));startHandle.setAttribute("aria-valuetext",points[startIndex].date);endHandle.setAttribute("aria-valuetext",points[endIndex].date)};update(window.start,window.end);
  const choices=target.startsWith("daily")?[["近30日",30],["近90日",90],["近1年",252]] as const:target.startsWith("weekly")?[["近20周",20],["近52周",52]] as const:[["近12月",12],["近36月",36]] as const;
  for(const [text,count] of [...choices,["全部",points.length] as const]){const button=node("button","",text);button.setAttribute("type","button");button.title=`显示${text}${text==="全部"?"":"的数据"}`;const expectedStart=Math.max(0,1-count/points.length);button.classList.toggle("active",Math.abs(window.start-expectedStart)<1/points.length/2&&Math.abs(window.end-1)<.0001);button.onclick=()=>{update(expectedStart,1);returnBarChart(target,points,label,benchmark)};shortcuts.append(button)}
  const begin=(mode:"start"|"end"|"move",event:PointerEvent)=>{event.preventDefault();event.stopPropagation();drag={mode,pointerId:event.pointerId,originX:event.clientX,start:window.start,end:window.end};track.setPointerCapture(event.pointerId)};startHandle.onpointerdown=event=>begin("start",event);endHandle.onpointerdown=event=>begin("end",event);selection.onpointerdown=event=>begin("move",event);track.onpointerdown=event=>{if(event.button!==0)return;const bounds=track.getBoundingClientRect(),span=window.end-window.start,center=Math.max(0,Math.min(1,(event.clientX-bounds.left)/bounds.width)),start=Math.max(0,Math.min(1-span,center-span/2));update(start,start+span);begin("move",event)};
  track.onpointermove=event=>{if(!drag||event.pointerId!==drag.pointerId)return;const delta=(event.clientX-drag.originX)/Math.max(1,track.getBoundingClientRect().width);if(drag.mode==="start")update(Math.min(drag.end-minimumRange,Math.max(0,drag.start+delta)),drag.end);else if(drag.mode==="end")update(drag.start,Math.max(drag.start+minimumRange,Math.min(1,drag.end+delta)));else{const span=drag.end-drag.start,start=Math.max(0,Math.min(1-span,drag.start+delta));update(start,start+span)}};const finish=(event:PointerEvent)=>{if(!drag||event.pointerId!==drag.pointerId)return;drag=null;if(track.hasPointerCapture(event.pointerId))track.releasePointerCapture(event.pointerId);returnBarChart(target,points,label,benchmark)};track.onpointerup=finish;track.onpointercancel=finish;
  const keyMove=(side:"start"|"end",event:KeyboardEvent)=>{const step=Math.max(minimumRange,event.shiftKey?.1:.02);let value=side==="start"?window.start:window.end;if(event.key==="ArrowLeft")value-=step;else if(event.key==="ArrowRight")value+=step;else if(event.key==="Home")value=side==="start"?0:window.start+minimumRange;else if(event.key==="End")value=side==="start"?window.end-minimumRange:1;else return;event.preventDefault();side==="start"?update(value,window.end):update(window.start,value);returnBarChart(target,points,label,benchmark)};startHandle.onkeydown=event=>keyMove("start",event);endHandle.onkeydown=event=>keyMove("end",event);
}
function returnDistribution(target:string,points:ReturnPoint[],label:string){
  if(!points.length){emptyChart("暂无收益数据",target);return}
  const values=points.map(point=>point.value),observedMin=Math.min(...values),observedMax=Math.max(...values),padding=Math.max((observedMax-observedMin)*.05,.0005),minimum=observedMin-padding,maximum=observedMax+padding,bins=12,widthPer=(maximum-minimum)/bins,counts=Array.from({length:bins},()=>0);values.forEach(value=>counts[Math.min(bins-1,Math.max(0,Math.floor((value-minimum)/widthPer)))]++);
  const {make,width,height}=svgChart(target,label,250),left=48,right=width-12,top=18,bottom=height-38,maximumCount=Math.max(1,...counts),barWidth=(right-left)/bins;
  verticalChartGrid(make,left,right,top,bottom);for(let index=0;index<4;index++){const count=Math.round(maximumCount*index/3),y=bottom-(bottom-top)*index/3;make("line",{x1:left,y1:y,x2:right,y2:y,stroke:"#dbe3ed","data-chart-grid":"horizontal"});make("text",{x:left-7,y:y+4,"text-anchor":"end","font-size":11,fill:"#718096"},String(count))}
  const tooltip=node("div","chart-tooltip chart-tooltip-detail");$(target).append(tooltip);counts.forEach((count,index)=>{const x=left+index*barWidth+2,h=(bottom-top)*count/maximumCount,from=minimum+index*widthPer,to=from+widthPer,bar=make("rect",{x,y:bottom-h,width:Math.max(1,barWidth-4),height:h,fill:"#6f96d7"});bar.addEventListener("pointermove",()=>showChartTooltip(tooltip,x+barWidth/2,bottom-h,width,height,`<strong>${fmt(from*100,2)}% 至 ${fmt(to*100,2)}%</strong><span>${count} 次</span>`));bar.addEventListener("pointerleave",()=>tooltip.classList.remove("visible"));});
  make("text",{x:left,y:height-10,"font-size":10,fill:"#718096"},`${fmt(minimum*100,1)}%`);make("text",{x:right,y:height-10,"text-anchor":"end","font-size":10,fill:"#718096"},`${fmt(maximum*100,1)}%`);
}
function periodReturnHeatmap(targetId:string,points:ReturnPoint[],period:"week"|"month"){
  if(!points.length){emptyChart("暂无收益数据",targetId);return}
  const isoWeekInfo=(dateString:string)=>{const date=new Date(`${dateString}T00:00:00Z`);date.setUTCDate(date.getUTCDate()+4-(date.getUTCDay()||7));const year=date.getUTCFullYear(),start=new Date(Date.UTC(year,0,1)),week=Math.ceil((((date.getTime()-start.getTime())/86400000)+1)/7);return{year:String(year),week}};
  const target=$(targetId),pointYear=(point:ReturnPoint)=>period==="week"?isoWeekInfo(point.date).year:point.date.slice(0,4),years=[...new Set(points.map(pointYear))].sort((left,right)=>right.localeCompare(left)),periodCount=period==="week"?53:12,matrix=new Map<string,ReturnPoint>(),annualReturns=new Map<string,number>();
  for(const point of points){const position=period==="week"?isoWeekInfo(point.date).week:Number(point.date.slice(5,7));matrix.set(`${pointYear(point)}:${position}`,point)}
  for(const year of years){const yearlyPoints=points.filter(point=>pointYear(point)===year);annualReturns.set(year,yearlyPoints.reduce((growth,point)=>growth*(1+point.value),1)-1)}
  const periodMaximum=Math.max(.0001,...points.map(point=>Math.abs(point.value))),annualMaximum=Math.max(.0001,...[...annualReturns.values()].map(value=>Math.abs(value))),grid=node("div","period-heatmap-grid");
  target.classList.toggle("weekly-period-heatmap",period==="week");target.classList.toggle("monthly-period-heatmap",period==="month");target.style.removeProperty("height");target.replaceChildren();grid.style.setProperty("--heatmap-years",String(years.length));grid.style.minWidth=`${94+years.length*112}px`;grid.setAttribute("role","table");grid.setAttribute("aria-label",period==="week"?"按年份和周次排列的周收益":"按年份和月份排列的月收益");
  grid.append(node("div","period-heatmap-corner",period==="week"?"周次":"月份"));years.forEach(year=>grid.append(node("div","period-heatmap-year",`${year}年`)));
  const heatColor=(value:number,maximum:number)=>{const level=.42+.58*Math.sqrt(Math.min(1,Math.abs(value)/maximum)),light=value>0?[246,218,220]:[213,235,221],dark=value>0?[174,20,34]:[7,112,58];return`rgb(${light.map((channel,index)=>Math.round(channel+(dark[index]-channel)*level)).join(", ")})`};
  const appendCell=(label:string,point:ReturnPoint|undefined,maximum:number,isAnnual=false)=>{const value=point?.value,cell=node("div",`period-heatmap-cell${isAnnual?" annual":""}`);cell.setAttribute("role","cell");if(value===undefined){cell.textContent="—";cell.classList.add("missing");grid.append(cell);return}if(period==="week"&&!isAnnual)cell.append(node("small","period-heatmap-date",point?.date.slice(5).replace("-","/")||""));cell.append(node("span","period-heatmap-value",`${fmt(value*100,2)}%`));if(value>0)cell.classList.add("gain");else if(value<0)cell.classList.add("loss");else cell.classList.add("flat");cell.style.backgroundColor=value===0?"#eef1f4":heatColor(value,maximum);cell.title=`${label}${point?.date?`，首个交易日 ${point.date}`:""}：${value>=0?"+":""}${fmt(value*100,2)}%`;grid.append(cell)};
  for(let position=1;position<=periodCount;position++){const rowLabel=period==="week"?`W${position}`:`${position}月`;grid.append(node("div","period-heatmap-label",rowLabel));for(const year of years){const point=matrix.get(`${year}:${position}`);appendCell(`${year}年 ${rowLabel}`,point,periodMaximum)}}
  grid.append(node("div","period-heatmap-label annual","年度"));for(const year of years){const value=annualReturns.get(year);appendCell(`${year}年度`,value===undefined?undefined:{date:year,value},annualMaximum,true)}target.append(grid)
}
type AnalysisMode="strategy"|"benchmark"|"excess";
let analysisMode:AnalysisMode="strategy";
function analysisReturnSeries(rows:BacktestResult["equity_curve"]){
  const strategy=dailyReturns(rows),available=rows.length>0&&rows.every(row=>row.benchmark_net_value!==undefined&&Number.isFinite(Number(row.benchmark_net_value))&&Number(row.benchmark_net_value)>0);
  if(!available)return {strategy,benchmark:[] as ReturnPoint[],excess:[] as ReturnPoint[],available};
  const benchmark=dailyReturns(rows.map(row=>({...row,net_value:row.benchmark_net_value!})));
  const excess=strategy.map((point,index)=>({date:point.date,value:(1+point.value)/(1+benchmark[index].value)-1}));
  return {strategy,benchmark,excess,available};
}
function renderReturnAnalysis(result?:BacktestResult){
  const series=analysisReturnSeries(result?.equity_curve||[]);
  if(!series.available)analysisMode="strategy";
  $("return-analysis-count").textContent=`${series.strategy.length} 个交易日`;
  $("return-analysis-benchmark").textContent=result?.benchmark?.symbol?`基准：${result.benchmark.symbol}${series.available?"":" · 暂无完整基准数据"}`:"未设置基准";
  document.querySelectorAll<HTMLButtonElement>("[data-return-mode]").forEach(button=>{button.disabled=button.dataset.returnMode!=="strategy"&&!series.available;button.classList.toggle("active",button.dataset.returnMode===analysisMode);button.setAttribute("aria-pressed",String(button.dataset.returnMode===analysisMode));button.onclick=()=>{analysisMode=button.dataset.returnMode as AnalysisMode;renderReturnAnalysis(job?.result)}});
  document.querySelectorAll<HTMLElement>(".return-comparison-legend").forEach(legend=>legend.hidden=!series.available);
  const selected=series[analysisMode],label={strategy:"策略",benchmark:"基准",excess:"超额"}[analysisMode];
  for(const period of ["week","month"] as const){
    const prefix=period==="week"?"weekly":"monthly",title=period==="week"?"周":"月",points=periodReturns(selected,period);
    returnBarChart(`${prefix}-return-bars`,periodReturns(series.strategy,period),`${title}收益柱状图`,periodReturns(series.benchmark,period));
    returnDistribution(`${prefix}-return-distribution`,points,`${label}${title}收益分布图`);
    periodReturnHeatmap(`${prefix}-return-heatmap`,points,period);
  }
  returnDistribution("daily-return-distribution",selected,`${label}日收益分布图`);
  returnBarChart("daily-return-bars",series.strategy,"日收益柱状图",series.benchmark);
  document.querySelectorAll<HTMLElement>("[data-analysis-heading]").forEach(heading=>heading.textContent=`${label}${heading.dataset.analysisHeading}`);
}
function calculatePreviewMetrics(rows: BacktestResult["equity_curve"]): BacktestResult["metrics"] {
  const values=rows.map(row=>Number(row.net_value)), returns=values.slice(1).map((value,index)=>value/values[index]-1), mean=returns.length?returns.reduce((sum,value)=>sum+value,0)/returns.length:0;
  const volatility=returns.length>1?Math.sqrt(returns.reduce((sum,value)=>sum+(value-mean)**2,0)/returns.length):0; let peak=1, peakDate=rows[0]?.date, drawdown=0, drawdownStart=peakDate, drawdownEnd=peakDate;
  rows.forEach((row,index)=>{if(values[index]>peak){peak=values[index];peakDate=row.date}const current=(peak-values[index])/peak;if(current>drawdown){drawdown=current;drawdownStart=peakDate;drawdownEnd=row.date}});
  const periods=Math.max(returns.length,1), total=(values.at(-1)??1)-1;
  return {total_return:total,annualized_return:(values.at(-1)??1)**(252/periods)-1,annualized_volatility:volatility*Math.sqrt(252),sharpe:volatility?mean/volatility*Math.sqrt(252):0,positive_day_rate:returns.length?returns.filter(value=>value>0).length/returns.length:0,max_drawdown:drawdown,max_drawdown_start:drawdownStart,max_drawdown_end:drawdownEnd,trade_count:0,trading_days:rows.length};
}
function table<T extends Row>(container: HTMLElement, columns: TableColumn<T>[], rows: T[]) {
  container.replaceChildren(); if (!rows.length) { container.append(node("p", "hint", "暂无记录")); return; }
  const tableElement = node("table"), head = node("thead"), headerRow = node("tr"); columns.forEach(([title]) => headerRow.append(node("th", "", title))); head.append(headerRow); tableElement.append(head);
  const body = node("tbody");
  for (const row of rows) { const rowElement = node("tr"); for (const [, value] of columns) { const cell = node("td"), result = value(row); if (result instanceof Node) cell.append(result); else cell.textContent = result === null || result === undefined ? "—" : String(result); rowElement.append(cell); } body.append(rowElement); }
  tableElement.append(body); container.append(tableElement);
}
const detailExpansion=new Map<string,boolean>();
function positionHistoryTable(target: HTMLElement, history: NonNullable<BacktestResult["position_history"]>) {
  target.replaceChildren();const tableElement=node("table","position-history-table"),head=node("thead"),header=node("tr");
  ["展开/收起","日期","持仓数量","总资产","现金","持仓市值","累计盈亏"].forEach(title=>header.append(node("th","",title)));head.append(header);tableElement.append(head);const body=node("tbody");
  const days=[...history].reverse(),defaultOpen=days.find(day=>day.positions.length)?.date;
  for(const day of days){
    const summary=node("tr","position-day-row"),detailRow=node("tr","position-day-detail"),toggle=node("button","position-toggle","▸");let expanded=false,drawDetail:(()=>void)|undefined;toggle.type="button";summary.tabIndex=0;const setExpanded=(value:boolean)=>{expanded=value;detailExpansion.set(`${job?.id}:positions:${day.date}`,value);if(value)drawDetail?.();detailRow.hidden=!value;toggle.textContent=value?"▾":"▸";toggle.setAttribute("aria-label",`${value?"收起":"展开"} ${day.date} 持仓`);summary.setAttribute("aria-expanded",String(value))};setExpanded(detailExpansion.get(`${job?.id}:positions:${day.date}`)??day.date===defaultOpen);toggle.onclick=event=>{event.stopPropagation();setExpanded(!expanded)};summary.onclick=()=>setExpanded(!expanded);summary.onkeydown=event=>{if(event.key==="Enter"||event.key===" "){event.preventDefault();setExpanded(!expanded)}};
    const cells:[Node|string, string, string, string, string, string, string]=[toggle,day.date,`${day.positions.length} 只`,day.equity?fmt(day.equity):"—",day.cash?fmt(day.cash):"—",day.market_value?fmt(day.market_value):"—",day.total_pnl?fmt(day.total_pnl):"—"];
    cells.forEach(value=>{const cell=node("td");value instanceof Node?cell.append(value):cell.textContent=value;summary.append(cell)});body.append(summary);
    const detailCell=node("td");detailCell.colSpan=7;const inner=node("div","position-detail-inner");drawDetail=()=>{if(!inner.childElementCount)table(inner,[["代码 / 名称",row=>securityLabel(row)],["数量",row=>row.quantity],["可卖",row=>row.sellable],["成本价",row=>fmt(row.average_cost,4)],["收盘价",row=>fmt(row.price,4)],["市值",row=>fmt(row.market_value)],["浮动盈亏",row=>fmt(row.unrealized_pnl)]],day.positions)};if(expanded)drawDetail();detailCell.append(inner);detailRow.append(detailCell);body.append(detailRow);
  }
  tableElement.append(body);target.append(tableElement);
}
function tradeHistoryTable(target:HTMLElement,trades:Row[]){
  target.replaceChildren();if(!trades.length){target.append(node("p","hint","暂无记录"));return}
  const groups=new Map<string,Row[]>();for(const trade of trades){const date=String(trade.timestamp).slice(0,10),rows=groups.get(date)||[];rows.push(trade);groups.set(date,rows)}
  const dates=[...groups.keys()].sort((left,right)=>right.localeCompare(left)),tableElement=node("table","position-history-table trade-history-table"),head=node("thead"),header=node("tr");
  ["展开/收起","日期","成交笔数","买入金额","卖出金额","费用","平仓盈亏"].forEach(title=>header.append(node("th","",title)));head.append(header);tableElement.append(head);const body=node("tbody");
  dates.forEach((date,dateIndex)=>{const rows=groups.get(date)!,summary=node("tr","position-day-row"),detailRow=node("tr","position-day-detail"),toggle=node("button","position-toggle","▸");let expanded=false;toggle.type="button";
    const setExpanded=(value:boolean)=>{expanded=value;detailExpansion.set(`${job?.id}:trades:${date}`,value);detailRow.hidden=!value;toggle.textContent=value?"▾":"▸";toggle.setAttribute("aria-label",`${value?"收起":"展开"} ${date} 成交`);summary.setAttribute("aria-expanded",String(value))};setExpanded(detailExpansion.get(`${job?.id}:trades:${date}`)??dateIndex===0);toggle.onclick=event=>{event.stopPropagation();setExpanded(!expanded)};summary.tabIndex=0;summary.onclick=()=>setExpanded(!expanded);summary.onkeydown=event=>{if(event.key==="Enter"||event.key===" "){event.preventDefault();setExpanded(!expanded)}};
    const buys=rows.filter(row=>row.side==="buy"),sells=rows.filter(row=>row.side==="sell"),amount=(values:Row[])=>values.reduce((sum,row)=>sum+Number(row.price)*Number(row.quantity),0),fees=rows.reduce((sum,row)=>sum+tradeFees(row),0),pnl=sells.reduce((sum,row)=>sum+Number(row.realized_pnl||0),0),cells:[Node|string,string,string,string,string,string,string]=[toggle,date,`${rows.length} 笔`,fmt(amount(buys)),fmt(amount(sells)),fmt(fees),fmt(pnl)];
    cells.forEach(value=>{const cell=node("td");value instanceof Node?cell.append(value):cell.textContent=value;summary.append(cell)});body.append(summary);
    const detailCell=node("td");detailCell.colSpan=7;const inner=node("div","position-detail-inner");table(inner,[["时间",row=>marketTime(row.timestamp)],["代码 / 名称",row=>securityLabel(row)],["操作",row=>row.side==="buy"?"买入":"卖出"],["成交价",row=>fmt(row.price,3)],["成交数量",row=>row.side==="sell"?`-${row.quantity}`:row.quantity],["成交金额",row=>fmt(Number(row.price)*Number(row.quantity))],["费用",row=>fmt(tradeFees(row))],["平仓盈亏",row=>row.side==="sell"&&row.realized_pnl!==undefined?fmt(row.realized_pnl):"—"]],rows);detailCell.append(inner);detailRow.append(detailCell);body.append(detailRow);
  });tableElement.append(body);target.append(tableElement);
}
function warningText(run: Job | null) {
  const entries = run?.result?.warnings as Array<{time:string;message:string}> | undefined;
  return entries?.length ? entries.map(row=>`${marketTimestamp(row.time)}  ${row.message}`).join("\n") : run?.warning_console || "暂无警告日志";
}
function detail() {
  const target = $("detail-content"), result = job?.result;
  if(result?.lazy_details || job?.live_details) { void remoteDetail(); return; }
  const toolbar=$("detail-date-toolbar"),startInput=$<HTMLInputElement>("detail-date-start"),endInput=$<HTMLInputElement>("detail-date-end");
  if (activeTab === "logs") {
    toolbar.hidden=true;
    const normal=[...(result?.logs||[]).map(entry=>`${marketTimestamp(entry.time)}  ${entry.message}`),job?.console||""].filter(Boolean);
    const errors=[job?.error_console||"",job?.error||""].filter(Boolean);
    $("result-detail-count").textContent=`${logMode==="warning"?((result?.warnings as unknown[] | undefined)?.length||0):logMode==="normal"?normal.length:errors.length} 条记录`;
    const tabs=node("div","log-tabs"),normalButton=node("button",logMode==="normal"?"active":"","正常日志"),errorButton=node("button",logMode==="error"?"active":"","错误日志");
    normalButton.setAttribute("type","button");errorButton.setAttribute("type","button");normalButton.onclick=()=>{logMode="normal";detail()};errorButton.onclick=()=>{logMode="error";detail()};const warningButton=node("button",logMode==="warning"?"active":"","警告日志");warningButton.onclick=()=>{logMode="warning";detail()};tabs.append(normalButton,warningButton,errorButton);
    const pre=node("pre",`result-log ${logMode==="error"?"error-log":""}`);pre.textContent=logMode==="warning"?warningText(job):(logMode==="normal"?normal:errors).join("\n")||`暂无${logMode==="normal"?"正常":"错误"}日志`;
    target.replaceChildren(tabs,pre);return;
  }
  const history=result?.position_history?.length?result.position_history:(result?[{date:job?.end||"",positions:result.account.positions,equity:result.account.equity,cash:result.account.cash,total_pnl:result.account.total_pnl,market_value:result.account.market_value}]:[]);
  if(activeTab==="positions"){toolbar.hidden=true;$("result-detail-count").textContent=`${history.length} 个交易日`;positionHistoryTable(target,history);return;}
  toolbar.hidden=false;startInput.min=job?.start||"";startInput.max=job?.end||"";endInput.min=job?.start||"";endInput.max=job?.end||"";startInput.value=tradeDateStart;endInput.value=tradeDateEnd;
  const trades=(result?.trades||[]).filter(row=>{const date=String(row.timestamp).slice(0,10);return(!tradeDateStart||date>=tradeDateStart)&&(!tradeDateEnd||date<=tradeDateEnd)});$("result-detail-count").textContent=`${trades.length} 笔成交`;$("detail-date-summary").textContent=tradeDateStart||tradeDateEnd?`${tradeDateStart||job?.start} 至 ${tradeDateEnd||job?.end}`:"全部日期";
  tradeHistoryTable(target,trades);
}
function renderWorkspace() {
  const run=previewJob||job;if(!run)return;const rows=run.result?.equity_curve||run.preview?.equity_curve||[],latest=rows.at(-1),progress=run.progress||{};
  workspaceChart(rows,run);$("workspace-run-status").textContent=previewJob?(run.status==="completed"?"预览完成":states[run.status]||run.status):(run.status==="completed"?"报告已生成":states[run.status]||run.status);$("workspace-chart-caption").textContent=`${run.start} — ${run.end}${run.result?.benchmark?.symbol?` · ${run.result.benchmark.symbol}`:""}`;
  const totalReturn=latest?Number(latest.net_value)-1:null;$("workspace-return").textContent=totalReturn===null?"—":`${totalReturn>=0?"+":""}${fmt(totalReturn*100,2)}%`;$("workspace-return").className=totalReturn===null?"":totalReturn>=0?"positive":"negative";
  const normal=[...(run.live_logs || run.result?.logs||[]).map(entry=>`${marketTimestamp(entry.time)}  ${entry.message}`)];if(run.status==="running")normal.push(`[引擎] ${progress.stage==="loading"?"准备数据":"回放交易日"} ${progress.completed||0}/${progress.total||"—"} ${progress.date||""}`);if(run.console?.trim())normal.push(run.console.trim());
  const errors=[run.error_console||"",run.error||""].filter(Boolean);$("workspace-log").textContent=logMode==="warning"?warningText(run):(logMode==="normal"?normal:errors).filter(Boolean).join("\n")||`暂无${logMode==="normal"?"正常":"错误"}日志。`;
  $("workspace-log").classList.toggle("error",logMode==="error");document.querySelectorAll<HTMLButtonElement>("[data-workspace-log]").forEach(button=>button.classList.toggle("active",button.dataset.workspaceLog===logMode));
}
let elapsedJob: Job | null=null, elapsedReceived=0;
function renderElapsed() {
  const target=document.getElementById("result-elapsed");
  if(!target)return;
  if(job!==elapsedJob){elapsedJob=job;elapsedReceived=performance.now()}
  const stored=Number(job?.elapsed_seconds);
  if(!job||!Number.isFinite(stored)){target.textContent="耗时 —";return}
  const seconds=Math.max(0,Math.floor(stored+(job.status==="running"?(performance.now()-elapsedReceived)/1000:0)));
  const hours=Math.floor(seconds/3600),minutes=Math.floor(seconds%3600/60);
  target.textContent=`耗时 ${hours?hours+"小时 ":""}${minutes||hours?minutes+"分 ":""}${seconds%60}秒`;
  const timing=job.progress;
  if(timing?.preparation_seconds!==undefined){
    const extra=job.status==="running"?(performance.now()-elapsedReceived)/1000:0;
    const prep=timing.preparation_seconds+(timing.stage==="loading"?extra:0);
    const replay=(timing.replay_seconds||0)+(timing.stage==="running"?extra:0);
    target.textContent+=` · 准备 ${prep.toFixed(1)}秒 · 回放 ${replay.toFixed(1)}秒`;
  }
}
setInterval(()=>{if(!document.hidden&&job?.status==="running")renderElapsed()},1000);
function render() {
  renderElapsed();
  if (!job) return; $("status").textContent = simulationId ? simulationStatus : states[job.status] || job.status; $("status").className = `status ${job.status}`; $("result-name").textContent = job.name.replace(/\s*·\s*\d{4}-\d{2}-\d{2}\s*至\s*\d{4}-\d{2}-\d{2}\s*$/,"");
  syncChartRangeControl();
  $("result-period").textContent = `${job.start} — ${job.end}`; $("result-environment").textContent = `${job.frequency === "1m" ? "1 分钟" : "日线"}${job.source === "demo" ? " · 合成测试行情（非真实）" : ""}`; $("demo-warning").hidden = job.source !== "demo";
  const progress = job.progress || {}; $<HTMLProgressElement>("progress").value = job.status === "completed" ? 1 : Math.min(1, (progress.completed || 0) / (progress.total || 1));
  $("progress-text").textContent = job.status === "running" && progress.total ? `${progress.stage === "loading" ? "准备数据" : "回放交易日"} ${progress.completed}/${progress.total} ${progress.detail || progress.date || ""}` : "";
  $<HTMLButtonElement>("cancel-button").hidden = job.status !== "running"; $<HTMLButtonElement>("export-button").disabled = !job.result; $<HTMLButtonElement>("create-simulation-button").disabled = !job.result || job.status !== "completed";
  const result = job.result, previewRows = job.preview?.equity_curve || [], metrics = result?.metrics || (previewRows.length ? calculatePreviewMetrics(previewRows) : undefined), percent = (value?: string | number) => value === undefined || value === null ? "—" : `${fmt(Number(value) * 100)}%`;
  const displayMetrics=result?.performance || performanceMetrics(result?.equity_curve || previewRows, result?.trades);
  document.querySelectorAll<HTMLElement>("[data-performance]").forEach(element=>{
    const value=displayMetrics[element.dataset.performance!];
    element.textContent=value==null||!Number.isFinite(value)?"—":element.dataset.format==="percent"?fmt(value*100,2)+"%":fmt(value,2);
  });
  $("result-duration").textContent=metrics?.trading_days?String(metrics.trading_days)+" 个交易日":"—";
  if(result)$("chart-summary").textContent=String(result.equity_curve.length)+" 个交易日"+(result.benchmark?.symbol?" · 基准 "+result.benchmark.symbol:" · 未设置基准");
  if (!$( "result-overview").hidden && !$( "results-pane").hidden) {
  if (result) renderResultCharts(result);
  else if (previewRows.length && metrics) { const liveTrades=liveTradeRows(job.live_trade_totals);renderChartRangePreview();chart(previewRows,metrics,liveTrades); dailyReturnChart(previewRows); tradeChart(liveTrades); $("chart-summary").textContent=`已回放 ${previewRows.length} / ${progress.total || "—"} 个交易日`; }
  else { chart([], undefined); dailyReturnChart([]); tradeChart([]); } } if(job.status==="completed"&&!$<HTMLElement>("result-returns").hidden)renderReturnAnalysis(result);if(!$( "result-details").hidden)detail(); if(!simulationId&&!$( "code-pane").hidden)renderWorkspace();
}
async function selectRun(id: string) {
  if(chartWindowJob!==id){chartWindow={start:0,end:1};chartWindowJob=id}selected = id; clearTimeout(timer); const current = await api<Job>(`/api/runs/${id}?view=summary`); if (selected !== id) return; if(job !== current) { job = current; render(); }
  if (job.status === "running") {
    timer = setTimeout(() => selectRun(id).catch(reason => showError(errorMessage(reason))), document.hidden ? 1000 : 100);
  } else { await loadStrategies(); await loadHistory(); }
}
async function selectPreview(id:string){
  clearTimeout(previewTimer);const current=await api<Job>(`/api/previews/${id}`);if(previewJob?.id!==id)return;if(previewJob!==current){previewJob=current;renderWorkspace();}
  const button=$<HTMLButtonElement>("compile-button");
  if(current.status==="running")previewTimer=setTimeout(()=>selectPreview(id).catch(reason=>{button.disabled=false;$("workspace-run-status").textContent="预览失败";$("workspace-log").textContent=errorMessage(reason)}),document.hidden ? 1000 : 100);
  else button.disabled=false;
}
async function loadHistory() {
  if (!currentStrategy) return; const rows = (await api<RunSummary[]>("/api/runs")).filter(item => item.strategy_id === currentStrategy!.id);
  table<RunSummary>($("history"), [["名称", row => row.name], ["品种 / 市场", row => `股票 / ${row.market || "A股"}`], ["数据", row => row.source === "demo" ? "合成测试（非真实）" : "真实数据"], ["频率", row => row.frequency], ["区间", row => `${row.start} — ${row.end}`], ["状态", row => states[row.status] || row.status], ["创建时间", row => new Date(row.created_at).toLocaleString("zh-CN")], ["操作", row => { const button = node("button", "secondary", "查看"); button.onclick = () => { setWorktab("results"); selectRun(row.id).catch(reason => showError(errorMessage(reason))); }; return button; }]], rows);
}

if (isStrategyPage) {
  document.querySelectorAll<HTMLButtonElement>("[data-chart-axis]").forEach(button=>{
    const mode=button.dataset.chartAxis as ChartScaleMode;button.classList.toggle("active",mode===chartScaleMode);button.setAttribute("aria-pressed",String(mode===chartScaleMode));
    button.onclick=()=>{chartScaleMode=mode;try{localStorage.setItem("quantstone.chartScale",mode)}catch{}document.querySelectorAll<HTMLButtonElement>("[data-chart-axis]").forEach(item=>{const selected=item.dataset.chartAxis===mode;item.classList.toggle("active",selected);item.setAttribute("aria-pressed",String(selected))});if(job)render()};
  });
  const rangeTrack=$("chart-range-track"),rangeSelection=$("chart-range-selection"),rangeStart=$<HTMLButtonElement>("chart-range-start"),rangeEnd=$<HTMLButtonElement>("chart-range-end"),minimumRange=.01;
  let rangeDrag:null|{mode:"start"|"end"|"move";pointerId:number;originX:number;start:number;end:number}=null;
  const setChartWindow=(start:number,end:number)=>{chartWindow={start:Math.max(0,Math.min(start,end-minimumRange)),end:Math.min(1,Math.max(end,start+minimumRange))};syncChartRangeControl()};
  const beginRangeDrag=(mode:"start"|"end"|"move",event:PointerEvent)=>{event.preventDefault();event.stopPropagation();rangeDrag={mode,pointerId:event.pointerId,originX:event.clientX,start:chartWindow.start,end:chartWindow.end};rangeTrack.setPointerCapture(event.pointerId)};
  rangeStart.onpointerdown=event=>beginRangeDrag("start",event);rangeEnd.onpointerdown=event=>beginRangeDrag("end",event);rangeSelection.onpointerdown=event=>beginRangeDrag("move",event);
  rangeTrack.onpointerdown=event=>{if(event.button!==0)return;const bounds=rangeTrack.getBoundingClientRect(),span=chartWindow.end-chartWindow.start,center=Math.max(0,Math.min(1,(event.clientX-bounds.left)/bounds.width)),start=Math.max(0,Math.min(1-span,center-span/2));setChartWindow(start,start+span);beginRangeDrag("move",event)};
  rangeTrack.onpointermove=event=>{if(!rangeDrag||event.pointerId!==rangeDrag.pointerId)return;const width=Math.max(1,rangeTrack.getBoundingClientRect().width),delta=(event.clientX-rangeDrag.originX)/width;if(rangeDrag.mode==="start")setChartWindow(Math.min(rangeDrag.end-minimumRange,Math.max(0,rangeDrag.start+delta)),rangeDrag.end);else if(rangeDrag.mode==="end")setChartWindow(rangeDrag.start,Math.max(rangeDrag.start+minimumRange,Math.min(1,rangeDrag.end+delta)));else{const span=rangeDrag.end-rangeDrag.start,start=Math.max(0,Math.min(1-span,rangeDrag.start+delta));setChartWindow(start,start+span)}};
  const finishRangeDrag=(event:PointerEvent)=>{if(!rangeDrag||event.pointerId!==rangeDrag.pointerId)return;rangeDrag=null;if(rangeTrack.hasPointerCapture(event.pointerId))rangeTrack.releasePointerCapture(event.pointerId);if(job)render()};rangeTrack.onpointerup=finishRangeDrag;rangeTrack.onpointercancel=finishRangeDrag;
  const rangeKey=(side:"start"|"end",event:KeyboardEvent)=>{const step=event.shiftKey?.05:.005;let value=side==="start"?chartWindow.start:chartWindow.end;if(event.key==="ArrowLeft")value-=step;else if(event.key==="ArrowRight")value+=step;else if(event.key==="Home")value=side==="start"?0:chartWindow.start+minimumRange;else if(event.key==="End")value=side==="start"?chartWindow.end-minimumRange:1;else return;event.preventDefault();if(side==="start")setChartWindow(value,chartWindow.end);else setChartWindow(chartWindow.start,value);if(job)render()};rangeStart.onkeydown=event=>rangeKey("start",event);rangeEnd.onkeydown=event=>rangeKey("end",event);
  $<HTMLFormElement>("run-form").onsubmit = async event => {
    event.preventDefault(); showError(""); $<HTMLButtonElement>("run-button").disabled = true;
    try { if (dirty) await saveStrategy(); if (!currentStrategy) throw new Error("策略尚未载入");
      const config: Row = Object.fromEntries(fields.map(key => [key, formValue(key)])); Object.assign(config, {name: `${currentStrategy.name} · ${formValue("start")} 至 ${formValue("end")}`, minute_label: "end", strategy_id: currentStrategy.id, instrument_type: currentStrategy.instrument_type, market: currentStrategy.market, strategy: getStrategyCode()});
      const created = await api<RunSummary>("/api/runs", {method: "POST", body: JSON.stringify(config)}); setWorktab("results"); await selectRun(created.id);
    } catch (reason) { showError(errorMessage(reason)); } finally { $<HTMLButtonElement>("run-button").disabled = false; }
  };
  $<HTMLButtonElement>("compile-button").onclick = async () => {
    const button = $<HTMLButtonElement>("compile-button"); button.disabled = true; showError(""); clearTimeout(previewTimer);previewJob=null;emptyChart("正在准备临时回放…","workspace-chart");$("workspace-return").textContent="—";$("workspace-run-status").textContent = "编译中"; $("workspace-log").textContent = "[编译] 正在检查策略代码…";
    try {
      const compiled=await api<CompileResult>("/api/strategies/compile", {method:"POST",body:JSON.stringify({strategy:getStrategyCode()})});
      const config:Row=Object.fromEntries(fields.map(key=>[key,formValue(key)]));Object.assign(config,{name:"编译预览",strategy_id:currentStrategy?.id,minute_label:"end",strategy:getStrategyCode(),instrument_type:currentStrategy?.instrument_type||"stock",market:currentStrategy?.market||"A股"});
      $("workspace-run-status").textContent="临时回放";$("workspace-log").textContent=`[编译] ${compiled.message}\n策略入口：${compiled.callbacks.join(", ")}\n[预览] 正在运行，不会生成回测报告。`;
      previewJob=await api<Job>("/api/previews",{method:"POST",body:JSON.stringify(config)});renderWorkspace();await selectPreview(previewJob.id);
    }
    catch (reason) { button.disabled=false;$("workspace-run-status").textContent = "编译失败"; $("workspace-log").textContent = `[编译错误] ${errorMessage(reason)}`; }
  };
  $<HTMLButtonElement>("save-strategy-button").onclick = () => { saveStrategy().catch(reason => showError(errorMessage(reason))); };
  $<HTMLButtonElement>("cancel-button").onclick = async () => { try { if (!selected) return; await api(`/api/runs/${selected}/cancel`, {method: "POST"}); await selectRun(selected); } catch (reason) { showError(errorMessage(reason)); } };
  $<HTMLButtonElement>("export-button").onclick = async () => {
    if(!job)return;const button=$<HTMLButtonElement>("export-button");button.disabled=true;
    try{await exportResultWorkbook(job)}catch(reason){showError(errorMessage(reason))}finally{button.disabled=!job.result}
  };
  const simulationDialog=$<HTMLDialogElement>("simulation-dialog"),syncSimulationFields=()=>{
    const fresh=formValue("simulation-start-mode")==="fresh",automatic=formValue("simulation-run-mode")==="auto";
    $("simulation-fresh-fields").hidden=!fresh;$("simulation-time-field").hidden=!automatic;
    $<HTMLInputElement>("simulation-initial-cash").required=fresh;
  };
  $<HTMLButtonElement>("create-simulation-button").onclick=()=>{
    if(!job?.result)return;showError("");
    $<HTMLInputElement>("simulation-name").value=`${currentStrategy?.name||job.name} · 模拟盘`;
    $<HTMLSelectElement>("simulation-start-mode").value="continue";$<HTMLSelectElement>("simulation-run-mode").value="manual";
    $<HTMLInputElement>("simulation-scheduled-time").value=job.result.simulation_schedule?.suggested_time||"18:30";
    $<HTMLInputElement>("simulation-initial-cash").value=String(job.result.account.initial_cash||formValue("initial_cash"));syncSimulationFields();simulationDialog.showModal();
  };
  $<HTMLSelectElement>("simulation-start-mode").onchange=syncSimulationFields;$<HTMLSelectElement>("simulation-run-mode").onchange=syncSimulationFields;
  $<HTMLButtonElement>("simulation-dialog-close").onclick=()=>simulationDialog.close();$<HTMLButtonElement>("simulation-dialog-cancel").onclick=()=>simulationDialog.close();
  $<HTMLFormElement>("simulation-form").onsubmit=async event=>{event.preventDefault();if(!job)return;const fresh=formValue("simulation-start-mode")==="fresh",payload:Row={source_run_id:job.id,name:formValue("simulation-name").trim(),start_mode:formValue("simulation-start-mode"),run_mode:formValue("simulation-run-mode"),scheduled_time:formValue("simulation-scheduled-time")||"18:30"};if(fresh){payload.initial_cash=formValue("simulation-initial-cash")};try{const created=await api<{id:string}>("/api/simulations",{method:"POST",body:JSON.stringify(payload)});simulationDialog.close();location.assign(`/simulations?id=${created.id}`)}catch(reason){showError(errorMessage(reason))}};
  $<HTMLButtonElement>("refresh-button").onclick = () => { loadHistory().catch(reason => showError(errorMessage(reason))); };
  $<HTMLTextAreaElement>("strategy").oninput = markDirty;
  document.addEventListener("quantstone-save", () => { saveStrategy().catch(reason => showError(errorMessage(reason))); }); document.addEventListener("quantstone-run", () => $<HTMLFormElement>("run-form").requestSubmit());
  $<HTMLAnchorElement>("back-button").onclick = event => { event.preventDefault(); if (dirty) $<HTMLDialogElement>("leave-dialog").showModal(); else location.assign("/strategies"); };
  $<HTMLAnchorElement>("result-back-button").onclick = event => { event.preventDefault(); $<HTMLAnchorElement>("back-button").click(); };
  $<HTMLButtonElement>("leave-cancel").onclick = () => $<HTMLDialogElement>("leave-dialog").close(); $<HTMLButtonElement>("leave-confirm").onclick = () => { dirty = false; location.assign("/strategies"); };
  $<HTMLDialogElement>("leave-dialog").onclick = event => { if (event.target === $("leave-dialog")) $<HTMLDialogElement>("leave-dialog").close(); };
  $<HTMLAnchorElement>("brand-home").onclick = event => { event.preventDefault(); $<HTMLAnchorElement>("back-button").click(); };
  window.addEventListener("beforeunload", event => { if (dirty) { event.preventDefault(); event.returnValue = ""; } });
}

if (!isStrategyPage) {
  const goHome = () => location.assign("/strategies"); $<HTMLAnchorElement>("brand-home").onclick = goHome; $<HTMLAnchorElement>("workspace-home").onclick = goHome;
  document.querySelectorAll<HTMLButtonElement>("[data-scope]").forEach(button => button.onclick = () => { scope = (button.dataset.scope || "all") as StrategyScope; $<HTMLSelectElement>("status-filter").value = ""; document.querySelectorAll<HTMLButtonElement>("[data-scope]").forEach(item => item.setAttribute("aria-pressed", String(item.dataset.scope === scope))); showView("strategies"); renderStrategyList(); });
  document.querySelectorAll<HTMLElement>("[data-coming]").forEach(item => item.onclick = event => { event.preventDefault(); showError("该模块将在后续版本开放。"); });
  ["strategy-search", "instrument-filter", "market-filter", "frequency-filter", "status-filter"].forEach(id => $(id).addEventListener(id === "strategy-search" ? "input" : "change", renderStrategyList));
  const dialog = $<HTMLDialogElement>("strategy-dialog");
  $<HTMLButtonElement>("new-strategy-button").onclick = () => { showError(""); $<HTMLFormElement>("strategy-form").reset(); dialog.showModal(); setTimeout(() => $<HTMLInputElement>("new-name").focus(), 0); };
  $<HTMLButtonElement>("dialog-close").onclick = () => dialog.close(); $<HTMLButtonElement>("dialog-cancel").onclick = () => dialog.close();
  $<HTMLFormElement>("strategy-form").onsubmit = async event => { event.preventDefault(); try {
    if (!exampleCode) exampleCode = (await api<{strategy: string}>("/api/example")).strategy;
    const created = await api<Strategy>("/api/strategies", {method: "POST", body: JSON.stringify({name: formValue("new-name").trim(), folder: formValue("new-folder").trim(), description: $<HTMLTextAreaElement>("new-description").value.trim(), instrument_type: formValue("new-instrument"), market: formValue("new-market"), frequency: formValue("new-frequency"), tags: formValue("new-tags").split(/[,，]/).map(tag => tag.trim()).filter(Boolean), code: exampleCode})});
    dialog.close(); await loadStrategies(); location.assign(`/strategies/${created.id}`);
  } catch (reason) { showError(errorMessage(reason)); } };
}

void (async () => { try { if (simulationId) await openSimulationReport(); else if (isStrategyPage) await openStrategy(location.pathname.split("/").pop() || ""); else { exampleCode = (await api<{strategy: string}>("/api/example")).strategy; await loadStrategies(); } } catch (reason) { showError(errorMessage(reason)); } })();
function setDetailTab(tab: DetailTab) { detailPage=1; activeTab = tab; detail(); }
const resultPageCopy: Record<string, [string, string]> = {trades:["交易明细","按日期快速查询撮合引擎产生的实际成交"],positions:["历史持仓","按交易日查看每日收盘后的证券持仓"],logs:["输出日志","策略日志、复权调整、标准输出及运行错误"]};
function showResultPage(target: string) {
  const overview = target === "overview",returns=target==="returns",performance=overview||returns; $("result-overview").hidden = !overview; $("result-returns").hidden=!returns; $("result-details").hidden = performance;$("performance-subnav").hidden=!performance;
  document.querySelectorAll<HTMLButtonElement>("[data-result-target]").forEach(item => item.classList.toggle("active", item.dataset.resultTarget === (performance?"overview":target)));
  document.querySelectorAll<HTMLButtonElement>("[data-performance-target]").forEach(item=>item.classList.toggle("active",item.dataset.performanceTarget===target));
  if(returns)requestAnimationFrame(()=>renderReturnAnalysis(job?.status==="completed"?job.result:undefined));
  else if (!overview) { const [title, description] = resultPageCopy[target] || resultPageCopy.trades; $("result-detail-title").textContent = title; $("result-detail-description").textContent = description; setDetailTab(target as DetailTab); }
  else if (job) requestAnimationFrame(render);
  scrollTo({top:0,behavior:"auto"});
}
document.querySelectorAll<HTMLButtonElement>("[data-result-target]").forEach(button => button.onclick = () => showResultPage(button.dataset.resultTarget || "overview"));
document.querySelectorAll<HTMLButtonElement>("[data-workspace-log]").forEach(button=>button.onclick=()=>{logMode=button.dataset.workspaceLog as "normal"|"warning"|"error";renderWorkspace()});
document.querySelectorAll<HTMLButtonElement>("[data-performance-target]").forEach(button=>button.onclick=()=>showResultPage(button.dataset.performanceTarget||"overview"));
document.querySelectorAll<HTMLButtonElement>("[data-chart-series]").forEach(button=>button.onclick=()=>{const key=button.dataset.chartSeries as ChartSeriesKey;chartSeriesVisibility[key]=!chartSeriesVisibility[key];button.setAttribute("aria-pressed",String(chartSeriesVisibility[key]));if(job)render()});
if(isStrategyPage){
  $<HTMLButtonElement>("detail-date-query").onclick=()=>{tradeDateStart=$<HTMLInputElement>("detail-date-start").value;tradeDateEnd=$<HTMLInputElement>("detail-date-end").value;if(tradeDateStart&&tradeDateEnd&&tradeDateStart>tradeDateEnd){[tradeDateStart,tradeDateEnd]=[tradeDateEnd,tradeDateStart]}detail();};
  $<HTMLButtonElement>("detail-date-all").onclick=()=>{tradeDateStart="";tradeDateEnd="";detail();};
}
document.querySelectorAll<HTMLButtonElement>("[data-worktab]").forEach(button => button.onclick = () => setWorktab((button.dataset.worktab || "code") as WorkTab));
let resultResizeTimer: ReturnType<typeof setTimeout> | undefined;
window.addEventListener("resize", () => { if (!isStrategyPage || !job) return; clearTimeout(resultResizeTimer); resultResizeTimer = setTimeout(()=>$("result-returns").hidden?render():renderReturnAnalysis(job?.result), 120); });

export {};


async function openSimulationReport() {
  setWorktab("results");
  const navigation = document.querySelector<HTMLElement>(".workbench-tabs")!;
  const back = $<HTMLAnchorElement>("result-back-button");
  back.textContent = "‹ 模拟盘列表"; back.href = "/simulations";
  back.onclick = () => { location.assign("/simulations"); };
  $<HTMLAnchorElement>("brand-home").onclick = () => { location.assign("/simulations"); };
  const title = node("strong", "simulation-report-title", "模拟盘");
  const form = node("form", "simulation-report-settings");
  const mode = node("select"); mode.setAttribute("aria-label", "运行模式");
  for(const [value,label] of [["manual","手工运行"],["auto","自动运行"]]) {
    const option = node("option", "", label); option.value = value; mode.append(option);
  }
  const time = node("input"); time.type = "time"; time.setAttribute("aria-label", "自动运行时间（上海时间）");
  const save = node("button", "secondary", "保存设置"); save.type = "submit";
  const catchup = node("button", "primary", "更新至最新"); catchup.type = "button";
  const cancel = node("button", "secondary", "取消运行"); cancel.type = "button"; cancel.hidden = true;
  const status = node("button", "simulation-report-status");
  const snapshotButton = $<HTMLButtonElement>("simulation-snapshot-button");
  const snapshotDialog = $<HTMLDialogElement>("simulation-snapshot-dialog");
  let snapshotCode = "";
  snapshotButton.hidden = false;
  snapshotButton.onclick = () => {
    $("simulation-snapshot-code").textContent = snapshotCode || "未保存策略代码快照。";
    snapshotDialog.showModal();
  };
  $<HTMLButtonElement>("simulation-snapshot-close").onclick = () => snapshotDialog.close();
  $<HTMLButtonElement>("simulation-snapshot-copy").onclick = async event => {
    const button = event.currentTarget as HTMLButtonElement;
    try {
      if(navigator.clipboard) await navigator.clipboard.writeText(snapshotCode);
      else {
        const temporary = node("textarea"); temporary.value = snapshotCode; temporary.style.position = "fixed"; temporary.style.opacity = "0";
        document.body.append(temporary); temporary.select(); document.execCommand("copy"); temporary.remove();
      }
      button.textContent = "已复制";
      setTimeout(() => { button.textContent = "复制代码"; }, 1200);
    } catch(reason) { showError(`复制失败：${errorMessage(reason)}`); }
  };
  snapshotDialog.onclick = event => { if(event.target === snapshotDialog) snapshotDialog.close(); };
  status.type = "button";
  status.onclick = () => { logMode = "error"; showResultPage("logs"); };
  form.append(mode,time,save,status,cancel,catchup); navigation.append(title,form);
  let editing = false, signature = "";
  mode.onchange = () => { editing = true; time.disabled = mode.value !== "auto"; };
  time.oninput = () => { editing = true; };
  const action = async (suffix: string) => {
    catchup.disabled = true;
    try { await api(`/api/simulations/${simulationId}/${suffix}`, {method:"POST"}); await refresh(); }
    catch(reason) { showError(errorMessage(reason)); catchup.disabled = false; }
  };
  cancel.onclick = () => { void action("cancel"); };
  catchup.onclick = () => { void action("catch-up"); };
  form.onsubmit = async event => {
    event.preventDefault(); save.disabled = true;
    try { await api(`/api/simulations/${simulationId}`, {method:"PUT",body:JSON.stringify({run_mode:mode.value,scheduled_time:time.value})}); editing = false; showError(""); await refresh(); }
    catch(reason) { showError(errorMessage(reason)); }
    finally { save.disabled = false; }
  };
  async function refresh() {
    clearTimeout(timer);
    try {
      const item = await api<Row>(`/api/simulations/${simulationId}?view=summary`), config = item.config || {};
      snapshotCode = String(config.strategy || "");
      $("simulation-snapshot-strategy").textContent = item.strategy_name || item.name || "—";
      $("simulation-snapshot-run").textContent = item.source_run_id || "—";
      $("simulation-snapshot-period").textContent = `${config.start || item.start_date || "—"} — ${item.source_end || config.end || "—"}`;
      title.textContent = item.name; document.title = `${item.name} · QuantStone`;
      if(!editing) { mode.value = item.run_mode; time.value = item.scheduled_time; time.disabled = mode.value !== "auto"; }
      const busy = item.status === "running" || !!item.catchup_active;
      catchup.disabled = busy; cancel.hidden = !busy;
      status.textContent = item.status === "running" ? "运行中" : item.status === "error" ? "运行失败" : "等待运行";
      if(item.catchup_active) status.textContent = `更新中 · 已完成 ${item.run_count - item.catchup_start_count} 日 · 至 ${item.last_completed_date || "尚未开始"}`;
      else if(item.catchup_state === "completed") status.textContent = `已更新 · 数据截至 ${item.last_completed_date || "—"}`;
      else if(item.catchup_state === "cancelled") status.textContent = "已取消";
      const failure = simulationFailure(item.last_error);
      if(!busy && failure) status.textContent = failure.label + " · 查看原因";
      status.disabled = busy || !failure;
      status.title = failure?.reason || "";
      simulationStatus = !busy && failure ? failure.label : status.textContent;
      showError("");
      const nextSignature = `${item.updated_at}:${item.last_job_id}:${item.status}`;
      if(signature !== nextSignature) {
        signature = nextSignature;
        job = {id:item.id,name:item.name,status:item.result?"completed":"waiting",source:config.source,
          frequency:config.frequency,start:item.start_date,end:item.last_completed_date||item.start_date,
          created_at:item.job?.created_at||item.created_at,finished_at:item.job?.finished_at,elapsed_seconds:item.job?.elapsed_seconds,result:item.result||undefined,console:item.job?.console||"",
          live_details:item.job?.status==="running"&&item.job?.live_details,live_run_id:item.job?.status==="running"?item.job?.id:undefined,live_logs:item.job?.live_logs,warning_console:item.job?.warning_console||"",error_console:item.job?.error_console||"",error:item.last_error||""};
        render();
        $("status").textContent = simulationStatus;
      }
      timer = setTimeout(refresh, busy ? 1000 : 5000);
    } catch(reason) { showError(errorMessage(reason)); timer = setTimeout(refresh,5000); }
  }
  await refresh();
}

let detailRequest = 0;
let detailPage=1;
async function remoteDetail(page=detailPage) {
  if(!job || (!job.result?.lazy_details && !job.live_details))return;
  detailPage=page;
  const request=++detailRequest, run=job, section=activeTab, mode=logMode;
  const target=$("detail-content"),toolbar=$("detail-date-toolbar");
  toolbar.hidden=false;
  $<HTMLInputElement>("detail-date-start").value=tradeDateStart;
  $<HTMLInputElement>("detail-date-end").value=tradeDateEnd;
  $("detail-date-summary").textContent=tradeDateStart||tradeDateEnd?`${tradeDateStart||run.start} 至 ${tradeDateEnd||run.end}`:"全部日期";
  if(!target.childElementCount)target.replaceChildren(node("p","hint","加载中…"));
  try {
    const prefix=run.live_run_id? `/api/runs/${run.live_run_id}`:simulationId?`/api/simulations/${simulationId}`:`/api/runs/${run.id}`;
    const params=new URLSearchParams({page:String(page),page_size:"30",start:tradeDateStart,end:tradeDateEnd});
    const data=section==="logs"&&mode!=="normal"?null:await api<{items:Row[];total:number;page:number;pages:number}>(`${prefix}/details/${section}?${params}`);
    if(request!==detailRequest||job!==run||activeTab!==section||logMode!==mode)return;
    target.replaceChildren();
    if(section==="positions")positionHistoryTable(target,[...(data?.items||[])].reverse() as NonNullable<BacktestResult["position_history"]>);
    else if(section==="trades")tradeHistoryTable(target,data?.items||[]);
    else {
      const tabs=node("div","log-tabs");
      for(const [value,label] of [["normal","正常日志"],["warning","警告日志"],["error","错误日志"]] as const){
        const button=node("button",mode===value?"active":"",label);button.type="button";
        button.onclick=()=>{logMode=value;void remoteDetail()};tabs.append(button);
      }
      const pre=node("pre",`result-log ${mode==="error"?"error-log":""}`);
      pre.textContent=mode==="warning"?warningText(run):mode==="error"?[run.error_console,run.error].filter(Boolean).join("\n")||"暂无错误日志":
        [...(data?.items||[]).map(row=>`${marketTimestamp(row.time)}  ${row.message}`),run.console||""].filter(Boolean).join("\n")||"暂无正常日志";
      target.append(tabs,pre);
    }
    $("result-detail-count").textContent=data?`${data.total} 条记录 · 本页 ${data.items.length} 条`:mode==="warning"?"警告日志":"错误日志";
    if(data){
      const pager=node("div","detail-pagination"),previous=node("button","secondary","上一页"),next=node("button","secondary","下一页");
      previous.disabled=data.page<=1;next.disabled=data.page>=data.pages;
      previous.onclick=()=>{void remoteDetail(data.page-1)};next.onclick=()=>{void remoteDetail(data.page+1)};
      pager.append(previous,node("span","",`${data.page} / ${data.pages}`),next);target.append(pager);
    }
  } catch(reason) {
    if(request===detailRequest)target.replaceChildren(node("p","hint",errorMessage(reason)));
  }
}

bindFolderCreation("strategy-folder-new","/api/strategy-folders",async()=>{scope="all";document.querySelectorAll<HTMLButtonElement>("[data-scope]").forEach(item=>item.setAttribute("aria-pressed",String(item.dataset.scope==="all")));for(const id of ["strategy-search","market-filter","frequency-filter","status-filter","instrument-filter"]) $<HTMLInputElement>(id).value="";await loadStrategies();});
