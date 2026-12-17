use crate::prom::ApiMetrics;
use crate::query::MetricSource;
use crate::series::{
    consolidate_into_grid, glob_match, has_wildcard, parse_duration, unique_path_expressions,
    MetricMeta, Series,
};
use std::collections::BTreeMap;

#[derive(Clone, Debug, PartialEq)]
pub enum Expr {
    Metric(String),
    StringLit(String),
    Number(f64),
    Call { name: String, args: Vec<Expr> },
}

#[derive(Clone, Debug)]
pub enum Value {
    Series(Vec<Series>),
    Number(f64),
    String(String),
}

pub fn evaluate(
    source: &dyn MetricSource,
    metrics: &ApiMetrics,
    target: &str,
    start: i64,
    end: i64,
    step: u64,
) -> Result<Vec<Series>, String> {
    let expr = parse_target(target)?;
    let mut context = EvalContext {
        source,
        metrics,
        start,
        end,
        step,
        metadata: None,
    };
    match context.eval_expr(&expr)? {
        Value::Series(series) => Ok(series),
        Value::Number(_) | Value::String(_) => {
            Err("target did not evaluate to a time series".into())
        }
    }
}

pub fn parse_target(input: &str) -> Result<Expr, String> {
    let mut parser = Parser {
        chars: input.chars().collect(),
        pos: 0,
    };
    let expression = parser.parse_expr()?;
    parser.skip_whitespace();
    if parser.pos != parser.chars.len() {
        return Err(format!(
            "unexpected trailing input near: {}",
            parser.remaining_preview()
        ));
    }
    Ok(expression)
}

struct Parser {
    chars: Vec<char>,
    pos: usize,
}

impl Parser {
    fn skip_whitespace(&mut self) {
        while self.peek().is_some_and(char::is_whitespace) {
            self.pos += 1;
        }
    }

    fn peek(&self) -> Option<char> {
        self.chars.get(self.pos).copied()
    }

    fn remaining_preview(&self) -> String {
        self.chars[self.pos..].iter().take(24).collect()
    }

    fn parse_expr(&mut self) -> Result<Expr, String> {
        self.skip_whitespace();
        match self.peek() {
            None => Err("unexpected end of target".into()),
            Some('\'') | Some('"') => Ok(Expr::StringLit(self.parse_string()?)),
            Some(_) => {
                let token = self.read_token()?;
                self.skip_whitespace();
                if self.peek() == Some('(') {
                    if token.is_empty() {
                        return Err("missing function name".into());
                    }
                    if token.parse::<f64>().is_ok() {
                        return Err(format!("invalid function name: {token}"));
                    }
                    self.pos += 1;
                    let args = self.parse_args()?;
                    Ok(Expr::Call { name: token, args })
                } else if let Ok(number) = token.parse::<f64>() {
                    if !number.is_finite() {
                        return Err(format!("non-finite number in target: {token}"));
                    }
                    Ok(Expr::Number(number))
                } else {
                    Ok(Expr::Metric(token))
                }
            }
        }
    }

    fn parse_args(&mut self) -> Result<Vec<Expr>, String> {
        let mut args = Vec::new();
        self.skip_whitespace();
        if self.peek() == Some(')') {
            self.pos += 1;
            return Ok(args);
        }
        loop {
            args.push(self.parse_expr()?);
            self.skip_whitespace();
            match self.peek() {
                Some(',') => {
                    self.pos += 1;
                }
                Some(')') => {
                    self.pos += 1;
                    break;
                }
                Some(other) => {
                    return Err(format!(
                        "expected ',' or ')' after function argument, found '{other}'"
                    ));
                }
                None => return Err("unterminated function argument list".into()),
            }
        }
        Ok(args)
    }

    fn parse_string(&mut self) -> Result<String, String> {
        let quote = self
            .peek()
            .ok_or_else(|| "unterminated string literal".to_string())?;
        self.pos += 1;
        let mut value = String::new();
        while let Some(character) = self.peek() {
            self.pos += 1;
            if character == quote {
                return Ok(value);
            }
            if character == '\\' {
                let escaped = self
                    .peek()
                    .ok_or_else(|| "unterminated escape in string literal".to_string())?;
                self.pos += 1;
                value.push(match escaped {
                    'n' => '\n',
                    'r' => '\r',
                    't' => '\t',
                    '\\' => '\\',
                    '\'' => '\'',
                    '"' => '"',
                    other => other,
                });
            } else {
                value.push(character);
            }
        }
        Err("unterminated string literal".into())
    }

