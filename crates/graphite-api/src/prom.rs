use std::collections::BTreeMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;

const VERSION: &str = env!("CARGO_PKG_VERSION");
const BUCKETS: [f64; 11] = [
    0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0,
];
const KNOWN_ROUTES: [&str; 7] = [
    "render", "find", "expand", "index", "version", "root", "other",
];
const STARTER_FUNCTIONS: [&str; 12] = [
    "alias",
    "scale",
    "offset",
    "sumSeries",
    "averageSeries",
    "maxSeries",
    "minSeries",
    "derivative",
    "nonNegativeDerivative",
    "divideSeries",
    "movingAverage",
    "other",
];

pub struct Histogram {
    buckets: [AtomicU64; BUCKETS.len()],
    sum_micros: AtomicU64,
    count: AtomicU64,
}

impl Histogram {
    fn new() -> Self {
        Self {
            buckets: std::array::from_fn(|_| AtomicU64::new(0)),
            sum_micros: AtomicU64::new(0),
            count: AtomicU64::new(0),
        }
    }

    pub fn observe(&self, seconds: f64) {
        let seconds = if seconds.is_finite() && seconds >= 0.0 {
            seconds
        } else {
            0.0
        };
        self.count.fetch_add(1, Ordering::Relaxed);
        self.sum_micros
            .fetch_add((seconds * 1_000_000.0).round() as u64, Ordering::Relaxed);
        for (index, bound) in BUCKETS.iter().enumerate() {
            if seconds <= *bound {
                self.buckets[index].fetch_add(1, Ordering::Relaxed);
            }
        }
    }

    fn render(&self, name: &str, labels: &[(&str, &str)], out: &mut String) {
        for (index, bound) in BUCKETS.iter().enumerate() {
            out.push_str(&format!(
                "{name}_bucket{} {}\n",
                labels_with_le(labels, &bound.to_string()),
                self.buckets[index].load(Ordering::Relaxed)
            ));
        }
        let count = self.count.load(Ordering::Relaxed);
        out.push_str(&format!(
            "{name}_bucket{} {count}\n",
            labels_with_le(labels, "+Inf")
        ));
        let suffix = labels_prefix(labels);
        out.push_str(&format!(
            "{name}_sum{suffix} {}\n{name}_count{suffix} {count}\n",
            self.sum_micros.load(Ordering::Relaxed) as f64 / 1_000_000.0
        ));
    }
}

pub struct ApiMetrics {
    http_requests: Mutex<BTreeMap<(String, String, String), u64>>,
    query_errors: Mutex<BTreeMap<String, u64>>,
    http_errors: AtomicU64,
    clickhouse_queries: AtomicU64,
    clickhouse_query_errors: AtomicU64,
    clickhouse_query_rows: AtomicU64,
    render_functions: Mutex<BTreeMap<String, u64>>,
    request_duration: Mutex<BTreeMap<(String, String), Histogram>>,
    clickhouse_query_duration: Histogram,
}

impl ApiMetrics {
    pub fn new() -> Self {
        Self {
            http_requests: Mutex::new(BTreeMap::new()),
            query_errors: Mutex::new(
                KNOWN_ROUTES
                    .iter()
                    .map(|route| ((*route).to_string(), 0))
                    .collect(),
            ),
            http_errors: AtomicU64::new(0),
            clickhouse_queries: AtomicU64::new(0),
            clickhouse_query_errors: AtomicU64::new(0),
            clickhouse_query_rows: AtomicU64::new(0),
            render_functions: Mutex::new(
                STARTER_FUNCTIONS
                    .iter()
                    .map(|function| ((*function).to_string(), 0))
                    .collect(),
            ),
            request_duration: Mutex::new(BTreeMap::new()),
            clickhouse_query_duration: Histogram::new(),
        }
    }

