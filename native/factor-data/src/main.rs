//! Arrow data preparation and cross-sectional statistics.
mod engine;
mod statistics;
use arrow::{
    array::{Array, ArrayRef, BooleanArray, Float64Array, StringArray},
    compute::cast,
    datatypes::{DataType, Field, Schema},
    ipc::{reader::FileReader, writer::FileWriter},
    record_batch::RecordBatch,
};
use serde::Deserialize;
use std::{
    collections::{HashMap, HashSet},
    fs::File,
    path::Path,
    sync::Arc,
};
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
type Key = (String, String);
#[derive(Deserialize)]
struct Config {
    protocol: u32,
    symbols: HashSet<String>,
    entry_time: String,
    exit_time: String,
}
fn column(batch: &RecordBatch, name: &str, dtype: &DataType) -> Result<ArrayRef> {
    let col = batch
        .column_by_name(name)
        .ok_or_else(|| format!("Missing column {name}"))?;
    Ok(cast(col, dtype)?)
}
fn strings(batch: &RecordBatch, name: &str) -> Result<StringArray> {
    Ok(column(batch, name, &DataType::Utf8)?
        .as_any()
        .downcast_ref::<StringArray>()
        .unwrap()
        .clone())
}
fn numbers(batch: &RecordBatch, name: &str) -> Result<Float64Array> {
    Ok(column(batch, name, &DataType::Float64)?
        .as_any()
        .downcast_ref::<Float64Array>()
        .unwrap()
        .clone())
}
fn number(col: &Float64Array, i: usize) -> Option<f64> {
    if col.is_null(i) {
        None
    } else {
        Some(col.value(i))
    }
}
fn key(s: &StringArray, d: &StringArray, i: usize) -> Result<Key> {
    if s.is_null(i) || d.is_null(i) {
        return Err("Null symbol or date".into());
    }
    Ok((s.value(i).to_owned(), d.value(i).to_owned()))
}
fn batches(path: &Path) -> Result<FileReader<File>> {
    Ok(FileReader::try_new(File::open(path)?, None)?)
}
fn adjusted(value: Option<f64>, factor: Option<f64>) -> Option<f64> {
    match (value, factor) {
        (Some(v), Some(f)) if v.is_finite() && f.is_finite() && v > 0. && f > 0. => Some(v * f),
        _ => None,
    }
}
fn raw(clock: &str, open: Option<f64>, close: Option<f64>, vwap: Option<f64>) -> Option<f64> {
    match clock {
        "09:30" => open,
        "15:00" => close,
        "vwap" => vwap,
        _ => unreachable!(),
    }
}
#[derive(Default)]
struct Row {
    close: Option<f64>,
    entry: Option<f64>,
    exit: Option<f64>,
    buy: bool,
    sell: bool,
}
fn run(dir: &Path) -> Result<()> {
    let config: Config = serde_json::from_reader(File::open(dir.join("config.json"))?)?;
    if config.protocol != 1
        || [&config.entry_time, &config.exit_time]
            .iter()
            .any(|s| !matches!(s.as_str(), "09:30" | "15:00" | "vwap"))
    {
        return Err("Unsupported data preparation protocol or execution time".into());
    }
    let mut adjustments = HashMap::new();
    for batch in batches(&dir.join("adjustments.arrow"))? {
        let b = batch?;
        let s = strings(&b, "ts_code")?;
        let d = strings(&b, "trade_date")?;
        let f = numbers(&b, "adj_factor")?;
        for i in 0..b.num_rows() {
            adjustments.insert(key(&s, &d, i)?, number(&f, i));
        }
    }
    let mut limits = HashMap::new();
    let mut complete = HashSet::new();
    for batch in batches(&dir.join("limits.arrow"))? {
        let b = batch?;
        let s = strings(&b, "ts_code")?;
        let d = strings(&b, "trade_date")?;
        let up = numbers(&b, "up_limit")?;
        let down = numbers(&b, "down_limit")?;
        for i in 0..b.num_rows() {
            let k = key(&s, &d, i)?;
            let bounds = (number(&up, i), number(&down, i));
            if bounds.0.is_some() && bounds.1.is_some() {
                complete.insert(k.clone());
            }
            limits.insert(k, bounds);
        }
    }
    let mut rows: HashMap<Key, Row> = HashMap::new();
    for batch in batches(&dir.join("daily.arrow"))? {
        let b = batch?;
        let s = strings(&b, "ts_code")?;
        let d = strings(&b, "trade_date")?;
        let open = numbers(&b, "open")?;
        let close = numbers(&b, "close")?;
        let high = numbers(&b, "high")?;
        let vol = numbers(&b, "vol")?;
        let amt = numbers(&b, "amount")?;
        for i in 0..b.num_rows() {
            let k = key(&s, &d, i)?;
            let adj = adjustments.get(&k).copied().flatten();
            let c = number(&close, i);
            let o = number(&open, i);
            let vwap = match (number(&vol, i), number(&amt, i)) {
                (Some(v), Some(a)) if v > 0. => Some(a * 10. / v),
                _ => None,
            };
            let bounds = limits.get(&k).copied().unwrap_or((None, None));
            let selected = config.symbols.contains(&k.0);
            let r = rows.entry(k).or_default();
            // price_maps retains the last valid close, even if a later duplicate is invalid.
            if let Some(v) = c {
                if let Some(f) = adj.filter(|f| f.is_finite() && *f > 0.) {
                    let value = v * f;
                    if value.is_finite() && value > 0. {
                        r.close = Some(value);
                    }
                }
            }
            if selected {
                let entry = raw(&config.entry_time, o, c, vwap);
                let exit = raw(&config.exit_time, o, c, vwap);
                // execution_prices uses the last raw daily row for entries/exits.
                r.entry = adjusted(entry, adj);
                r.exit = adjusted(exit, adj);
                r.buy = matches!((entry,bounds.0),(Some(v),Some(u)) if u>0.&&v>=u-1e-8);
                let comparison = if config.exit_time == "vwap" {
                    number(&high, i)
                } else {
                    exit
                };
                r.sell = matches!((comparison,bounds.1),(Some(v),Some(l)) if l>0.&&v<=l+1e-8);
            }
        }
    }
    let schema = Arc::new(Schema::new(vec![
        Field::new("symbol", DataType::Utf8, false),
        Field::new("day", DataType::Utf8, false),
        Field::new("close", DataType::Float64, true),
        Field::new("entry", DataType::Float64, true),
        Field::new("exit", DataType::Float64, true),
        Field::new("buy", DataType::Boolean, false),
        Field::new("sell", DataType::Boolean, false),
        Field::new("complete_limit", DataType::Boolean, false),
    ]));
    let mut writer = FileWriter::try_new(File::create(dir.join("prepared.arrow"))?, &schema)?;
    let mut iter = rows.into_iter();
    loop {
        let chunk: Vec<_> = iter.by_ref().take(65536).collect();
        if chunk.is_empty() {
            break;
        }
        let columns: Vec<ArrayRef> = vec![
            Arc::new(StringArray::from(
                chunk.iter().map(|(k, _)| k.0.as_str()).collect::<Vec<_>>(),
            )),
            Arc::new(StringArray::from(
                chunk.iter().map(|(k, _)| k.1.as_str()).collect::<Vec<_>>(),
            )),
            Arc::new(Float64Array::from(
                chunk.iter().map(|(_, r)| r.close).collect::<Vec<_>>(),
            )),
            Arc::new(Float64Array::from(
                chunk.iter().map(|(_, r)| r.entry).collect::<Vec<_>>(),
            )),
            Arc::new(Float64Array::from(
                chunk.iter().map(|(_, r)| r.exit).collect::<Vec<_>>(),
            )),
            Arc::new(BooleanArray::from(
                chunk.iter().map(|(_, r)| r.buy).collect::<Vec<_>>(),
            )),
            Arc::new(BooleanArray::from(
                chunk.iter().map(|(_, r)| r.sell).collect::<Vec<_>>(),
            )),
            Arc::new(BooleanArray::from(
                chunk
                    .iter()
                    .map(|(k, _)| complete.contains(k))
                    .collect::<Vec<_>>(),
            )),
        ];
        writer.write(&RecordBatch::try_new(schema.clone(), columns)?)?;
    }
    writer.finish()?;
    Ok(())
}
fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(String::as_str) == Some("--capabilities") {
        println!("data_v1 statistics_v1 engine_v1");
        return;
    }
    let result = match args.as_slice() {
        [mode, dir] if mode == "--engine" => engine::run(Path::new(dir)),
        [mode, dir] if mode == "--statistics" => statistics::run(Path::new(dir)),
        [dir] => run(Path::new(dir)),
        _ => Err("Expected job directory or --statistics directory".into()),
    };
    if let Err(e) = result {
        eprintln!("{e}");
        std::process::exit(1);
    }
}