    fn read_token(&mut self) -> Result<String, String> {
        let start = self.pos;
        let mut brace_depth = 0_u32;
        let mut bracket_depth = 0_u32;
        while let Some(character) = self.peek() {
            match character {
                '{' => {
                    brace_depth += 1;
                    self.pos += 1;
                }
                '}' => {
                    brace_depth = brace_depth.saturating_sub(1);
                    self.pos += 1;
                }
                '[' => {
                    bracket_depth += 1;
                    self.pos += 1;
                }
                ']' => {
                    bracket_depth = bracket_depth.saturating_sub(1);
                    self.pos += 1;
                }
                ',' | '(' | ')' if brace_depth == 0 && bracket_depth == 0 => break,
                _ if character.is_whitespace() && brace_depth == 0 && bracket_depth == 0 => break,
                _ => self.pos += 1,
            }
        }
        let token: String = self.chars[start..self.pos].iter().collect();
        if token.is_empty() {
            return Err(format!(
                "expected a metric or function name near: {}",
                self.remaining_preview()
            ));
        }
        Ok(token)
    }
}

struct EvalContext<'a> {
    source: &'a dyn MetricSource,
    metrics: &'a ApiMetrics,
    start: i64,
    end: i64,
    step: u64,
    metadata: Option<Vec<MetricMeta>>,
}