    pub fn observe_http(&self, method: &str, route: &str, status: u16, seconds: f64) {
        let method = normalize_method(method);
        if let Ok(mut requests) = self.http_requests.lock() {
            *requests
                .entry((method.to_string(), route.to_string(), status.to_string()))
                .or_insert(0) += 1;
        }
        if status >= 400 {
            self.http_errors.fetch_add(1, Ordering::Relaxed);
            if let Ok(mut errors) = self.query_errors.lock() {
                *errors.entry(route.to_string()).or_insert(0) += 1;
            }
        }
        if let Ok(mut durations) = self.request_duration.lock() {
            durations
                .entry((method.to_string(), route.to_string()))
                .or_insert_with(Histogram::new)
                .observe(seconds);
        }
    }

    pub fn inc_function(&self, function: &str) {
        if let Ok(mut functions) = self.render_functions.lock() {
            *functions.entry(function.to_string()).or_insert(0) += 1;
        }
    }

    pub fn observe_clickhouse_query(&self, rows: usize, seconds: f64, ok: bool) {
        self.clickhouse_queries.fetch_add(1, Ordering::Relaxed);
        if ok {
            self.clickhouse_query_rows
                .fetch_add(rows as u64, Ordering::Relaxed);
        } else {
            self.clickhouse_query_errors.fetch_add(1, Ordering::Relaxed);
        }
        self.clickhouse_query_duration.observe(seconds);
    }

    pub fn render(&self) -> String {
        let mut out = String::new();

        push_counter_header(
            &mut out,
            "brownfield_graphite_api_http_requests_total",
            "HTTP requests handled by the Graphite API, by method, route and status.",
        );
        if let Ok(requests) = self.http_requests.lock() {
            let mut entries: Vec<_> = requests.iter().collect();
            entries.sort_by(|a, b| a.0.cmp(b.0));
            for ((method, route, status), value) in entries {
                out.push_str(&format!(
                    "brownfield_graphite_api_http_requests_total{{method=\"{method}\",route=\"{route}\",status=\"{status}\"}} {value}\n"
                ));
            }
        }

        push_counter(
            &mut out,
            "brownfield_graphite_api_http_errors_total",
            "HTTP responses with a 4xx or 5xx status.",
            self.http_errors.load(Ordering::Relaxed),
        );

        push_counter_header(
            &mut out,
            "brownfield_graphite_api_query_errors_total",
            "Graphite API requests that returned status >= 400, by route.",
        );
        if let Ok(errors) = self.query_errors.lock() {
            for (route, value) in errors.iter() {
                out.push_str(&format!(
                    "brownfield_graphite_api_query_errors_total{{route=\"{route}\"}} {value}\n"
                ));
            }
        }

        push_counter(
            &mut out,
            "brownfield_graphite_api_clickhouse_queries_total",
            "ClickHouse queries issued by the Graphite API.",
            self.clickhouse_queries.load(Ordering::Relaxed),
        );
        push_counter(
            &mut out,
            "brownfield_graphite_api_clickhouse_query_errors_total",
            "Failed ClickHouse queries.",
            self.clickhouse_query_errors.load(Ordering::Relaxed),
        );
        push_counter(
            &mut out,
            "brownfield_graphite_api_clickhouse_query_rows_total",
            "Rows returned by ClickHouse queries.",
            self.clickhouse_query_rows.load(Ordering::Relaxed),
        );

        push_counter_header(
            &mut out,
            "brownfield_graphite_api_render_function_requests_total",
            "Graphite function invocations in render requests, by function.",
        );
        if let Ok(functions) = self.render_functions.lock() {
            for (function, value) in functions.iter() {
                out.push_str(&format!(
                    "brownfield_graphite_api_render_function_requests_total{{function=\"{}\"}} {value}\n",
                    escape_label(function)
                ));
            }
        }

        out.push_str(
            "# HELP brownfield_graphite_api_http_request_duration_seconds Graphite API HTTP request duration.\n# TYPE brownfield_graphite_api_http_request_duration_seconds histogram\n",
        );
        if let Ok(durations) = self.request_duration.lock() {
            for ((method, route), histogram) in durations.iter() {
                let labels = [("method", method.as_str()), ("route", route.as_str())];
                histogram.render(
                    "brownfield_graphite_api_http_request_duration_seconds",
                    &labels,
                    &mut out,
                );
            }
        }

        out.push_str(
            "# HELP brownfield_graphite_api_clickhouse_query_duration_seconds ClickHouse query duration from the Graphite API.\n# TYPE brownfield_graphite_api_clickhouse_query_duration_seconds histogram\n",
        );
        self.clickhouse_query_duration.render(
            "brownfield_graphite_api_clickhouse_query_duration_seconds",
            &[],
            &mut out,
        );
        out.push_str(&format!(
            "# HELP brownfield_graphite_api_build_info Build information.\n# TYPE brownfield_graphite_api_build_info gauge\nbrownfield_graphite_api_build_info{{component=\"graphite-api\",version=\"{VERSION}\"}} 1\n"
        ));
        out
    }
}

