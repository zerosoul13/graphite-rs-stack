mod functions;
mod prom;
mod query;
mod series;

use crate::functions::evaluate;
use crate::prom::ApiMetrics;
use crate::query::{ClickHouseSource, Config, MetricSource};
use crate::series::{align_window, find_nodes, now_unix, resolve_time, FindNode, Series};
use serde::Serialize;
use std::collections::BTreeMap;
use std::sync::Arc;
use std::thread;
use std::time::Instant;
use tiny_http::{Header, Method, Request, Response, Server};
use url::form_urlencoded;

struct AppState {
    config: Config,
    source: Arc<ClickHouseSource>,
    metrics: Arc<ApiMetrics>,
}

#[derive(Default)]
struct QueryParams {
    pairs: Vec<(String, String)>,
}

impl QueryParams {
    fn parse(query: &str) -> Self {
        let pairs = form_urlencoded::parse(query.as_bytes())
            .map(|(key, value)| (key.into_owned(), value.into_owned()))
            .collect();
        Self { pairs }
    }

    fn extend(&mut self, other: QueryParams) {
        self.pairs.extend(other.pairs);
    }

    fn get(&self, key: &str) -> Option<&str> {
        self.pairs
            .iter()
            .rev()
            .find(|(name, _)| name == key)
            .map(|(_, value)| value.as_str())
    }

    fn get_all(&self, key: &str) -> Vec<&str> {
        self.pairs
            .iter()
            .filter(|(name, _)| name == key)
            .map(|(_, value)| value.as_str())
            .collect()
    }
}

struct Reply {
    status: u16,
    content_type: &'static str,
    body: Vec<u8>,
}

impl Reply {
    fn text(status: u16, content_type: &'static str, body: impl Into<String>) -> Self {
        Self {
            status,
            content_type,
            body: body.into().into_bytes(),
        }
    }

    fn bytes(status: u16, content_type: &'static str, body: Vec<u8>) -> Self {
        Self {
            status,
            content_type,
            body,
        }
    }

    fn error(status: u16, message: impl AsRef<str>) -> Self {
        let body = serde_json::json!({"error": message.as_ref()}).to_string();
        Self {
            status,
            content_type: "application/json",
            body: body.into_bytes(),
        }
    }
}

#[derive(Serialize)]
struct FindJsonNode {
    path: String,
    is_leaf: bool,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    intervals: Vec<IntervalJson>,
}

#[derive(Serialize)]
struct IntervalJson {
    start: i64,
    end: i64,
}

#[derive(Serialize)]
struct FindMsgpackNode {
    path: String,
    is_leaf: bool,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    intervals: Vec<[i64; 2]>,
}

#[derive(Serialize)]
struct MsgpackSeries<'a> {
    name: &'a str,
    #[serde(rename = "pathExpression")]
    path_expression: &'a str,
    start: i64,
    end: i64,
    step: u64,
    values: &'a [Option<f64>],
    tags: &'a BTreeMap<String, String>,
}

#[derive(Serialize)]
struct JsonSeries {
    target: String,
    datapoints: Vec<(Option<f64>, i64)>,
    tags: BTreeMap<String, String>,
}

fn main() {
    let config = match Config::from_env() {
        Ok(config) => config,
        Err(error) => {
            eprintln!("graphite-api: configuration error: {error}");
            std::process::exit(2);
        }
    };
    let metrics = Arc::new(ApiMetrics::new());
    let source = Arc::new(ClickHouseSource::new(config.clone(), metrics.clone()));
    let state = Arc::new(AppState {
        config: config.clone(),
        source,
        metrics,
    });
    if !config.prometheus_addr.is_empty() {
        let prometheus_server = match Server::http(&config.prometheus_addr) {
            Ok(server) => server,
            Err(error) => {
                eprintln!(
                    "graphite-api: failed to bind Prometheus server on {}: {error}",
                    config.prometheus_addr
                );
                std::process::exit(1);
            }
        };
        eprintln!(
            "graphite-api: Prometheus metrics on http://{}",
            config.prometheus_addr
        );
        let prometheus_metrics = state.metrics.clone();
        thread::spawn(move || serve_prometheus(prometheus_server, prometheus_metrics));
    }
    let server = match Server::http(&config.http_addr) {
        Ok(server) => server,
        Err(error) => {
            eprintln!(
                "graphite-api: failed to bind HTTP server on {}: {error}",
                config.http_addr
            );
            std::process::exit(1);
        }
    };
    eprintln!("graphite-api: listening on http://{}", config.http_addr);
    for request in server.incoming_requests() {
        handle_request(request, &state);
    }
}

