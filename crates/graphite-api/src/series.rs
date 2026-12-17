use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Clone, Debug)]
pub struct MetricMeta {
    pub name: String,
    pub min_ts: i64,
    pub max_ts: i64,
}

#[derive(Clone, Debug)]
pub struct Series {
    pub name: String,
    pub path_expr: String,
    pub start: i64,
    pub end: i64,
    pub step: u64,
    pub values: Vec<Option<f64>>,
    pub tags: BTreeMap<String, String>,
}

impl Series {
    pub fn new(
        name: String,
        path_expr: String,
        start: i64,
        end: i64,
        step: u64,
        values: Vec<Option<f64>>,
    ) -> Self {
        Self {
            name,
            path_expr,
            start,
            end,
            step,
            values,
            tags: BTreeMap::new(),
        }
    }

    pub fn point_count(&self) -> usize {
        self.values.len()
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct FindNode {
    pub path: String,
    pub is_leaf: bool,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub intervals: Vec<[i64; 2]>,
}

pub fn now_unix() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_secs() as i64)
        .unwrap_or(0)
}

pub fn resolve_time(expr: &str, now: i64) -> Result<i64, String> {
    let raw = expr.trim();
    let lowered = raw.to_ascii_lowercase();
    if lowered.is_empty() || lowered == "now" {
        return Ok(now);
    }
    if let Some(rest) = lowered.strip_prefix("now") {
        let rest = rest.trim();
        if rest.is_empty() {
            return Ok(now);
        }
        return apply_relative(now, rest);
    }
    if lowered.chars().all(|c| c.is_ascii_digit()) {
        return lowered
            .parse::<i64>()
            .map_err(|_| format!("invalid timestamp: {expr}"));
    }
    if lowered.starts_with('-') && lowered[1..].chars().all(|c| c.is_ascii_digit()) {
        let seconds = lowered[1..]
            .parse::<i64>()
            .map_err(|_| format!("invalid relative timestamp: {expr}"))?;
        return Ok(now - seconds);
    }
    if lowered.starts_with('+') && lowered[1..].chars().all(|c| c.is_ascii_digit()) {
        let seconds = lowered[1..]
            .parse::<i64>()
            .map_err(|_| format!("invalid relative timestamp: {expr}"))?;
        return Ok(now + seconds);
    }
    if lowered.starts_with('-') || lowered.starts_with('+') {
        return apply_relative(now, &lowered);
    }
    Err(format!("unsupported time expression: {expr}"))
}

fn apply_relative(now: i64, expr: &str) -> Result<i64, String> {
    let (sign, rest) = match expr.chars().next() {
        Some('-') => (-1_i64, &expr[1..]),
        Some('+') => (1_i64, &expr[1..]),
        _ => return Err(format!("expected a signed time offset: {expr}")),
    };
    let seconds = parse_duration(rest).ok_or_else(|| format!("invalid time offset: {expr}"))?;
    Ok(now + sign * seconds)
}

pub fn parse_duration(expr: &str) -> Option<i64> {
    let value = expr.trim().to_ascii_lowercase();
    if value.is_empty() {
        return None;
    }
    let split = value
        .char_indices()
        .find(|(_, c)| !c.is_ascii_digit() && *c != '.')
        .map(|(i, _)| i)
        .unwrap_or(value.len());
    if split == 0 {
        return None;
    }
    let number = value[..split].parse::<f64>().ok()?;
    if !number.is_finite() || number < 0.0 {
        return None;
    }
    let unit = &value[split..];
    let multiplier = match unit {
        "" | "s" | "sec" | "secs" | "second" | "seconds" => 1.0,
        "m" | "min" | "mins" | "minute" | "minutes" => 60.0,
        "h" | "hr" | "hrs" | "hour" | "hours" => 3600.0,
        "d" | "day" | "days" => 86400.0,
        "w" | "wk" | "wks" | "week" | "weeks" => 7.0 * 86400.0,
        "mo" | "mon" | "month" | "months" => 30.0 * 86400.0,
        "y" | "yr" | "yrs" | "year" | "years" => 365.0 * 86400.0,
        _ => return None,
    };
    Some((number * multiplier).round() as i64)
}

pub fn align_window(
    from: i64,
    until: i64,
    default_step_seconds: u64,
    max_data_points: Option<u64>,
    max_range_seconds: i64,
) -> Result<(i64, i64, u64), String> {
    let mut start = from.min(until);
    let mut end = from.max(until);
    if end <= start {
        end = start + default_step_seconds.max(1) as i64;
    }
    if end - start > max_range_seconds {
        return Err(format!(
            "requested range {}s exceeds MAX_RANGE_SECONDS {}s",
            end - start,
            max_range_seconds
        ));
    }
    let mut step = default_step_seconds.max(1);
    if let Some(max_points) = max_data_points.filter(|value| *value > 0) {
        let needed = ((end - start) as u64).div_ceil(max_points);
        let aligned = needed.div_ceil(step) * step;
        step = step.max(aligned);
    }
    let step_i = step as i64;
    start = start.div_euclid(step_i) * step_i;
    end = end.div_euclid(step_i) * step_i;
    if end <= start {
        end = start + step_i;
    }
    if step_i > 0 && (end - start) / step_i > 100_000 {
        return Err("requested range produces too many data points".into());
    }
    Ok((start, end, step))
}

