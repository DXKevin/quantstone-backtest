/** Present legacy worker tracebacks without exposing a large alert above the report. */
export function simulationFailure(error: unknown): {label: string; reason: string} | null {
  if(typeof error !== "string" || !error.trim()) return null;
  const reason = error.trim().split("\n").at(-1)!.replace(/^(?:ValueError|RuntimeError):\s*/, "");
  const waiting = /日线尚未更新|缺少当日行情|尚无已发布的下一交易日数据|交易日历尚未覆盖补跑截止日期/.test(reason);
  return {label: waiting ? "等待数据" : "运行失败", reason};
}
