//! Scheduled factor detection: labels, statistics and cash-funded portfolios.
use super::{Result, batches, number, numbers, statistics, strings};
use arrow::{
    array::{Array, ArrayRef, Float64Array, Int32Array, StringArray},
    datatypes::{DataType, Field, Schema},
    record_batch::RecordBatch,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    fs::File,
    io::{self, Write},
    path::Path,
    sync::Arc,
};
type Key = (usize, usize); // symbol, calendar position
#[derive(Deserialize, Serialize)]
struct Schedule {
    entry_day: usize,
    entry_time: String,
    exit_time: String,
    holding_days: usize,
    signal_every: usize,
}
impl Schedule {
    fn exit_first(&self) -> bool {
        self.entry_time != "vwap" && self.exit_time != "vwap" && self.exit_time < self.entry_time
    }
    fn batches(&self) -> usize {
        (self.holding_days + usize::from(!self.exit_first()))
            .div_ceil(self.signal_every)
            .max(1)
    }
    fn label(&self) -> String {
        format!(
            "{} {} → 买入后第{}交易日 {}；每{}交易日建仓",
            if self.entry_day == 0 {
                "当日"
            } else {
                "次日"
            },
            self.entry_time,
            self.holding_days,
            if self.exit_time == "vwap" {
                "全天均价"
            } else {
                &self.exit_time
            },
            self.signal_every
        )
    }
}
#[derive(Deserialize)]
struct Config {
    #[serde(default)]
    prepared_path: Option<String>,
    protocol: u32,
    symbols: Vec<String>,
    calendar: Vec<String>,
    groups: usize,
    schedule: Schedule,
    return_label: String,
    suspensions: Vec<Key>,
    delistings: HashMap<String, String>,
    buy_blocks: Vec<(usize, usize, String)>,
    sell_blocks: Vec<(usize, usize, String)>,
}
fn progress(stage: &str, completed: usize, total: usize) -> Result<()> {
    println!(
        "{}",
        json!({"stage":stage,"completed":completed,"total":total})
    );
    io::stdout().flush()?;
    Ok(())
}
fn indices(batch: &RecordBatch, name: &str) -> Result<Int32Array> {
    Ok(batch
        .column_by_name(name)
        .ok_or("Missing index")?
        .as_any()
        .downcast_ref::<Int32Array>()
        .ok_or("Expected int32 index")?
        .clone())
}
fn index(col: &Int32Array, i: usize, length: usize) -> Result<usize> {
    if col.is_null(i) || col.value(i) < 0 || col.value(i) as usize >= length {
        return Err("Invalid index".into());
    }
    Ok(col.value(i) as usize)
}
struct Market {
    values: Vec<[f64; 3]>,
    symbols: usize,
}
impl Market {
    fn get(&self, s: usize, d: usize, column: usize) -> Option<f64> {
        let v = self.values[d * self.symbols + s][column];
        if v.is_nan() { None } else { Some(v) }
    }
}
#[derive(Default)]
struct Warnings {
    rows: Vec<Value>,
    locations: HashMap<Key, usize>,
}
impl Warnings {
    fn add(&mut self, c: &Config, s: usize, d: usize, reason: &str) {
        let row = json!({"date":c.calendar[d],"symbol":c.symbols[s],"reason":reason});
        if let Some(&i) = self.locations.get(&(s, d)) {
            self.rows[i] = row;
        } else {
            self.locations.insert((s, d), self.rows.len());
            self.rows.push(row);
        }
    }
}
#[derive(Clone)]
struct Holding {
    symbol: usize,
    qty: f64,
    mark: f64,
    due: usize,
}
struct Portfolio<'a> {
    c: &'a Config,
    m: &'a Market,
    susp: &'a HashSet<Key>,
    buys: &'a HashMap<Key, String>,
    sells: &'a HashMap<Key, String>,
    cash: Vec<Vec<f64>>,
    holdings: Vec<Vec<Vec<Holding>>>,
    equity: Vec<f64>,
    turnover: Vec<Value>,
    rebalances: Vec<String>,
    events: Vec<Value>,
    writeoffs: Vec<Value>,
    warnings: Warnings,
    initialized: HashSet<usize>,
    stale: usize,
    missing: usize,
    delayed: usize,
}
// CPython 3.12+ sum uses compensated addition; retain small terms in portfolio marks.
fn total(values: impl IntoIterator<Item = f64>) -> f64 {
    let (mut hi, mut lo) = (0_f64, 0_f64);
    for x in values {
        let t = hi + x;
        lo += if hi.abs() >= x.abs() {
            (hi - t) + x
        } else {
            (x - t) + hi
        };
        hi = t;
    }
    hi + lo
}
impl<'a> Portfolio<'a> {
    fn delisted(&self, s: usize, d: usize) -> bool {
        self.c
            .delistings
            .get(&self.c.symbols[s])
            .is_some_and(|date| self.c.calendar[d] >= *date)
    }
    fn event(&mut self, s: usize, d: usize, g: usize, side: &str, reason: &str) {
        self.events.push(json!({"date":self.c.calendar[d],"symbol":self.c.symbols[s],"group":g+1,"side":side,"reason":reason}));
    }
    fn sell(&mut self, d: usize, previous: &[f64]) {
        let mut amounts = vec![0.; self.c.groups];
        for (g, amount) in amounts.iter_mut().enumerate() {
            for b in 0..self.cash[g].len() {
                let mut retained = Vec::new();
                for h in std::mem::take(&mut self.holdings[g][b]) {
                    let s = h.symbol;
                    if self.delisted(s, d) {
                        self.writeoffs.push(json!({"date":self.c.calendar[d],"symbol":self.c.symbols[s],"group":g+1,"loss_nav":h.qty*h.mark}));
                        continue;
                    }
                    if d < h.due {
                        retained.push(h);
                        continue;
                    }
                    let price = self.m.get(s, d, 2);
                    if self.susp.contains(&(s, d))
                        || price.is_none()
                        || self.sells.contains_key(&(s, d))
                    {
                        if d == h.due {
                            self.delayed += 1;
                        }
                        if let Some(reason) = self.sells.get(&(s, d)) {
                            self.event(s, d, g, "sell", reason);
                        } else if price.is_none() && !self.susp.contains(&(s, d)) {
                            self.warnings.add(
                                self.c,
                                s,
                                d,
                                "指定退出行情缺失，保留持仓并锁定资金，待后续退出",
                            );
                        }
                        retained.push(h);
                    } else {
                        let value = h.qty * price.unwrap();
                        self.cash[g][b] += value;
                        *amount += value;
                    }
                }
                self.holdings[g][b] = retained;
            }
        }
        if amounts.iter().any(|&v| v != 0.) {
            self.turnover.push(json!({"date":self.c.calendar[d],"initial":false,"values":amounts.iter().zip(previous).map(|(a,p)|if *p!=0. {a/p} else {0.}).collect::<Vec<_>>()}));
        }
    }
    fn buy(&mut self, d: usize, b: usize, section: &[(usize, f64)], previous: &[f64]) {
        let mut ordered = section.to_vec();
        ordered.sort_by(|a, b| {
            a.1.partial_cmp(&b.1)
                .unwrap()
                .then_with(|| self.c.symbols[a.0].cmp(&self.c.symbols[b.0]))
        });
        let mut buckets = vec![Vec::new(); self.c.groups];
        for (i, (s, _)) in ordered.iter().enumerate() {
            buckets[i * self.c.groups / ordered.len()].push(*s);
        }
        let mut amounts = vec![0.; self.c.groups];
        for (g, bucket) in buckets.iter().enumerate() {
            let budget = self.cash[g][b];
            let allocation = if bucket.is_empty() {
                0.
            } else {
                budget / bucket.len() as f64
            };
            if allocation <= 0. {
                continue;
            }
            for &s in bucket {
                let price = self.m.get(s, d, 1);
                if self.delisted(s, d) {
                    continue;
                }
                if price.is_none() || self.susp.contains(&(s, d)) {
                    self.missing += 1;
                    if price.is_none() && !self.susp.contains(&(s, d)) {
                        self.warnings
                            .add(self.c, s, d, "买入行情缺失，跳过并保留现金");
                    }
                    continue;
                }
                if let Some(reason) = self.buys.get(&(s, d)) {
                    self.event(s, d, g, "buy", reason);
                    continue;
                }
                self.holdings[g][b].push(Holding {
                    symbol: s,
                    qty: allocation / price.unwrap(),
                    mark: price.unwrap(),
                    due: d + self.c.schedule.holding_days,
                });
                amounts[g] += allocation;
            }
            self.cash[g][b] = (budget - amounts[g]).max(0.);
        }
        self.turnover.push(json!({"date":self.c.calendar[d],"initial":!self.initialized.contains(&b),"values":amounts.iter().zip(previous).map(|(a,p)|if *p!=0. {a/p} else {0.}).collect::<Vec<_>>()}));
        self.initialized.insert(b);
        self.rebalances.push(self.c.calendar[d].clone());
    }
    fn mark(&mut self, d: usize) {
        for g in 0..self.c.groups {
            for bucket in &mut self.holdings[g] {
                for h in bucket {
                    if let Some(price) = self.m.get(h.symbol, d, 0) {
                        h.mark = price;
                    } else {
                        self.stale += 1;
                        if !self.susp.contains(&(h.symbol, d)) {
                            self.warnings.add(
                                self.c,
                                h.symbol,
                                d,
                                "持仓估值行情缺失，沿用最近有效估值",
                            );
                        }
                    }
                }
            }
            self.equity[g] = total(self.cash[g].iter().copied())
                + total(self.holdings[g].iter().flatten().map(|h| h.qty * h.mark));
        }
    }
}