fn serve_prometheus(server: Server, metrics: Arc<ApiMetrics>) {
    for request in server.incoming_requests() {
        let method = request.method().clone();
        let path = request.url().split('?').next().unwrap_or("/");
        let (status, content_type, body) = if matches!(method, Method::Get | Method::Head) {
            match path {
                "/metrics" => (
                    200,
                    "text/plain; version=0.0.4; charset=utf-8",
                    metrics.render(),
                ),
                "/health" | "/healthz" => (200, "text/plain; charset=utf-8", "ok\n".to_string()),
                _ => (404, "text/plain; charset=utf-8", "not found\n".to_string()),
            }
        } else {
            (
                405,
                "text/plain; charset=utf-8",
                "method not allowed\n".to_string(),
            )
        };
        let header = Header::from_bytes("Content-Type", content_type).unwrap();
        let response = Response::from_string(body)
            .with_status_code(status)
            .with_header(header);
        let _ = request.respond(response);
    }
}

fn method_name(method: &Method) -> &'static str {
    match method {
        Method::Get => "GET",
        Method::Head => "HEAD",
        Method::Post => "POST",
        Method::Options => "OPTIONS",
        _ => "other",
    }
}

fn handle_request(mut request: Request, state: &AppState) {
    let started = Instant::now();
    let method = request.method().clone();
    let full_url = request.url().to_string();
    let (raw_path, query) = match full_url.split_once('?') {
        Some((path, query)) => (path, query),
        None => (full_url.as_str(), ""),
    };
    let path = normalized_path(raw_path);
    let route = route_name(path);

    let mut params = QueryParams::parse(query);
    let reply = if method == Method::Post {
        let content_type = header_value(&request, "content-type").unwrap_or_default();
        let mut body = String::new();
        if let Err(error) = request.as_reader().read_to_string(&mut body) {
            Reply::error(400, format!("failed to read request body: {error}"))
        } else {
            if content_type
                .to_ascii_lowercase()
                .starts_with("application/x-www-form-urlencoded")
            {
                params.extend(QueryParams::parse(&body));
            }
            dispatch(path, &params, state)
        }
    } else {
        dispatch(path, &params, state)
    };

    let header = Header::from_bytes("Content-Type", reply.content_type)
        .unwrap_or_else(|_| Header::from_bytes("Content-Type", "text/plain").unwrap());
    let response = Response::from_data(reply.body)
        .with_status_code(reply.status)
        .with_header(header);
    if let Err(error) = request.respond(response) {
        eprintln!("graphite-api: failed to send response: {error}");
    }
    state.metrics.observe_http(
        method_name(&method),
        route,
        reply.status,
        started.elapsed().as_secs_f64(),
    );
}

fn header_value(request: &Request, name: &str) -> Option<String> {
    request
        .headers()
        .iter()
        .find(|header| {
            header
                .field
                .as_str()
                .as_bytes()
                .eq_ignore_ascii_case(name.as_bytes())
        })
        .map(|header| header.value.as_str().to_string())
}

fn normalized_path(raw_path: &str) -> &str {
    let trimmed = raw_path.trim_end_matches('/');
    if trimmed.is_empty() {
        "/"
    } else {
        trimmed
    }
}

