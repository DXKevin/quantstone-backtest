/** Display-only sampling; metrics and tooltips keep the original values. */
export function extremaIndices(values: Array<number|null>, budget: number): number[] {
  if(values.length <= budget) return values.map((_, index) => index);
  const selected = new Set<number>([0, values.length-1]);
  const step = Math.max(1, Math.ceil(values.length / Math.max(1, Math.floor(budget/2))));
  for(let start=0; start<values.length; start+=step) {
    let low=-1, high=-1;
    for(let index=start; index<Math.min(values.length,start+step); index++) {
      const value=values[index];
      if(value===null) {
        if(index===0 || values[index-1]!==null) {selected.add(index);if(index)selected.add(index-1);}
        if(index+1<values.length && values[index+1]!==null) {selected.add(index);selected.add(index+1);}
        continue;
      }
      if(low<0 || value<values[low]!)low=index;
      if(high<0 || value>values[high]!)high=index;
    }
    if(low>=0)selected.add(low);
    if(high>=0)selected.add(high);
  }
  return [...selected].sort((a,b)=>a-b);
}
export function nearestDateIndex(rows: Array<{date:string}>, stamp: number): number {
  let low=0, high=rows.length;
  while(low<high) {
    const middle=(low+high)>>>1;
    if(Date.parse(rows[middle].date)<stamp)low=middle+1;else high=middle;
  }
  if(low===0)return 0;
  if(low>=rows.length)return rows.length-1;
  return stamp-Date.parse(rows[low-1].date)<=Date.parse(rows[low].date)-stamp?low-1:low;
}