impl EvalContext<'_> {
    fn metadata(&mut self) -> Result<&[MetricMeta], String> {
        if self.metadata.is_none() {
            self.metadata = Some(self.source.metric_meta()?);
        }
        Ok(self.metadata.as_deref().unwrap_or(&[]))
    }

    fn fetch_series(&mut self, pattern: &str) -> Result<Vec<Series>, String> {
        let wildcard = has_wildcard(pattern);
        let matched_names: Vec<String> = {
            let metadata = self.metadata()?;
            let mut names = Vec::new();
            for metric in metadata {
                let matches = if wildcard {
                    glob_match(pattern, &metric.name)
                } else {
                    metric.name == pattern
                };
                if matches {
                    names.push(metric.name.clone());
                }
            }
            names
        };
        if matched_names.is_empty() {
            return Ok(Vec::new());
        }

        let rows = self
            .source
            .fetch_points(&matched_names, self.start, self.end)?;
        let mut grouped: BTreeMap<String, Vec<(i64, f64)>> = BTreeMap::new();
        for row in rows {
            grouped
                .entry(row.metric)
                .or_default()
                .push((row.timestamp, row.value));
        }

        let mut result = Vec::with_capacity(matched_names.len());
        for name in matched_names {
            let points = grouped.get(&name).map(Vec::as_slice).unwrap_or(&[]);
            let values = consolidate_into_grid(points, self.start, self.end, self.step);
            result.push(Series::new(
                name,
                pattern.to_string(),
                self.start,
                self.end,
                self.step,
                values,
            ));
        }
        Ok(result)
    }

    fn eval_expr(&mut self, expr: &Expr) -> Result<Value, String> {
        match expr {
            Expr::Metric(pattern) => self.fetch_series(pattern).map(Value::Series),
            Expr::StringLit(value) => Ok(Value::String(value.clone())),
            Expr::Number(value) => Ok(Value::Number(*value)),
            Expr::Call { name, args } => self.eval_call(name, args),
        }
    }

    fn eval_call(&mut self, name: &str, args: &[Expr]) -> Result<Value, String> {
        let lower = name.to_ascii_lowercase();
        let canonical = match canonical_function(&lower) {
            Some(canonical) => canonical,
            None => {
                self.metrics.inc_function("other");
                return Err(format!("unsupported Graphite function `{name}`"));
            }
        };
        self.metrics.inc_function(canonical);

        match lower.as_str() {
            "alias" => self.eval_alias(args),
            "scale" => self.eval_scale_or_offset(args, "scale"),
            "offset" => self.eval_scale_or_offset(args, "offset"),
            "sumseries" | "sum" => self.eval_aggregate(args, "sum", "sumSeries"),
            "averageseries" | "average" | "avg" => {
                self.eval_aggregate(args, "average", "averageSeries")
            }
            "maxseries" | "max" => self.eval_aggregate(args, "max", "maxSeries"),
            "minseries" | "min" => self.eval_aggregate(args, "min", "minSeries"),
            "derivative" => self.eval_derivative(args),
            "nonnegativederivative" => self.eval_non_negative_derivative(args),
            "divideseries" => self.eval_divide_series(args),
            "movingaverage" => self.eval_moving_average(args),
            _ => Err(format!("unsupported Graphite function `{name}`")),
        }
    }

    fn eval_alias(&mut self, args: &[Expr]) -> Result<Value, String> {
        require_arity("alias", args, 2, 2)?;
        let mut series = self.eval_series_arg(&args[0], "alias", 0)?;
        let new_name = self.eval_string_arg(&args[1], "alias", 1)?;
        for item in &mut series {
            item.name = new_name.clone();
        }
        Ok(Value::Series(series))
    }

    fn eval_scale_or_offset(&mut self, args: &[Expr], function: &str) -> Result<Value, String> {
        require_arity(function, args, 2, 2)?;
        let mut series = self.eval_series_arg(&args[0], function, 0)?;
        let factor = self.eval_number_arg(&args[1], function, 1)?;
        for item in &mut series {
            let new_name = format!("{}({},{})", function, item.name, format_number(factor));
            item.name = new_name.clone();
            item.path_expr = new_name;
            for value in &mut item.values {
                if let Some(current) = *value {
                    let updated = if function == "scale" {
                        current * factor
                    } else {
                        current + factor
                    };
                    *value = updated.is_finite().then_some(updated);
                }
            }
        }
        Ok(Value::Series(series))
    }

    fn eval_aggregate(
        &mut self,
        args: &[Expr],
        kind: &str,
        canonical_name: &str,
    ) -> Result<Value, String> {
        if args.is_empty() {
            return Err(format!(
                "{canonical_name} requires at least one series argument"
            ));
        }
        let mut all_series = Vec::new();
        for (index, arg) in args.iter().enumerate() {
            all_series.extend(self.eval_series_arg(arg, canonical_name, index)?);
        }
        if all_series.is_empty() {
            return Ok(Value::Series(Vec::new()));
        }
        let (start, end, step) = common_grid(&all_series, canonical_name)?;
        let max_len = all_series
            .iter()
            .map(Series::point_count)
            .max()
            .unwrap_or(0);
        let mut values = Vec::with_capacity(max_len);
        for index in 0..max_len {
            let mut numbers = Vec::new();
            for series in &all_series {
                if let Some(Some(value)) = series.values.get(index) {
                    numbers.push(*value);
                }
            }
            if numbers.is_empty() {
                values.push(None);
                continue;
            }
            let aggregated = match kind {
                "sum" => numbers.iter().sum(),
                "average" => numbers.iter().sum::<f64>() / numbers.len() as f64,
                "max" => numbers.iter().copied().fold(f64::NEG_INFINITY, f64::max),
                "min" => numbers.iter().copied().fold(f64::INFINITY, f64::min),
                _ => return Err(format!("internal error: unknown aggregate kind {kind}")),
            };
            values.push(aggregated.is_finite().then_some(aggregated));
        }
        let references: Vec<&Series> = all_series.iter().collect();
        let name = format!(
            "{}Series({})",
            canonical_name.trim_end_matches("Series"),
            unique_path_expressions(&references).join(",")
        );
        Ok(Value::Series(vec![Series::new(
            name.clone(),
            name,
            start,
            end,
            step,
            values,
        )]))
    }

    fn eval_derivative(&mut self, args: &[Expr]) -> Result<Value, String> {
        require_arity("derivative", args, 1, 1)?;
        let series = self.eval_series_arg(&args[0], "derivative", 0)?;
        let results = series
            .into_iter()
            .map(|item| {
                let mut previous: Option<f64> = None;
                let values = item
                    .values
                    .iter()
                    .map(|value| match (previous, *value) {
                        (Some(prev), Some(current)) => {
                            previous = Some(current);
                            Some(current - prev)
                        }
                        (_, current) => {
                            previous = current;
                            None
                        }
                    })
                    .collect();
                let name = format!("derivative({})", item.name);
                Series::new(name.clone(), name, item.start, item.end, item.step, values)
            })
            .collect();
        Ok(Value::Series(results))
    }

    fn eval_non_negative_derivative(&mut self, args: &[Expr]) -> Result<Value, String> {
        require_arity("nonNegativeDerivative", args, 1, 3)?;
        let series = self.eval_series_arg(&args[0], "nonNegativeDerivative", 0)?;
        let max_value = if args.len() >= 2 {
            Some(self.eval_number_arg(&args[1], "nonNegativeDerivative", 1)?)
        } else {
            None
        };
        let min_value = if args.len() >= 3 {
            Some(self.eval_number_arg(&args[2], "nonNegativeDerivative", 2)?)
        } else {
            None
        };
        let results = series
            .into_iter()
            .map(|item| {
                let mut previous: Option<f64> = None;
                let values = item
                    .values
                    .iter()
                    .map(|value| {
                        let current = *value;
                        if let Some(maximum) = max_value {
                            if current.is_some_and(|val| val > maximum) {
                                previous = None;
                                return None;
                            }
                        }
                        if let Some(minimum) = min_value {
                            if current.is_some_and(|val| val < minimum) {
                                previous = None;
                                return None;
                            }
                        }
                        let delta = match (previous, current) {
                            (Some(prev), Some(val)) if val >= prev => Some(val - prev),
                            (Some(prev), Some(val)) => {
                                if let Some(maximum) = max_value {
                                    Some(maximum + 1.0 + val - prev - min_value.unwrap_or(0.0))
                                } else {
                                    min_value.map(|minimum| val - minimum)
                                }
                            }
                            _ => None,
                        };
                        previous = current;
                        delta.filter(|value| value.is_finite())
                    })
                    .collect();
                let name = format!("nonNegativeDerivative({})", item.name);
                Series::new(name.clone(), name, item.start, item.end, item.step, values)
            })
            .collect();
        Ok(Value::Series(results))
    }

    fn eval_divide_series(&mut self, args: &[Expr]) -> Result<Value, String> {
        require_arity("divideSeries", args, 2, 2)?;
        let dividends = self.eval_series_arg(&args[0], "divideSeries", 0)?;
        let divisors = self.eval_series_arg(&args[1], "divideSeries", 1)?;
        if divisors.is_empty() {
            return Ok(Value::Series(
                dividends
                    .into_iter()
                    .map(|mut item| {
                        let name = format!("divideSeries({},MISSING)", item.name);
                        item.name = name.clone();
                        item.path_expr = name;
                        item.values = vec![None; item.values.len()];
                        item
                    })
                    .collect(),
            ));
        }
        if divisors.len() > 1 {
            return Err(format!(
                "divideSeries second argument must reference exactly 1 series (got {})",
                divisors.len()
            ));
        }
        let divisor = &divisors[0];
        let results = dividends
            .into_iter()
            .map(|dividend| {
                let (start, end, step) =
                    common_grid(&[dividend.clone(), divisor.clone()], "divideSeries")?;
                let left = resample_values(&dividend, start, end, step);
                let right = resample_values(divisor, start, end, step);
                let values = left
                    .into_iter()
                    .zip(right)
                    .map(|(numerator, denominator)| match (numerator, denominator) {
                        (Some(a), Some(b)) if b != 0.0 => {
                            let result = a / b;
                            result.is_finite().then_some(result)
                        }
                        _ => None,
                    })
                    .collect();
                let name = format!("divideSeries({},{})", dividend.name, divisor.name);
                Ok(Series::new(name.clone(), name, start, end, step, values))
            })
            .collect::<Result<Vec<_>, String>>()?;
        Ok(Value::Series(results))
    }

    fn eval_moving_average(&mut self, args: &[Expr]) -> Result<Value, String> {
        require_arity("movingAverage", args, 2, 3)?;
        let window_spec = match self.eval_expr(&args[1])? {
            Value::Number(value) => WindowSpec::Points(value),
            Value::String(value) => WindowSpec::Duration(value),
            Value::Series(_) => {
                return Err(
                    "movingAverage window argument must be a number or duration string".into(),
                )
            }
        };
        let x_files_factor = if args.len() == 3 {
            let value = self.eval_number_arg(&args[2], "movingAverage", 2)?;
            if !(0.0..=1.0).contains(&value) {
                return Err("movingAverage xFilesFactor must be between 0 and 1".into());
            }
            value
        } else {
            0.0
        };

        let step = self.step;
        let step_i = step as i64;
        let (window_points, preview_seconds, window_label) = match window_spec {
            WindowSpec::Points(value) => {
                if !value.is_finite() || value <= 0.0 {
                    return Err("movingAverage window must be greater than zero".into());
                }
                let points = value.trunc() as usize;
                if points == 0 {
                    return Err("movingAverage window must be at least one point".into());
                }
                (points, points as i64 * step_i, format_number(value))
            }
            WindowSpec::Duration(value) => {
                let seconds = parse_duration(&value)
                    .ok_or_else(|| format!("invalid movingAverage duration: {value}"))?;
                if seconds <= 0 {
                    return Err("movingAverage duration must be greater than zero".into());
                }
                let points = (seconds / step_i).max(1) as usize;
                (
                    points,
                    points as i64 * step_i,
                    format!("\"{}\"", value.replace('\\', "\\\\").replace('"', "\\\"")),
                )
            }
        };

        let original_start = self.start;
        let original_end = self.end;
        self.start = original_start - preview_seconds;
        let preview_result = self.eval_expr(&args[0]);
        self.start = original_start;
        let preview_series = match preview_result? {
            Value::Series(series) => series,
            _ => return Err("movingAverage first argument must evaluate to a series".into()),
        };
        if preview_series.is_empty() {
            return Ok(Value::Series(Vec::new()));
        }

        let point_count = ((original_end - original_start) as u64 / step) as usize;
        let total_slots = point_count + window_points;
        let ext_start = original_start - preview_seconds;
        let mut output = Vec::with_capacity(preview_series.len());
        for item in preview_series {
            let ext_values = resample_values(&item, ext_start, original_end, step);
            let mut ext = vec![None; total_slots];
            for (index, value) in ext_values.into_iter().take(total_slots).enumerate() {
                if index < ext.len() {
                    ext[index] = value;
                }
            }
            let mut values = Vec::with_capacity(point_count);
            for index in 0..point_count {
                let start_index = index + 1;
                let end_index = start_index + window_points;
                if end_index > ext.len() {
                    values.push(None);
                    continue;
                }
                let window = &ext[start_index..end_index];
                let non_null: Vec<f64> = window.iter().copied().flatten().collect();
                if non_null.is_empty()
                    || (non_null.len() as f64 / window_points as f64) < x_files_factor
                {
                    values.push(None);
                } else {
                    let average = non_null.iter().sum::<f64>() / non_null.len() as f64;
                    values.push(Some(average));
                }
            }
            let name = format!("movingAverage({},{})", item.name, window_label);
            output.push(Series::new(
                name.clone(),
                name,
                original_start,
                original_end,
                step,
                values,
            ));
        }
        Ok(Value::Series(output))
    }

    fn eval_series_arg(
        &mut self,
        expr: &Expr,
        function: &str,
        index: usize,
    ) -> Result<Vec<Series>, String> {
        match self.eval_expr(expr)? {
            Value::Series(series) => Ok(series),
            _ => Err(format!(
                "{function} argument {} must evaluate to a series",
                index + 1
            )),
        }
    }

    fn eval_number_arg(
        &mut self,
        expr: &Expr,
        function: &str,
        index: usize,
    ) -> Result<f64, String> {
        match self.eval_expr(expr)? {
            Value::Number(value) => Ok(value),
            _ => Err(format!(
                "{function} argument {} must be a number",
                index + 1
            )),
        }
    }

    fn eval_string_arg(
        &mut self,
        expr: &Expr,
        function: &str,
        index: usize,
    ) -> Result<String, String> {
        match self.eval_expr(expr)? {
            Value::String(value) => Ok(value),
            _ => Err(format!(
                "{function} argument {} must be a quoted string",
                index + 1
            )),
        }
    }
}

