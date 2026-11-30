type Point = {net_value: string | number; benchmark_net_value?: string | number};
type Trade = {side?: string; realized_pnl?: string | number | null};
export function performanceMetrics(rows: Point[], trades?: Trade[]): Record<string, number | null> {
  const result: Record<string, number | null> = {};
  if (!rows.length) return result;
  const values = rows.map(row => Number(row.net_value));
  if (values.some(value => !Number.isFinite(value) || value < 0)) return result;
  const returns = values.map((value, index) => value / (index ? values[index - 1] : 1) - 1);
  if (returns.some(value => !Number.isFinite(value))) return result;
  const mean = (items: number[]) => items.reduce((sum, value) => sum + value, 0) / items.length;
  const variance = (items: number[]) => { const avg = mean(items); return mean(items.map(value => (value - avg) ** 2)); };
  const annualized = (net: number) => { const value = net ** (252 / rows.length) - 1; return Number.isFinite(value) ? value : null; };
  const average = mean(returns), volatility = Math.sqrt(variance(returns));
  const downside = Math.sqrt(mean(returns.map(value => Math.min(value, 0) ** 2)));
  let peak = 1, drawdown = 0;
  for (const value of values) { peak = Math.max(peak, value); drawdown = Math.max(drawdown, 1 - value / peak); }
  Object.assign(result, {
    total_return: values[values.length - 1] - 1, annualized_return: annualized(values[values.length - 1]),
    max_drawdown: drawdown, positive_day_rate: returns.filter(value => value > 0).length / returns.length,
    downside_risk: downside * Math.sqrt(252),
    sortino: downside > 0 ? average / downside * Math.sqrt(252) : null,
    annualized_volatility: returns.length > 1 ? volatility * Math.sqrt(252) : null,
    sharpe: returns.length > 1 && volatility > 0 ? average / volatility * Math.sqrt(252) : null,
  });
  if (trades) {
    const sells = trades.filter(trade => trade.side === 'sell');
    if (sells.length && sells.every(trade => trade.realized_pnl != null && Number.isFinite(Number(trade.realized_pnl))))
      result.trade_win_rate = sells.filter(trade => Number(trade.realized_pnl) > 0).length / sells.length;
  }
  if (rows.some(row => row.benchmark_net_value == null || !Number.isFinite(Number(row.benchmark_net_value)) || Number(row.benchmark_net_value) <= 0)) return result;
  const benchmark = rows.map(row => Number(row.benchmark_net_value));
  const benchmarkReturns = benchmark.map((value, index) => value / (index ? benchmark[index - 1] : 1) - 1);
  result.benchmark_return = benchmark[benchmark.length - 1] - 1;
  result.benchmark_annualized_return = annualized(benchmark[benchmark.length - 1]);
  if (rows.length < 2) return result;
  const benchmarkMean = mean(benchmarkReturns), benchmarkVariance = variance(benchmarkReturns);
  if (benchmarkVariance > 0) {
    result.beta = mean(returns.map((value, index) => (value - average) * (benchmarkReturns[index] - benchmarkMean))) / benchmarkVariance;
    result.alpha = (average - result.beta * benchmarkMean) * 252;
  }
  const active = returns.map((value, index) => value - benchmarkReturns[index]), tracking = Math.sqrt(variance(active));
  result.tracking_error = tracking * Math.sqrt(252);
  result.information_ratio = tracking > 0 ? mean(active) / tracking * Math.sqrt(252) : null;
  return result;
}