pub fn run(dir: &Path) -> Result<()> {
    let c: Config = serde_json::from_reader(File::open(dir.join("engine.json"))?)?;
    if c.protocol != 1
        || !(2..=20).contains(&c.groups)
        || c.schedule.holding_days == 0
        || c.schedule.signal_every == 0
        || c.schedule.entry_day > 1
        || c.calendar.windows(2).any(|w| w[0] >= w[1])
    {
        return Err("Invalid engine configuration".into());
    }
    let mut market = Market {
        values: vec![[f64::NAN; 3]; c.symbols.len() * c.calendar.len()],
        symbols: c.symbols.len(),
    };
    progress("载入 Rust 检测行情", 0, 0)?;
    let mut prepared_buys = HashMap::new();
    let mut prepared_sells = HashMap::new();
    if let Some(path) = &c.prepared_path {
        let symbol_ids: HashMap<_, _> = c
            .symbols
            .iter()
            .enumerate()
            .map(|(i, s)| (s.as_str(), i))
            .collect();
        let day_ids: HashMap<_, _> = c
            .calendar
            .iter()
            .enumerate()
            .map(|(i, d)| (d.as_str(), i))
            .collect();
        for batch in batches(Path::new(path))? {
            let b = batch?;
            let symbols = strings(&b, "symbol")?;
            let days = strings(&b, "day")?;
            let columns = [
                numbers(&b, "close")?,
                numbers(&b, "entry")?,
                numbers(&b, "exit")?,
            ];
            let buys = b
                .column_by_name("buy")
                .ok_or("Missing buy flags")?
                .as_any()
                .downcast_ref::<arrow::array::BooleanArray>()
                .ok_or("Invalid buy flags")?;
            let sells = b
                .column_by_name("sell")
                .ok_or("Missing sell flags")?
                .as_any()
                .downcast_ref::<arrow::array::BooleanArray>()
                .ok_or("Invalid sell flags")?;
            for i in 0..b.num_rows() {
                if let (Some(&s), Some(&d)) =
                    (symbol_ids.get(symbols.value(i)), day_ids.get(days.value(i)))
                {
                    for k in 0..3 {
                        market.values[d * c.symbols.len() + s][k] =
                            number(&columns[k], i).unwrap_or(f64::NAN);
                    }
                    if buys.value(i) {
                        prepared_buys.insert((s, d), "买入时点涨停，跳过并保留现金".to_owned());
                    }
                    if sells.value(i) {
                        prepared_sells
                            .insert((s, d), "退出时段跌停，保留持仓并延期卖出".to_owned());
                    }
                }
            }
        }
    } else {
        for batch in batches(&dir.join("market.arrow"))? {
            let b = batch?;
            let symbols = indices(&b, "symbol")?;
            let days = indices(&b, "day")?;
            let columns = [
                numbers(&b, "close")?,
                numbers(&b, "entry")?,
                numbers(&b, "exit")?,
            ];
            for i in 0..b.num_rows() {
                let s = index(&symbols, i, c.symbols.len())?;
                let d = index(&days, i, c.calendar.len())?;
                for k in 0..3 {
                    market.values[d * c.symbols.len() + s][k] =
                        number(&columns[k], i).unwrap_or(f64::NAN);
                }
            }
        }
    }
    let mut sections: BTreeMap<usize, Vec<(usize, f64)>> = BTreeMap::new();
    for batch in batches(&dir.join("factors.arrow"))? {
        let b = batch?;
        let symbols = indices(&b, "symbol")?;
        let days = indices(&b, "day")?;
        let values = numbers(&b, "value")?;
        for i in 0..b.num_rows() {
            let s = index(&symbols, i, c.symbols.len())?;
            let d = index(&days, i, c.calendar.len())?;
            let value = number(&values, i).ok_or("Missing factor")?;
            if !value.is_finite() {
                return Err("Nonfinite factor".into());
            }
            sections.entry(d).or_default().push((s, value));
        }
    }
    let susp: HashSet<_> = c.suspensions.iter().copied().collect();
    let mut buys: HashMap<_, _> = c
        .buy_blocks
        .iter()
        .map(|(s, d, r)| ((*s, *d), r.clone()))
        .collect();
    let mut sells: HashMap<_, _> = c
        .sell_blocks
        .iter()
        .map(|(s, d, r)| ((*s, *d), r.clone()))
        .collect();
    buys.extend(prepared_buys);
    sells.extend(prepared_sells);
    let mut warnings = Warnings::default();
    let mut delisted = HashSet::new();
    let mut suspended = HashSet::new();
    let (mut excluded_horizon, mut excluded_prices) = (0, 0);
    let horizon = c.schedule.entry_day + c.schedule.holding_days;
    let schema = Arc::new(Schema::new(vec![
        Field::new("symbol", DataType::Utf8, false),
        Field::new("value", DataType::Float64, false),
        Field::new("future", DataType::Float64, true),
    ]));
    let mut accumulator = statistics::Accumulator::new(c.groups);
    for (i, (&d, section)) in sections.iter().enumerate() {
        if i % 20 == 0 || i + 1 == sections.len() {
            progress("计算收益标签与 Rank IC（Rust）", i + 1, sections.len())?;
        }
        if d + 1 >= c.calendar.len() {
            continue;
        }
        if d + horizon >= c.calendar.len() {
            excluded_horizon += section.len();
            continue;
        }
        let start = d + c.schedule.entry_day;
        let end = d + horizon;
        let mut futures = Vec::new();
        for &(s, _) in section {
            let first = market.get(s, start, 1);
            let last = market.get(s, end, 2);
            let value = if c
                .delistings
                .get(&c.symbols[s])
                .is_some_and(|date| c.calendar[end] >= *date)
            {
                delisted.insert((s, d));
                None
            } else if susp.contains(&(s, end)) {
                suspended.insert((s, d));
                None
            } else {
                for (date, price) in [(start, first), (end, last)] {
                    if price.is_none() && !susp.contains(&(s, date)) {
                        warnings.add(
                            &c,
                            s,
                            date,
                            "收益标签价格缺失且无当日停牌或已退市依据，暂按停牌处理，标签保留缺失",
                        );
                    }
                }
                match (first, last) {
                    (Some(f), Some(l)) if f > 0. && l > 0. => Some(l / f - 1.),
                    _ => None,
                }
            };
            if value.is_none() {
                excluded_prices += 1;
            }
            futures.push(value);
        }
        let cols: Vec<ArrayRef> = vec![
            Arc::new(StringArray::from(
                section
                    .iter()
                    .map(|(s, _)| c.symbols[*s].as_str())
                    .collect::<Vec<_>>(),
            )),
            Arc::new(Float64Array::from(
                section.iter().map(|(_, v)| *v).collect::<Vec<_>>(),
            )),
            Arc::new(Float64Array::from(futures)),
        ];
        accumulator.push(&c.calendar[d], &RecordBatch::try_new(schema.clone(), cols)?)?;
    }
    let mut result = accumulator.finish();
    if result["observations"] == 0 {
        return Err(format!(
            "没有可计算的未来{horizon}日 Rank IC；请扩大因子区间并确认后续行情已更新"
        )
        .into());
    }
    let count = c.schedule.batches();
    let first = *sections.keys().next().ok_or("No sections")?;
    let last = *sections.keys().next_back().unwrap();
    let formations: Vec<_> = (first..=last)
        .step_by(c.schedule.signal_every)
        .enumerate()
        .filter(|(_, d)| sections.contains_key(d) && d + horizon < c.calendar.len())
        .map(|(k, d)| (d, k % count))
        .collect();
    if formations.is_empty() {
        return Err("没有完整的分组持有周期".into());
    }
    let start = formations[0].0 + c.schedule.entry_day;
    let end = formations.last().unwrap().0 + horizon;
    let plans: HashMap<_, _> = formations
        .iter()
        .map(|(d, b)| (d + c.schedule.entry_day, (*d, *b)))
        .collect();
    let mut p = Portfolio {
        c: &c,
        m: &market,
        susp: &susp,
        buys: &buys,
        sells: &sells,
        cash: vec![vec![1. / count as f64; count]; c.groups],
        holdings: vec![vec![Vec::new(); count]; c.groups],
        equity: vec![1.; c.groups],
        turnover: Vec::new(),
        rebalances: Vec::new(),
        events: Vec::new(),
        writeoffs: Vec::new(),
        warnings: Warnings::default(),
        initialized: HashSet::new(),
        stale: 0,
        missing: 0,
        delayed: 0,
    };
    let mut curves = Vec::new();
    let mut returns = Vec::new();
    for d in start..=end {
        if (d - start) % 20 == 0 || d == end {
            progress("计算分批资金组合（Rust）", d - start + 1, end - start + 1)?;
        }
        let previous = p.equity.clone();
        if c.schedule.exit_first() {
            p.sell(d, &previous);
        }
        if let Some(&(signal, b)) = plans.get(&d) {
            p.buy(d, b, &sections[&signal], &previous);
        }
        if !c.schedule.exit_first() {
            p.sell(d, &previous);
        }
        p.mark(d);
        curves.push(json!({"date":c.calendar[d],"values":p.equity}));
        returns.push(json!({"date":c.calendar[d],"returns":p.equity.iter().zip(&previous).map(|(v,old)|if *old!=0. {Some(v/old-1.)} else {None}).collect::<Vec<_>>()}));
    }
    // Merge portfolio warnings into label warnings without changing insertion order.
    for row in &p.warnings.rows {
        let s = c
            .symbols
            .iter()
            .position(|s| s == row["symbol"].as_str().unwrap())
            .unwrap();
        let d = c
            .calendar
            .binary_search(&row["date"].as_str().unwrap().to_owned())
            .unwrap();
        warnings.add(&c, s, d, row["reason"].as_str().unwrap());
    }
    let regular: Vec<_> = p
        .turnover
        .iter()
        .filter(|r| r["initial"] == false)
        .collect();
    let periods = returns.len() as f64;
    let means: Vec<_> = (0..c.groups)
        .map(|g| {
            statistics::mean(
                &regular
                    .iter()
                    .map(|r| r["values"][g].as_f64().unwrap())
                    .collect::<Vec<_>>(),
            )
        })
        .collect();
    let annual_turnover: Vec<_> = (0..c.groups)
        .map(|g| {
            if regular.is_empty() {
                None
            } else {
                Some(
                    total(regular.iter().map(|r| r["values"][g].as_f64().unwrap())) * 252.
                        / periods,
                )
            }
        })
        .collect();
    let extra = json!({"methodology_version":5,"portfolio_schedule":"scheduled_cash_sleeves","schedule":c.schedule,"capital_batches":count,"label":c.schedule.label(),"label_version":2,
        "horizon":c.schedule.holding_days,"group_return_horizon":c.schedule.holding_days,"groups":c.groups,
        "group_curves":curves,"group_returns":returns,"rebalance_dates":p.rebalances,"rebalance_interval":c.schedule.signal_every,
        "group_annualized":p.equity.iter().map(|v|if *v>=0. {Some(v.powf(252./periods)-1.)} else {None}).collect::<Vec<_>>(),
        "valuation_missing_samples":p.stale,"entry_missing_samples":p.missing,"suspension_delayed_exits":p.delayed,
        "unliquidated_positions":p.holdings.iter().flatten().map(Vec::len).sum::<usize>(),
        "delisting_policy":"write_off_at_delisting","delisting_writeoffs":p.writeoffs,"delisting_missing_labels":delisted.len(),"suspension_missing_labels":suspended.len(),
        "missing_market_warnings":warnings.rows,"missing_market_policy":"assume_suspended_and_warn","trade_constraint_events":p.events,
        "trading_constraint_policy":"price_limits_cash_reserved_v1","turnover_convention":"cash_entry_exit_half_l1_excluding_each_sleeve_initial",
        "group_turnover":p.turnover,"group_turnover_mean":means,"group_turnover_annualized":annual_turnover,
        "return_label":c.return_label,"excluded_horizon":excluded_horizon,"excluded_prices":excluded_prices});
    result
        .as_object_mut()
        .unwrap()
        .extend(extra.as_object().unwrap().clone());
    serde_json::to_writer(File::create(dir.join("engine-result.json"))?, &result)?;
    Ok(())
}