pub fn has_wildcard(pattern: &str) -> bool {
    pattern.chars().any(|c| matches!(c, '*' | '?' | '[' | '{'))
}

pub fn glob_match(pattern: &str, text: &str) -> bool {
    let pattern_segments: Vec<&str> = pattern.split('.').collect();
    let text_segments: Vec<&str> = text.split('.').collect();
    match_segments(&pattern_segments, &text_segments)
}

fn match_segments(pattern: &[&str], text: &[&str]) -> bool {
    if pattern.is_empty() {
        return text.is_empty();
    }
    if pattern[0] == "**" {
        return match_segments(&pattern[1..], text)
            || (!text.is_empty() && match_segments(pattern, &text[1..]));
    }
    if text.is_empty() {
        return false;
    }
    segment_matches(pattern[0], text[0]) && match_segments(&pattern[1..], &text[1..])
}

fn segment_matches(pattern: &str, text: &str) -> bool {
    for expanded in expand_braces(pattern) {
        let p: Vec<char> = expanded.chars().collect();
        let t: Vec<char> = text.chars().collect();
        if glob_chars(&p, &t) {
            return true;
        }
    }
    false
}

fn expand_braces(pattern: &str) -> Vec<String> {
    let Some(open) = pattern.find('{') else {
        return vec![pattern.to_string()];
    };
    let Some(relative_close) = pattern[open + 1..].find('}') else {
        return vec![pattern.to_string()];
    };
    let close = open + 1 + relative_close;
    let prefix = &pattern[..open];
    let body = &pattern[open + 1..close];
    let suffix = &pattern[close + 1..];
    let mut alternatives = Vec::new();
    let mut last = 0;
    let mut depth = 0usize;
    for (index, character) in body.char_indices() {
        match character {
            '{' => depth += 1,
            '}' => depth = depth.saturating_sub(1),
            ',' if depth == 0 => {
                alternatives.push(&body[last..index]);
                last = index + 1;
            }
            _ => {}
        }
    }
    alternatives.push(&body[last..]);
    if alternatives.len() == 1 {
        return vec![pattern.to_string()];
    }
    let mut expanded = Vec::new();
    for alternative in alternatives {
        let combined = format!("{prefix}{alternative}{suffix}");
        expanded.extend(expand_braces(&combined));
    }
    expanded
}

fn glob_chars(pattern: &[char], text: &[char]) -> bool {
    if pattern.is_empty() {
        return text.is_empty();
    }
    match pattern[0] {
        '*' => {
            glob_chars(&pattern[1..], text) || (!text.is_empty() && glob_chars(pattern, &text[1..]))
        }
        '?' => !text.is_empty() && glob_chars(&pattern[1..], &text[1..]),
        '[' => {
            let Some(end) = pattern[1..].iter().position(|c| *c == ']').map(|i| i + 1) else {
                return !text.is_empty() && text[0] == '[' && glob_chars(&pattern[1..], &text[1..]);
            };
            if text.is_empty() {
                return false;
            }
            let class = &pattern[1..end];
            let (negated, class) = match class.first() {
                Some('!') | Some('^') => (true, &class[1..]),
                _ => (false, class),
            };
            let mut matched = false;
            let mut index = 0;
            while index < class.len() {
                if index + 2 < class.len() && class[index + 1] == '-' {
                    if class[index] <= text[0] && text[0] <= class[index + 2] {
                        matched = true;
                    }
                    index += 3;
                } else {
                    if class[index] == text[0] {
                        matched = true;
                    }
                    index += 1;
                }
            }
            if matched != negated {
                glob_chars(&pattern[end + 1..], &text[1..])
            } else {
                false
            }
        }
        character => {
            !text.is_empty() && text[0] == character && glob_chars(&pattern[1..], &text[1..])
        }
    }
}

pub fn find_nodes(metrics: &[MetricMeta], query: &str) -> Vec<FindNode> {
    let query = query.trim();
    let mut nodes: BTreeMap<String, FindNode> = BTreeMap::new();
    if query.is_empty() {
        return Vec::new();
    }
    let wildcard = has_wildcard(query);
    let pattern_segments: Vec<&str> = query.split('.').collect();
    for metric in metrics {
        let segments: Vec<&str> = metric.name.split('.').collect();
        let intervals = if metric.max_ts >= metric.min_ts {
            vec![[metric.min_ts, metric.max_ts + 60]]
        } else {
            Vec::new()
        };
        if !wildcard {
            if metric.name == query {
                add_leaf(&mut nodes, metric.name.clone(), intervals.clone());
            }
            continue;
        }

        if pattern_segments.last().copied() == Some("**") {
            let prefix_len = pattern_segments.len() - 1;
            if prefix_len < segments.len()
                && match_segments(&pattern_segments[..prefix_len], &segments[..prefix_len])
            {
                for depth in (prefix_len + 1)..segments.len() {
                    add_branch(&mut nodes, segments[..depth].join("."));
                }
                add_leaf(&mut nodes, metric.name.clone(), intervals.clone());
            }
            continue;
        }

        if pattern_segments.len() == segments.len() && glob_match(query, &metric.name) {
            add_leaf(&mut nodes, metric.name.clone(), intervals.clone());
        } else if pattern_segments.len() < segments.len()
            && match_segments(&pattern_segments, &segments[..pattern_segments.len()])
        {
            add_branch(&mut nodes, segments[..pattern_segments.len()].join("."));
        }
    }

    let mut result: Vec<FindNode> = nodes.into_values().collect();
    result.sort_by(|a, b| a.path.cmp(&b.path));
    result
}

