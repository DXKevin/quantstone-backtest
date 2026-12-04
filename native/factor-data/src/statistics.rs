//! Statistical kernels only. Missing-label decisions and portfolios are separate.
use super::{Result, batches, number, numbers, strings};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    fs::File,
    io::{self, Write},
    path::Path,
};

#[derive(Deserialize)]
struct Config {
    protocol: u32,
    groups: usize,
    days: Vec<String>,
}

// Error-free partial sums, matching the precision of Python statistics.fmean.
pub(crate) fn sum(values: impl IntoIterator<Item = f64>) -> f64 {
    let mut partials: Vec<f64> = Vec::new();
    for mut x in values {
        let mut i = 0;
        for j in 0..partials.len() {
            let mut y = partials[j];
            if x.abs() < y.abs() {
                std::mem::swap(&mut x, &mut y);
            }
            let hi = x + y;
            let lo = y - (hi - x);
            if lo != 0. {
                partials[i] = lo;
                i += 1;
            }
            x = hi;
        }
        partials.truncate(i);
        partials.push(x);
    }
    let mut hi = 0.;
    let mut lo = 0.;
    while let Some(y) = partials.pop() {
        let x = hi;
        hi = x + y;
        lo = y - (hi - x);
        if lo != 0. {
            break;
        }
    }
    if let Some(last) = partials.last() {
        if (lo < 0. && *last < 0.) || (lo > 0. && *last > 0.) {
            let y = lo * 2.;
            let x = hi + y;
            if y == x - hi {
                hi = x;
            }
        }
    }
    hi
}
pub(crate) fn mean(values: &[f64]) -> Option<f64> {
    if values.is_empty() {
        None
    } else {
        Some(sum(values.iter().copied()) / values.len() as f64)
    }
}
fn ranks(values: &[f64]) -> Vec<f64> {
    let mut order: Vec<usize> = (0..values.len()).collect();
    order.sort_by(|&a, &b| values[a].partial_cmp(&values[b]).unwrap());
    let mut result = vec![0.; values.len()];
    let mut start = 0;
    while start < order.len() {
        let mut end = start + 1;
        while end < order.len() && values[order[end]] == values[order[start]] {
            end += 1;
        }
        let rank = (start + 1 + end) as f64 / 2.;
        for &i in &order[start..end] {
            result[i] = rank;
        }
        start = end;
    }
    result
}
fn correlation(left: &[f64], right: &[f64]) -> Option<f64> {
    if left.len() < 2 {
        return None;
    }
    let a = ranks(left);
    let b = ranks(right);
    let ma = mean(&a).unwrap();
    let mb = mean(&b).unwrap();
    // Preserve the reference's ordered summation for covariance/variance.
    let cov: f64 = a.iter().zip(&b).map(|(x, y)| (x - ma) * (y - mb)).sum();
    let va: f64 = a.iter().map(|x| (x - ma) * (x - ma)).sum();
    let vb: f64 = b.iter().map(|x| (x - mb) * (x - mb)).sum();
    let denominator = (va * vb).sqrt();
    if denominator == 0. {
        None
    } else {
        Some(cov / denominator)
    }
}
fn layering(rows: &[&Vec<Option<f64>>], groups: usize) -> Value {
    let complete: Vec<_> = rows
        .iter()
        .filter(|r| r.iter().all(Option::is_some))
        .collect();
    if complete.is_empty() {
        return json!({"samples":0,"excluded":rows.len(),"monotonicity":null,
                      "adjacent_ratio":null,"spread":null,"win_ratio":null});
    }
    let means: Vec<f64> = (0..groups)
        .map(|g| mean(&complete.iter().map(|r| r[g].unwrap()).collect::<Vec<_>>()).unwrap())
        .collect();
    let spreads: Vec<f64> = complete
        .iter()
        .map(|r| r[groups - 1].unwrap() - r[0].unwrap())
        .collect();
    json!({"samples":complete.len(),"excluded":rows.len()-complete.len(),
        "monotonicity":correlation(&(0..groups).map(|i| i as f64).collect::<Vec<_>>(),&means),
        "adjacent_ratio":means.windows(2).filter(|w| w[1]>w[0]).count() as f64/(groups-1) as f64,
        "spread":mean(&spreads),"win_ratio":spreads.iter().filter(|&&v| v>0.).count() as f64/spreads.len() as f64})
}
pub struct Accumulator {
    groups: usize,
    days: Vec<String>,
    ic: Vec<Value>,
    ic_values: Vec<f64>,
    periods: Vec<Vec<Option<f64>>>,
}
impl Accumulator {
    pub fn new(groups: usize) -> Self {
        Self {
            groups,
            days: Vec::new(),
            ic: Vec::new(),
            ic_values: Vec::new(),
            periods: Vec::new(),
        }
    }
    pub fn push(&mut self, day: &str, b: &arrow::record_batch::RecordBatch) -> Result<()> {
        let symbols = strings(&b, "symbol")?;
        let values = numbers(&b, "value")?;
        let futures = numbers(&b, "future")?;
        let mut pairs = Vec::new();
        for i in 0..b.num_rows() {
            let value = number(&values, i).ok_or("Missing factor value")?;
            if !value.is_finite() {
                return Err("Non-finite factor value".into());
            }
            if let Some(future) = number(&futures, i) {
                if !future.is_finite() {
                    return Err("Non-finite return label".into());
                }
                pairs.push((value, future));
            }
        }
        if let Some(value) = correlation(
            &pairs.iter().map(|r| r.0).collect::<Vec<_>>(),
            &pairs.iter().map(|r| r.1).collect::<Vec<_>>(),
        ) {
            self.ic
                .push(json!({"date":day,"value":value,"samples":pairs.len()}));
            self.ic_values.push(value);
        }
        // Missing labels retain their original quantile slot; ties use symbol order.
        let mut order: Vec<usize> = (0..b.num_rows()).collect();
        order.sort_by(|&a, &b| {
            values
                .value(a)
                .partial_cmp(&values.value(b))
                .unwrap()
                .then_with(|| symbols.value(a).cmp(symbols.value(b)))
        });
        let mut buckets = vec![Vec::new(); self.groups];
        for (rank, &i) in order.iter().enumerate() {
            if let Some(future) = number(&futures, i) {
                buckets[rank * self.groups / order.len()].push(future);
            }
        }
        self.periods.push(buckets.iter().map(|v| mean(v)).collect());
        self.days.push(day.to_owned());
        Ok(())
    }
    pub fn finish(self) -> Value {
        let Self {
            groups,
            days,
            ic,
            ic_values,
            periods,
        } = self;
        let average = mean(&ic_values).unwrap_or(0.);
        let std = mean(
            &ic_values
                .iter()
                .map(|v| (v - average) * (v - average))
                .collect::<Vec<_>>(),
        )
        .unwrap_or(0.)
        .sqrt();
        let direction = if average >= 0. { 1 } else { -1 };
        let mut total = 0.;
        let cumulative: Vec<_> = ic
            .iter()
            .zip(&ic_values)
            .map(|(r, v)| {
                total += direction as f64 * v;
                json!({"date":r["date"],"value":total})
            })
            .collect();
        let mut layer = layering(&periods.iter().collect::<Vec<_>>(), groups);
        layer["convention"] = json!("raw_high_minus_low_complete_sections");
        let years: std::collections::BTreeSet<_> = days.iter().map(|d| &d[..4]).collect();
        layer["yearly"] = json!(
            years
                .iter()
                .map(|year| {
                    let rows = periods
                        .iter()
                        .zip(&days)
                        .filter(|(_, d)| d.starts_with(*year))
                        .map(|(r, _)| r)
                        .collect::<Vec<_>>();
                    let mut row = layering(&rows, groups);
                    row["year"] = json!(year);
                    row
                })
                .collect::<Vec<_>>()
        );
        let group_values: Vec<Vec<f64>> = (0..groups)
            .map(|g| periods.iter().filter_map(|r| r[g]).collect())
            .collect();
        let result = json!({"stratification":layer,"mean_ic":average,"ic_std":std,
        "icir":if std>0. {Some(average/std)} else {None},"direction":direction,
        "positive_ratio":if ic_values.is_empty() {0.} else {ic_values.iter().filter(|&&v|v>0.).count() as f64/ic_values.len() as f64},
        "observations":ic.len(),"ic":ic,"cumulative_ic":cumulative,
        "group_mean_returns":group_values.iter().map(|v|mean(v)).collect::<Vec<_>>(),
        "group_mean_observations":group_values.iter().map(Vec::len).collect::<Vec<_>>()});
        result
    }
}
pub fn run(dir: &Path) -> Result<()> {
    let config: Config = serde_json::from_reader(File::open(dir.join("statistics.json"))?)?;
    if config.protocol != 1 || !(2..=20).contains(&config.groups) {
        return Err("Invalid statistics protocol/groups".into());
    }
    let mut accumulator = Accumulator::new(config.groups);
    let mut count = 0;
    for (index, batch) in batches(&dir.join("sections.arrow"))?.enumerate() {
        let day = config.days.get(index).ok_or("Missing section date")?;
        accumulator.push(day, &batch?)?;
        count += 1;
        if index == 0 || count % 20 == 0 || count == config.days.len() {
            println!("{}", json!({"completed":count,"total":config.days.len()}));
            io::stdout().flush()?;
        }
    }
    if count != config.days.len() {
        return Err("Section/date count mismatch".into());
    }
    serde_json::to_writer(
        File::create(dir.join("statistics-result.json"))?,
        &accumulator.finish(),
    )?;
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cancellation_sum() {
        assert_eq!(sum([1e16, 1., -1e16]), 1.);
    }
    #[test]
    fn ties_and_constants() {
        assert_eq!(ranks(&[3., 1., 1., 2.]), vec![4., 1.5, 1.5, 3.]);
        assert_eq!(correlation(&[1., 1.], &[2., 3.]), None);
        assert_eq!(correlation(&[1., 2., 3.], &[3., 2., 1.]), Some(-1.));
    }
}