enum WindowSpec {
    Points(f64),
    Duration(String),
}

fn canonical_function(lower: &str) -> Option<&'static str> {
    match lower {
        "alias" => Some("alias"),
        "scale" => Some("scale"),
        "offset" => Some("offset"),
        "sumseries" | "sum" => Some("sumSeries"),
        "averageseries" | "average" | "avg" => Some("averageSeries"),
        "maxseries" | "max" => Some("maxSeries"),
        "minseries" | "min" => Some("minSeries"),
        "derivative" => Some("derivative"),
        "nonnegativederivative" => Some("nonNegativeDerivative"),
        "divideseries" => Some("divideSeries"),
        "movingaverage" => Some("movingAverage"),
        _ => None,
    }
}

fn require_arity(
    function: &str,
    args: &[Expr],
    minimum: usize,
    maximum: usize,
) -> Result<(), String> {
    if args.len() < minimum || args.len() > maximum {
        if minimum == maximum {
            Err(format!(
                "{function} expects {minimum} argument(s), got {}",
                args.len()
            ))
        } else {
            Err(format!(
                "{function} expects {minimum} to {maximum} arguments, got {}",
                args.len()
            ))
        }
    } else {
        Ok(())
    }
}

fn common_grid(series: &[Series], function: &str) -> Result<(i64, i64, u64), String> {
    let first = series
        .first()
        .ok_or_else(|| format!("{function} received no series"))?;
    let step = first.step;
    if series.iter().any(|item| item.step != step) {
        return Err(format!(
            "{function} received series with different step sizes"
        ));
    }
    let start = series
        .iter()
        .map(|item| item.start)
        .min()
        .unwrap_or(first.start);
    let end = series
        .iter()
        .map(|item| item.end)
        .max()
        .unwrap_or(first.end);
    Ok((start, end, step))
}

