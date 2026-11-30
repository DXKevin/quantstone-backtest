import assert from 'node:assert/strict';
import {build} from 'esbuild';
const bundle=await build({entryPoints:['web/trading-axis.ts'],bundle:true,format:'esm',write:false});
const {tradingAxis}=await import('data:text/javascript;base64,'+Buffer.from(bundle.outputFiles[0].text).toString('base64'));
// Weekend followed by the National Day holiday; zero-return sessions remain present.
const dates=['2026-09-25','2026-09-28','2026-09-29','2026-09-30','2026-10-08','2026-10-09'];
const axis=tradingAxis(dates,50,550);
dates.forEach((date,index)=>{assert.equal(axis.x(date),50+100*index);assert.equal(axis.dateAt(index/5),date)});
assert.equal(axis.visible('2026-10-01'),false);
assert.equal(axis.visible('2026-09-26'),false);
// Loading more values does not move previously drawn points: domain is the full calendar.
assert.equal(tradingAxis(dates,50,550).x(dates[1]),axis.x(dates[1]));
const zoom=tradingAxis(dates,50,550,{start:.2,end:.8});
assert.equal(zoom.start,'2026-09-28');assert.equal(zoom.end,'2026-10-08');
assert.equal(zoom.x(zoom.start),50);assert.equal(zoom.x(zoom.end),550);
assert.equal(tradingAxis([],0,100).start,'');
assert.equal(tradingAxis(['2026-09-28'],0,100).dateAt(.8),'2026-09-28');
console.log('Trading-day spacing, holiday exclusion, zoom and single-session axis passed.');