fn normalize_method(method: &str) -> &'static str {
    match method.to_ascii_uppercase().as_str() {
        "GET" => "GET",
        "POST" => "POST",
        "HEAD" => "HEAD",
        "OPTIONS" => "OPTIONS",
        _ => "other",
    }
}

fn push_counter_header(out: &mut String, name: &str, help: &str) {
    out.push_str(&format!("# HELP {name} {help}\n# TYPE {name} counter\n"));
}

fn push_counter(out: &mut String, name: &str, help: &str, value: u64) {
    push_counter_header(out, name, help);
    out.push_str(&format!("{name} {value}\n"));
}

fn escape_label(value: &str) -> String {
    value
        .replace('\\', "\\\\")
        .replace('"', "\\\"")
        .replace('\n', "\\n")
}

fn labels_prefix(labels: &[(&str, &str)]) -> String {
    if labels.is_empty() {
        return String::new();
    }
    let rendered = labels
        .iter()
        .map(|(key, value)| format!("{key}=\"{}\"", escape_label(value)))
        .collect::<Vec<_>>()
        .join(",");
    format!("{{{rendered}}}")
}

fn labels_with_le(labels: &[(&str, &str)], le: &str) -> String {
    let mut parts = labels
        .iter()
        .map(|(key, value)| format!("{key}=\"{}\"", escape_label(value)))
        .collect::<Vec<_>>();
    parts.push(format!("le=\"{le}\""));
    format!("{{{}}}", parts.join(","))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn renders_histogram_buckets_and_function_labels() {
        let metrics = ApiMetrics::new();
        metrics.inc_function("sumSeries");
        metrics.observe_clickhouse_query(3, 0.02, true);
        metrics.observe_http("GET", "render", 200, 0.03);
        metrics.observe_http("GET", "render", 400, 0.04);
        let output = metrics.render();
        assert!(output.contains(
            "brownfield_graphite_api_render_function_requests_total{function=\"sumSeries\"} 1"
        ));
        assert!(output.contains(
            "brownfield_graphite_api_clickhouse_query_duration_seconds_bucket{le=\"0.025\"} 1"
        ));
        assert!(output.contains("brownfield_graphite_api_clickhouse_query_rows_total 3"));
        assert!(output.contains(
            "brownfield_graphite_api_http_requests_total{method=\"GET\",route=\"render\",status=\"200\"} 1"
        ));
        assert!(output.contains("brownfield_graphite_api_query_errors_total{route=\"render\"} 1"));
        assert!(output.contains(
            "brownfield_graphite_api_http_request_duration_seconds_count{method=\"GET\",route=\"render\"} 2"
        ));
        assert!(output.contains(
            "brownfield_graphite_api_http_request_duration_seconds_bucket{method=\"GET\",route=\"render\",le=\"0.05\"} 2"
        ));
        assert!(output.contains("brownfield_graphite_api_query_errors_total{route=\"find\"} 0"));
        assert!(!output.contains("\n\n# TYPE"));
    }
}