fn route_name(path: &str) -> &'static str {
    match path {
        "/render" => "render",
        "/metrics" => "find",
        "/metrics/find" => "find",
        "/metrics/expand" => "expand",
        "/metrics/index.json" => "index",
        "/version" => "version",
        "/" => "root",
        _ => "other",
    }
}

fn dispatch(path: &str, params: &QueryParams, state: &AppState) -> Reply {
    match path {
        "/healthz" => Reply::text(200, "text/plain; charset=utf-8", "ok\n"),
        "/readyz" => {
            if state.source.ping() {
                Reply::text(200, "text/plain; charset=utf-8", "ready\n")
            } else {
                Reply::text(503, "text/plain; charset=utf-8", "clickhouse unavailable\n")
            }
        }
        "/metrics" if state.config.prometheus_addr.is_empty() => Reply::text(
            200,
            "text/plain; version=0.0.4; charset=utf-8",
            state.metrics.render(),
        ),
        "/metrics" => handle_find(params, state),
        "/metrics/find" => handle_find(params, state),
        "/metrics/index.json" => handle_index(state),
        "/render" => handle_render(params, state),
        _ => Reply::error(404, "not found"),
    }
}

fn handle_find(params: &QueryParams, state: &AppState) -> Reply {
    let query = match params.get("query").or_else(|| params.get("q")) {
        Some(query) => query,
        None => return Reply::error(400, "missing required query parameter"),
    };
    let metadata = match state.source.metric_meta() {
        Ok(metadata) => metadata,
        Err(error) => return Reply::error(503, error),
    };
    let nodes: Vec<FindNode> = find_nodes(&metadata, query);
    let format = params.get("format").unwrap_or("json").to_ascii_lowercase();
    match format.as_str() {
        "json" => {
            let payload: Vec<FindJsonNode> = nodes
                .into_iter()
                .map(|node| FindJsonNode {
                    path: node.path,
                    is_leaf: node.is_leaf,
                    intervals: node
                        .intervals
                        .into_iter()
                        .map(|[start, end]| IntervalJson { start, end })
                        .collect(),
                })
                .collect();
            encode_json(200, &payload)
        }
        "msgpack" => {
            let payload: Vec<FindMsgpackNode> = nodes
                .into_iter()
                .map(|node| FindMsgpackNode {
                    path: node.path,
                    is_leaf: node.is_leaf,
                    intervals: node.intervals,
                })
                .collect();
            match rmp_serde::to_vec_named(&payload) {
                Ok(bytes) => Reply::bytes(200, "application/x-msgpack", bytes),
                Err(error) => Reply::error(500, format!("failed to encode msgpack: {error}")),
            }
        }
        other => Reply::error(
            400,
            format!("unsupported find format `{other}`; supported: json, msgpack"),
        ),
    }
}

fn handle_index(state: &AppState) -> Reply {
    let metadata = match state.source.metric_meta() {
        Ok(metadata) => metadata,
        Err(error) => return Reply::error(503, error),
    };
    let names: Vec<String> = metadata.into_iter().map(|metric| metric.name).collect();
    encode_json(200, &names)
}