fn resample_values(series: &Series, start: i64, end: i64, step: u64) -> Vec<Option<f64>> {
    if series.start == start
        && series.end == end
        && series.step == step
        && series.values.len() == ((end - start) as u64 / step) as usize
    {
        return series.values.clone();
    }
    let mut points: Vec<(i64, f64)> = Vec::new();
    for (index, value) in series.values.iter().enumerate() {
        if let Some(value) = value {
            points.push((series.start + index as i64 * series.step as i64, *value));
        }
    }
    consolidate_into_grid(&points, start, end, step)
}

fn format_number(value: f64) -> String {
    if value == 0.0 {
        return "0".into();
    }
    if value.fract() == 0.0 && value.abs() < 1e15 {
        return format!("{}", value as i64);
    }
    let raw = format!("{}", value);
    if raw.contains('.') && !raw.contains('e') && !raw.contains('E') {
        raw.trim_end_matches('0').trim_end_matches('.').to_string()
    } else {
        raw
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::query::PointRow;
    use serde_json::Value as JsonValue;

    const BASE: i64 = 1_700_000_040;

    struct FixtureSource {
        metrics: Vec<MetricMeta>,
        points: Vec<PointRow>,
    }

    impl FixtureSource {
        fn new() -> Self {
            let signals: JsonValue =
                serde_json::from_str(include_str!("../../../fixtures/golden/signals.json"))
                    .expect("valid signals fixture");
            let step = signals["step_seconds"].as_i64().expect("step_seconds") as usize;
            let points_count = signals["points"].as_i64().expect("points") as usize;
            let mut metrics = Vec::new();
            let mut points = Vec::new();
            for metric in signals["metrics"].as_array().expect("metrics") {
                let name = metric["name"].as_str().expect("metric name").to_string();
                let values = metric["values"].as_array().expect("metric values");
                assert_eq!(values.len(), points_count);
                for (index, value) in values.iter().enumerate() {
                    points.push(PointRow {
                        metric: name.clone(),
                        timestamp: BASE + index as i64 * step as i64,
                        value: value.as_f64().expect("numeric fixture value"),
                    });
                }
                metrics.push(MetricMeta {
                    name,
                    min_ts: BASE,
                    max_ts: BASE + (points_count as i64 - 1) * step as i64,
                });
            }
            metrics.sort_by(|a, b| a.name.cmp(&b.name));
            Self { metrics, points }
        }
    }

    impl MetricSource for FixtureSource {
        fn metric_meta(&self) -> Result<Vec<MetricMeta>, String> {
            Ok(self.metrics.clone())
        }

        fn fetch_points(
            &self,
            names: &[String],
            start: i64,
            end: i64,
        ) -> Result<Vec<PointRow>, String> {
            Ok(self
                .points
                .iter()
                .filter(|point| {
                    names.contains(&point.metric)
                        && point.timestamp >= start
                        && point.timestamp < end
                })
                .cloned()
                .collect())
        }
    }

    #[test]
    fn parses_nested_calls_braces_and_escapes() {
        let target = "alias(sumSeries(golden.{counter,gauge}.*),'a\\'b')";
        let parsed = parse_target(target).expect("target parses");
        match parsed {
            Expr::Call { name, args } => {
                assert_eq!(name, "alias");
                assert_eq!(args.len(), 2);
                assert_eq!(args[1], Expr::StringLit("a'b".into()));
                match &args[0] {
                    Expr::Call { name, args } => {
                        assert_eq!(name, "sumSeries");
                        assert_eq!(args[0], Expr::Metric("golden.{counter,gauge}.*".into()));
                    }
                    other => panic!("unexpected second argument: {other:?}"),
                }
            }
            other => panic!("unexpected expression: {other:?}"),
        }
    }

    #[test]
    fn evaluates_the_golden_function_fixture() {
        let source = FixtureSource::new();
        let metrics = ApiMetrics::new();
        let functions: JsonValue =
            serde_json::from_str(include_str!("../../../fixtures/golden/functions.json"))
                .expect("valid functions fixture");
        let end = BASE + 20 * 60;
        let cases = functions["functions"].as_array().expect("functions array");
        assert!(!cases.is_empty());
        for case in cases {
            let function_name = case["name"].as_str().expect("function name");
            let target = case["target"].as_str().expect("target");
            let expected_name = case["expected_name"].as_str().expect("expected name");
            let expected_values = case["expected_values"].as_array().expect("expected values");
            let series = evaluate(&source, &metrics, target, BASE, end, 60)
                .unwrap_or_else(|error| panic!("{function_name} ({target}) failed: {error}"));
            assert_eq!(series.len(), 1, "{function_name} series count");
            assert_eq!(series[0].name, expected_name, "{function_name} name");
            assert_eq!(
                series[0].values.len(),
                expected_values.len(),
                "{function_name} length"
            );
            for (index, (actual, expected)) in series[0]
                .values
                .iter()
                .zip(expected_values.iter())
                .enumerate()
            {
                if expected.is_null() {
                    assert!(
                        actual.is_none(),
                        "{function_name} point {index}: expected null, got {actual:?}"
                    );
                } else {
                    let expected_number = expected.as_f64().expect("numeric expected value");
                    let actual_number = actual.unwrap_or_else(|| {
                        panic!("{function_name} point {index}: unexpected null")
                    });
                    assert!(
                        (actual_number - expected_number).abs() < 1e-9,
                        "{function_name} point {index}: expected {expected_number}, got {actual_number}"
                    );
                }
            }
        }
    }

    #[test]
    fn moving_average_uses_graphite_prefetch_semantics() {
        let source = FixtureSource::new();
        let metrics = ApiMetrics::new();
        let end = BASE + 20 * 60;
        let series = evaluate(
            &source,
            &metrics,
            "movingAverage(golden.gauge.cpu,3,1)",
            BASE,
            end,
            60,
        )
        .expect("movingAverage with xff=1");
        assert_eq!(series[0].values[0], None);
        assert_eq!(series[0].values[1], None);
        assert_eq!(series[0].values[2], Some(22.0));
    }
}
