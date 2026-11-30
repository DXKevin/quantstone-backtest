/** Equal-width exchange sessions; never synthesize weekdays or holidays. */
export function tradingAxis(dates: string[], left: number, right: number, window = {start: 0, end: 1}) {
  const last = Math.max(0, dates.length - 1);
  const startIndex = Math.round(last * window.start), endIndex = Math.max(startIndex, Math.round(last * window.end));
  const indices = new Map(dates.map((date, index) => [date, index]));
  const dateAt = (ratio: number) => dates[Math.round(startIndex + Math.max(0, Math.min(1, ratio)) * (endIndex - startIndex))] || "";
  return {
    dates, startIndex, endIndex, dateAt,
    start: dateAt(0), end: dateAt(1),
    x: (date: string) => left + ((indices.get(date) ?? startIndex) - startIndex) / Math.max(1, endIndex - startIndex) * (right - left),
    visible: (date: string) => { const index = indices.get(date); return index !== undefined && index >= startIndex && index <= endIndex; },
  };
}