fn handle_render(params: &QueryParams, state: &AppState) -> Reply {
    let targets = params.get_all("target");
    if targets.is_empty() {
        return Reply::error(400, "missing required target parameter");
    }
    let now = now_unix();
    let reference_now = match params.get("now") {
        Some(value) => match resolve_time(value, now) {
            Ok(value) => value,
            Err(error) => return Reply::error(400, error),
        },
        None => now,
    };
    let from_expr = params.get("from").unwrap_or("-1h");
    let until_expr = params.get("until").unwrap_or("now");
    let from = match resolve_time(from_expr, reference_now) {
        Ok(value) => value,
        Err(error) => return Reply::error(400, error),
    };
    let until = match resolve_time(until_expr, reference_now) {
        Ok(value) => value,
        Err(error) => return Reply::error(400, error),
    };
    let max_data_points = match params.get("maxDataPoints") {
        Some(value) => match value.parse::<u64>() {
            Ok(parsed) => Some(parsed),
            Err(_) => return Reply::error(400, "maxDataPoints must be a non-negative integer"),
        },
        None => None,
    };
    let (start, end, step) = match align_window(
        from,
        until,
        state.config.default_step_seconds,
        max_data_points,
        state.config.max_range_seconds,
    ) {
        Ok(window) => window,
        Err(error) => return Reply::error(400, error),
    };

    let format = params.get("format").unwrap_or("json").to_ascii_lowercase();
    if !matches!(format.as_str(), "json" | "msgpack" | "csv") {
        return Reply::error(
            400,
            format!("unsupported render format `{format}`; supported: json, msgpack, csv"),
        );
    }

    let mut all_series = Vec::new();
    for target in targets {
        match evaluate(
            state.source.as_ref(),
            state.metrics.as_ref(),
            target,
            start,
            end,
            step,
        ) {
            Ok(series) => all_series.extend(series),
            Err(error) => return Reply::error(400, format!("{target}: {error}")),
        }
    }

    match format.as_str() {
        "msgpack" => {
            let payload: Vec<MsgpackSeries<'_>> = all_series
                .iter()
                .map(|series| MsgpackSeries {
                    name: &series.name,
                    path_expression: &series.path_expr,
                    start: series.start,
                    end: series.end,
                    step: series.step,
                    values: &series.values,
                    tags: &series.tags,
                })
                .collect();
            match rmp_serde::to_vec_named(&payload) {
                Ok(bytes) => Reply::bytes(200, "application/x-msgpack", bytes),
                Err(error) => Reply::error(500, format!("failed to encode msgpack: {error}")),
            }
        }
        "csv" => Reply::text(200, "text/csv; charset=utf-8", render_csv(&all_series)),
        _ => {
            let payload: Vec<JsonSeries> = all_series
                .iter()
                .map(|series| JsonSeries {
                    target: series.name.clone(),
                    datapoints: series
                        .values
                        .iter()
                        .enumerate()
                        .map(|(index, value)| {
                            (*value, series.start + index as i64 * series.step as i64)
                        })
                        .collect(),
                    tags: series.tags.clone(),
                })
                .collect();
            encode_json(200, &payload)
        }
    }
}

fn encode_json<T: Serialize>(status: u16, value: &T) -> Reply {
    match serde_json::to_vec(value) {
        Ok(bytes) => Reply::bytes(status, "application/json", bytes),
        Err(error) => Reply::error(500, format!("failed to encode JSON: {error}")),
    }
}

fn render_csv(series: &[Series]) -> String {
    if series.is_empty() {
        return "Target\n".into();
    }
    let first = &series[0];
    let mut out = String::from("Target");
    for index in 0..first.values.len() {
        out.push(',');
        out.push_str(&(first.start + index as i64 * first.step as i64).to_string());
    }
    out.push('\n');
    for item in series {
        out.push_str(&csv_field(&item.name));
        for value in &item.values {
            out.push(',');
            if let Some(value) = value {
                out.push_str(&value.to_string());
            }
        }
        out.push('\n');
    }
    out
}

fn csv_field(value: &str) -> String {
    if value.contains(',') || value.contains('"') || value.contains('\n') {
        format!("\"{}\"", value.replace('"', "\"\""))
    } else {
        value.to_string()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_paths_and_query_params() {
        assert_eq!(normalized_path("/render/"), "/render");
        assert_eq!(normalized_path("/"), "/");
        let params = QueryParams::parse("target=a&target=b&from=-1h&format=msgpack");
        assert_eq!(params.get("from"), Some("-1h"));
        assert_eq!(params.get_all("target"), vec!["a", "b"]);
    }
}