fn add_leaf(nodes: &mut BTreeMap<String, FindNode>, path: String, intervals: Vec<[i64; 2]>) {
    let node = FindNode {
        path: path.clone(),
        is_leaf: true,
        intervals,
    };
    nodes.insert(path, node);
}

fn add_branch(nodes: &mut BTreeMap<String, FindNode>, path: String) {
    if path.is_empty() {
        return;
    }
    nodes.entry(path.clone()).or_insert(FindNode {
        path,
        is_leaf: false,
        intervals: Vec::new(),
    });
}

pub fn consolidate_into_grid(
    points: &[(i64, f64)],
    start: i64,
    end: i64,
    step: u64,
) -> Vec<Option<f64>> {
    if end <= start || step == 0 {
        return Vec::new();
    }
    let count = ((end - start) as u64 / step) as usize;
    let mut sums = vec![0.0_f64; count];
    let mut counts = vec![0_u32; count];
    for (timestamp, value) in points {
        if *timestamp < start || *timestamp >= end {
            continue;
        }
        let index = ((*timestamp - start) as u64 / step) as usize;
        if index < count {
            sums[index] += *value;
            counts[index] += 1;
        }
    }
    sums.into_iter()
        .zip(counts)
        .map(|(sum, count)| {
            if count > 0 {
                Some(sum / count as f64)
            } else {
                None
            }
        })
        .collect()
}

pub fn unique_path_expressions(series: &[&Series]) -> Vec<String> {
    let mut seen = BTreeSet::new();
    let mut out = Vec::new();
    for item in series {
        if seen.insert(item.path_expr.clone()) {
            out.push(item.path_expr.clone());
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_epoch_and_relative_times() {
        let now = 1_700_000_000;
        assert_eq!(resolve_time("1700000000", now).unwrap(), now);
        assert_eq!(resolve_time("now-1h", now).unwrap(), now - 3600);
        assert_eq!(resolve_time("-30min", now).unwrap(), now - 1800);
        assert_eq!(resolve_time("-3600", now).unwrap(), now - 3600);
    }

    #[test]
    fn aligns_to_step_and_respects_max_data_points() {
        let (start, end, step) = align_window(101, 701, 60, Some(5), 86_400).unwrap();
        assert_eq!(start, 0);
        assert_eq!(end, 600);
        assert_eq!(step, 120);
        assert_eq!((end - start) as u64 / step, 5);
    }

    #[test]
    fn matches_graphite_segment_wildcards() {
        assert!(glob_match("golden.gauge.*", "golden.gauge.cpu"));
        assert!(!glob_match("golden.*", "golden.gauge.cpu"));
        assert!(glob_match("golden.*.*", "golden.gauge.cpu"));
        assert!(!glob_match("golden.*", "other.gauge.cpu"));
        assert!(glob_match("golden.{counter,gauge}.*", "golden.gauge.cpu"));
        assert!(glob_match("golden.**", "golden.gauge.cpu"));
    }

    #[test]
    fn find_returns_branches_for_parent_queries_and_leaves_for_leaf_queries() {
        let metrics = vec![
            MetricMeta {
                name: "golden.counter.requests".into(),
                min_ts: 100,
                max_ts: 200,
            },
            MetricMeta {
                name: "golden.gauge.cpu".into(),
                min_ts: 100,
                max_ts: 200,
            },
        ];
        let branches = find_nodes(&metrics, "golden.*");
        assert_eq!(branches.len(), 2);
        assert!(branches.iter().all(|node| !node.is_leaf));
        let leaves = find_nodes(&metrics, "golden.gauge.*");
        assert_eq!(leaves.len(), 1);
        assert_eq!(leaves[0].path, "golden.gauge.cpu");
        assert!(leaves[0].is_leaf);
        assert_eq!(leaves[0].intervals, vec![[100, 260]]);
    }

    #[test]
    fn consolidates_points_into_grid_buckets() {
        let values = consolidate_into_grid(
            &[(60, 2.0), (120, 4.0), (180, 6.0), (240, 8.0)],
            60,
            300,
            120,
        );
        assert_eq!(values, vec![Some(3.0), Some(7.0)]);
        let values = consolidate_into_grid(&[(60, 2.0), (180, 4.0)], 60, 300, 120);
        assert_eq!(values, vec![Some(2.0), Some(4.0)]);
    }
}
