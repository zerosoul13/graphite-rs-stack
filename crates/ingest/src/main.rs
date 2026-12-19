use crossbeam_channel::{bounded, Receiver, RecvTimeoutError, Sender};
use serde::Serialize;
use signal_hook::consts::{SIGINT, SIGTERM};
use signal_hook::flag;
use std::collections::VecDeque;
use std::env;
use std::io::{BufRead, BufReader};
use std::net::{TcpListener, UdpSocket};
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU64, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tiny_http::{Header, Response, Server};
use url::Url;

const VERSION: &str = env!("CARGO_PKG_VERSION");
const BUCKETS: [f64; 11] = [
    0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0,
];

#[derive(Clone, Debug)]
struct Config {
    clickhouse_url: String,
    database: String,
    table: String,
    user: String,
    password: String,
    carbon_addr: String,
    udp_addr: String,
    http_addr: String,
    batch_max_points: usize,
    batch_max_wait_ms: u64,
    retention_seconds: i64,
    future_skew_seconds: i64,
}

impl Config {
    fn from_env() -> Result<Self, String> {
        let config = Self {
            clickhouse_url: env_or("CLICKHOUSE_URL", "http://127.0.0.1:8123"),
            database: env_or("CLICKHOUSE_DATABASE", "graphite"),
            table: env_or("CLICKHOUSE_TABLE", "metrics"),
            user: env_or("CLICKHOUSE_USER", "brownfield"),
            password: env_or("CLICKHOUSE_PASSWORD", "brownfield-demo"),
            carbon_addr: env_or("CARBON_ADDR", "0.0.0.0:2003"),
            udp_addr: env_or("UDP_ADDR", "0.0.0.0:2003"),
            http_addr: env_or("HTTP_ADDR", "0.0.0.0:9100"),
            batch_max_points: env_parse("BATCH_MAX_POINTS", 500)?,
            batch_max_wait_ms: env_parse("BATCH_MAX_WAIT_MS", 500)?,
            retention_seconds: env_parse("RETENTION_SECONDS", 30 * 24 * 60 * 60)?,
            future_skew_seconds: env_parse("FUTURE_SKEW_SECONDS", 300)?,
        };
        if !valid_identifier(&config.database) || !valid_identifier(&config.table) {
            return Err(
                "CLICKHOUSE_DATABASE and CLICKHOUSE_TABLE must be simple SQL identifiers".into(),
            );
        }
        if config.batch_max_points == 0 {
            return Err("BATCH_MAX_POINTS must be greater than zero".into());
        }
        Ok(config)
    }
}

fn env_or(name: &str, default: &str) -> String {
    env::var(name).unwrap_or_else(|_| default.to_string())
}

fn env_parse<T: std::str::FromStr>(name: &str, default: T) -> Result<T, String> {
    match env::var(name) {
        Ok(value) => value
            .parse::<T>()
            .map_err(|_| format!("invalid value for {name}: {value}")),
        Err(_) => Ok(default),
    }
}

fn valid_identifier(value: &str) -> bool {
    let mut chars = value.chars();
    matches!(chars.next(), Some(c) if c.is_ascii_alphabetic() || c == '_')
        && chars.all(|c| c.is_ascii_alphanumeric() || c == '_')
}

#[derive(Clone, Serialize)]
struct Point {
    metric: String,
    value: f64,
    timestamp: i64,
}

struct Histogram {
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

    fn observe(&self, seconds: f64) {
        self.count.fetch_add(1, Ordering::Relaxed);
        self.sum_micros.fetch_add(
            (seconds.max(0.0) * 1_000_000.0).round() as u64,
            Ordering::Relaxed,
        );
        for (index, bound) in BUCKETS.iter().enumerate() {
            if seconds <= *bound {
                self.buckets[index].fetch_add(1, Ordering::Relaxed);
            }
        }
    }

    fn render(&self, name: &str, help: &str, out: &mut String) {
        out.push_str(&format!("# HELP {name} {help}\n# TYPE {name} histogram\n"));
        for (index, bound) in BUCKETS.iter().enumerate() {
            out.push_str(&format!(
                "{name}_bucket{{le=\"{bound}\"}} {}\n",
                self.buckets[index].load(Ordering::Relaxed)
            ));
        }
        let count = self.count.load(Ordering::Relaxed);
        out.push_str(&format!("{name}_bucket{{le=\"+Inf\"}} {count}\n"));
        out.push_str(&format!(
            "{name}_sum {}\n{name}_count {count}\n",
            self.sum_micros.load(Ordering::Relaxed) as f64 / 1_000_000.0
        ));
    }
}

struct Metrics {
    tcp_received: AtomicU64,
    udp_received: AtomicU64,
    accepted: AtomicU64,
    rejected_parse: AtomicU64,
    rejected_invalid: AtomicU64,
    rejected_retention: AtomicU64,
    rejected_queue_full: AtomicU64,
    rows_written: AtomicU64,
    write_errors: AtomicU64,
    batches_written: AtomicU64,
    queue_depth: AtomicI64,
    write_duration: Histogram,
}

impl Metrics {
    fn new() -> Self {
        Self {
            tcp_received: AtomicU64::new(0),
            udp_received: AtomicU64::new(0),
            accepted: AtomicU64::new(0),
            rejected_parse: AtomicU64::new(0),
            rejected_invalid: AtomicU64::new(0),
            rejected_retention: AtomicU64::new(0),
            rejected_queue_full: AtomicU64::new(0),
            rows_written: AtomicU64::new(0),
            write_errors: AtomicU64::new(0),
            batches_written: AtomicU64::new(0),
            queue_depth: AtomicI64::new(0),
            write_duration: Histogram::new(),
        }
    }

    fn render(&self) -> String {
        let mut out = String::new();
        push_counter_header(
            &mut out,
            "brownfield_ingest_points_received_total",
            "Carbon plaintext points received by protocol.",
        );
        out.push_str(&format!(
            "brownfield_ingest_points_received_total{{protocol=\"tcp\"}} {}\n",
            self.tcp_received.load(Ordering::Relaxed)
        ));
        out.push_str(&format!(
            "brownfield_ingest_points_received_total{{protocol=\"udp\"}} {}\n",
            self.udp_received.load(Ordering::Relaxed)
        ));
        push_counter(
            &mut out,
            "brownfield_ingest_points_accepted_total",
            "Points accepted by validation and queued for ClickHouse.",
            self.accepted.load(Ordering::Relaxed),
        );
        push_counter_header(
            &mut out,
            "brownfield_ingest_points_rejected_total",
            "Points rejected before reaching ClickHouse, by reason.",
        );
        for (reason, value) in [
            ("parse", self.rejected_parse.load(Ordering::Relaxed)),
            ("invalid", self.rejected_invalid.load(Ordering::Relaxed)),
            ("retention", self.rejected_retention.load(Ordering::Relaxed)),
            (
                "queue_full",
                self.rejected_queue_full.load(Ordering::Relaxed),
            ),
        ] {
            out.push_str(&format!(
                "brownfield_ingest_points_rejected_total{{reason=\"{reason}\"}} {value}\n"
            ));
        }
        push_counter(
            &mut out,
            "brownfield_ingest_clickhouse_rows_written_total",
            "Rows written to ClickHouse.",
            self.rows_written.load(Ordering::Relaxed),
        );
        push_counter(
            &mut out,
            "brownfield_ingest_clickhouse_write_errors_total",
            "Failed ClickHouse write attempts.",
            self.write_errors.load(Ordering::Relaxed),
        );
        push_counter(
            &mut out,
            "brownfield_ingest_clickhouse_batches_written_total",
            "Successful ClickHouse batches.",
            self.batches_written.load(Ordering::Relaxed),
        );
        push_gauge(
            &mut out,
            "brownfield_ingest_queue_depth",
            "Points waiting to be written to ClickHouse.",
            self.queue_depth.load(Ordering::Relaxed).max(0) as f64,
        );
        self.write_duration.render(
            "brownfield_ingest_clickhouse_write_duration_seconds",
            "ClickHouse batch write duration.",
            &mut out,
        );
        out.push_str(&format!(
            "# HELP brownfield_ingest_build_info Build information.\n# TYPE brownfield_ingest_build_info gauge\nbrownfield_ingest_build_info{{component=\"ingest\",version=\"{VERSION}\"}} 1\n"
        ));
        out
    }
}

fn push_counter_header(out: &mut String, name: &str, help: &str) {
    out.push_str(&format!("# HELP {name} {help}\n# TYPE {name} counter\n"));
}

fn push_counter(out: &mut String, name: &str, help: &str, value: u64) {
    push_counter_header(out, name, help);
    out.push_str(&format!("{name} {value}\n"));
}

fn push_gauge(out: &mut String, name: &str, help: &str, value: f64) {
    out.push_str(&format!(
        "# HELP {name} {help}\n# TYPE {name} gauge\n{name} {value}\n"
    ));
}

enum RejectReason {
    Parse,
    Invalid,
    Retention,
}

fn now_unix() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn valid_metric_name(metric: &str) -> bool {
    !metric.is_empty()
        && metric.len() <= 512
        && metric.bytes().all(|byte| {
            byte.is_ascii_graphic()
                && !matches!(
                    byte,
                    b'\''
                        | b'"'
                        | b'\\'
                        | b','
                        | b'('
                        | b')'
                        | b'{'
                        | b'}'
                        | b'['
                        | b']'
                        | b'*'
                        | b'?'
                )
        })
}

/// Mirrors Go's float64-to-int64 conversion used by go-carbon and the pinned
/// oracle (`strconv.ParseFloat` + `int64(tsf)`): fractions truncate toward
/// zero and out-of-range values map to `i64::MIN`.
fn go_int64(value: f64) -> i64 {
    const LIMIT: f64 = 9_223_372_036_854_775_808.0;
    if !(-LIMIT..LIMIT).contains(&value) {
        i64::MIN
    } else {
        value as i64
    }
}

fn parse_point(line: &str, config: &Config, now: i64) -> Result<Point, RejectReason> {
    let fields: Vec<&str> = line.split_whitespace().collect();
    if fields.len() < 2 || fields.len() > 3 {
        return Err(RejectReason::Parse);
    }
    let metric = fields[0];
    if !valid_metric_name(metric) {
        return Err(RejectReason::Invalid);
    }
    let value = fields[1]
        .parse::<f64>()
        .map_err(|_| RejectReason::Invalid)?;
    if !value.is_finite() {
        return Err(RejectReason::Invalid);
    }
    let timestamp = if fields.len() == 3 {
        let timestamp_f = fields[2]
            .parse::<f64>()
            .map_err(|_| RejectReason::Invalid)?;
        if timestamp_f.is_nan() {
            return Err(RejectReason::Invalid);
        }
        go_int64(timestamp_f)
    } else {
        now
    };
    if timestamp < now - config.retention_seconds || timestamp > now + config.future_skew_seconds {
        return Err(RejectReason::Retention);
    }
    Ok(Point {
        metric: metric.to_string(),
        value,
        timestamp,
    })
}

fn handle_payload(
    payload: &str,
    protocol: &str,
    config: &Config,
    metrics: &Metrics,
    tx: &Sender<Point>,
) {
    let now = now_unix();
    for line in payload.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        match protocol {
            "tcp" => {
                metrics.tcp_received.fetch_add(1, Ordering::Relaxed);
            }
            _ => {
                metrics.udp_received.fetch_add(1, Ordering::Relaxed);
            }
        }
        match parse_point(line, config, now) {
            Ok(point) => {
                metrics.queue_depth.fetch_add(1, Ordering::Relaxed);
                if tx.send(point).is_err() {
                    metrics.queue_depth.fetch_sub(1, Ordering::Relaxed);
                    return;
                }
                metrics.accepted.fetch_add(1, Ordering::Relaxed);
            }
            Err(RejectReason::Parse) => {
                metrics.rejected_parse.fetch_add(1, Ordering::Relaxed);
            }
            Err(RejectReason::Invalid) => {
                metrics.rejected_invalid.fetch_add(1, Ordering::Relaxed);
            }
            Err(RejectReason::Retention) => {
                metrics.rejected_retention.fetch_add(1, Ordering::Relaxed);
            }
        }
    }
}

fn tcp_listener(
    config: Config,
    metrics: Arc<Metrics>,
    tx: Sender<Point>,
    shutdown: Arc<AtomicBool>,
) {
    let listener = match TcpListener::bind(&config.carbon_addr) {
        Ok(listener) => listener,
        Err(error) => {
            eprintln!("ingest: failed to bind TCP {}: {error}", config.carbon_addr);
            return;
        }
    };
    let _ = listener.set_nonblocking(true);
    while !shutdown.load(Ordering::Relaxed) {
        match listener.accept() {
            Ok((stream, _peer)) => {
                let _ = stream.set_nonblocking(false);
                let config = config.clone();
                let metrics = metrics.clone();
                let tx = tx.clone();
                thread::spawn(move || {
                    let mut reader = BufReader::new(stream);
                    let mut buffer = Vec::new();
                    loop {
                        buffer.clear();
                        match reader.read_until(b'\n', &mut buffer) {
                            Ok(0) => break,
                            Ok(_) => {
                                if buffer.len() > 65_536 {
                                    metrics.rejected_parse.fetch_add(1, Ordering::Relaxed);
                                    break;
                                }
                                let line = String::from_utf8_lossy(&buffer);
                                handle_payload(&line, "tcp", &config, &metrics, &tx);
                            }
                            Err(_) => break,
                        }
                    }
                });
            }
            Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(50));
            }
            Err(error) => {
                eprintln!("ingest: TCP accept error: {error}");
                thread::sleep(Duration::from_millis(100));
            }
        }
    }
}

fn udp_listener(
    config: Config,
    metrics: Arc<Metrics>,
    tx: Sender<Point>,
    shutdown: Arc<AtomicBool>,
) {
    let socket = match UdpSocket::bind(&config.udp_addr) {
        Ok(socket) => socket,
        Err(error) => {
            eprintln!("ingest: failed to bind UDP {}: {error}", config.udp_addr);
            return;
        }
    };
    let _ = socket.set_read_timeout(Some(Duration::from_millis(250)));
    let mut buffer = [0u8; 65_535];
    while !shutdown.load(Ordering::Relaxed) {
        match socket.recv_from(&mut buffer) {
            Ok((length, _peer)) => {
                let payload = String::from_utf8_lossy(&buffer[..length]);
                handle_payload(&payload, "udp", &config, &metrics, &tx);
            }
            Err(error)
                if error.kind() == std::io::ErrorKind::WouldBlock
                    || error.kind() == std::io::ErrorKind::TimedOut => {}
            Err(error) => {
                eprintln!("ingest: UDP receive error: {error}");
            }
        }
    }
}

fn try_write_batch(
    agent: &ureq::Agent,
    config: &Config,
    metrics: &Metrics,
    batch: &[Point],
) -> Result<(), String> {
    if batch.is_empty() {
        return Ok(());
    }
    let sql = format!(
        "INSERT INTO {}.{} (metric, value, timestamp) FORMAT JSONEachRow",
        config.database, config.table
    );
    let mut url =
        Url::parse(&config.clickhouse_url).map_err(|e| format!("invalid ClickHouse URL: {e}"))?;
    url.query_pairs_mut().append_pair("query", &sql);
    let body = batch
        .iter()
        .map(|point| serde_json::to_string(point).map_err(|e| e.to_string()))
        .collect::<Result<Vec<_>, _>>()?
        .join("\n");
    let started = Instant::now();
    match agent
        .post(url.as_str())
        .set("X-ClickHouse-User", &config.user)
        .set("X-ClickHouse-Key", &config.password)
        .set("Content-Type", "application/x-ndjson")
        .send_string(&body)
    {
        Ok(response) if response.status() == 200 => {
            metrics
                .write_duration
                .observe(started.elapsed().as_secs_f64());
            Ok(())
        }
        Ok(response) => {
            let status = response.status();
            let body = response.into_string().unwrap_or_default();
            Err(format!("ClickHouse HTTP {status}: {body}"))
        }
        Err(error) => Err(format!("ClickHouse request failed: {error}")),
    }
}

fn writer_loop(
    rx: Receiver<Point>,
    config: Config,
    metrics: Arc<Metrics>,
    shutdown: Arc<AtomicBool>,
) {
    let agent = ureq::AgentBuilder::new()
        .timeout(Duration::from_secs(10))
        .build();
    let mut pending: VecDeque<Point> = VecDeque::new();
    let mut last_error_log = Instant::now() - Duration::from_secs(60);

    loop {
        if !pending.is_empty() {
            let batch_size = pending.len().min(config.batch_max_points);
            let batch: Vec<Point> = pending.drain(..batch_size).collect();
            match try_write_batch(&agent, &config, &metrics, &batch) {
                Ok(()) => {
                    metrics
                        .rows_written
                        .fetch_add(batch.len() as u64, Ordering::Relaxed);
                    metrics.batches_written.fetch_add(1, Ordering::Relaxed);
                    metrics
                        .queue_depth
                        .fetch_sub(batch.len() as i64, Ordering::Relaxed);
                    continue;
                }
                Err(error) => {
                    metrics.write_errors.fetch_add(1, Ordering::Relaxed);
                    if last_error_log.elapsed() >= Duration::from_secs(5) {
                        eprintln!("ingest: ClickHouse write failed, retaining batch: {error}");
                        last_error_log = Instant::now();
                    }
                    for point in batch.into_iter().rev() {
                        pending.push_front(point);
                    }
                    thread::sleep(Duration::from_millis(500));
                    continue;
                }
            }
        }

        if shutdown.load(Ordering::Relaxed) {
            let mut drained = VecDeque::new();
            while let Ok(point) = rx.try_recv() {
                drained.push_back(point);
            }
            while !drained.is_empty() {
                let batch_size = drained.len().min(config.batch_max_points);
                let batch: Vec<Point> = drained.drain(..batch_size).collect();
                if try_write_batch(&agent, &config, &metrics, &batch).is_ok() {
                    metrics
                        .rows_written
                        .fetch_add(batch.len() as u64, Ordering::Relaxed);
                    metrics.batches_written.fetch_add(1, Ordering::Relaxed);
                    metrics
                        .queue_depth
                        .fetch_sub(batch.len() as i64, Ordering::Relaxed);
                } else {
                    break;
                }
            }
            break;
        }

        match rx.recv_timeout(Duration::from_millis(config.batch_max_wait_ms)) {
            Ok(first) => {
                let deadline = Instant::now() + Duration::from_millis(config.batch_max_wait_ms);
                let mut batch = vec![first];
                while batch.len() < config.batch_max_points {
                    let remaining = deadline.saturating_duration_since(Instant::now());
                    if remaining.is_zero() {
                        break;
                    }
                    match rx.recv_timeout(remaining) {
                        Ok(point) => batch.push(point),
                        Err(RecvTimeoutError::Timeout) | Err(RecvTimeoutError::Disconnected) => {
                            break
                        }
                    }
                }
                match try_write_batch(&agent, &config, &metrics, &batch) {
                    Ok(()) => {
                        metrics
                            .rows_written
                            .fetch_add(batch.len() as u64, Ordering::Relaxed);
                        metrics.batches_written.fetch_add(1, Ordering::Relaxed);
                        metrics
                            .queue_depth
                            .fetch_sub(batch.len() as i64, Ordering::Relaxed);
                    }
                    Err(error) => {
                        metrics.write_errors.fetch_add(1, Ordering::Relaxed);
                        if last_error_log.elapsed() >= Duration::from_secs(5) {
                            eprintln!("ingest: ClickHouse write failed, retaining batch: {error}");
                            last_error_log = Instant::now();
                        }
                        for point in batch.into_iter().rev() {
                            pending.push_front(point);
                        }
                        if pending.len() > 200_000 {
                            let excess = pending.len() - 200_000;
                            for _ in 0..excess {
                                pending.pop_front();
                            }
                            metrics
                                .rejected_queue_full
                                .fetch_add(excess as u64, Ordering::Relaxed);
                            metrics
                                .queue_depth
                                .fetch_sub(excess as i64, Ordering::Relaxed);
                        }
                        thread::sleep(Duration::from_millis(500));
                    }
                }
            }
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => break,
        }
    }
}

fn clickhouse_ping(agent: &ureq::Agent, config: &Config) -> bool {
    let Ok(mut url) = Url::parse(&config.clickhouse_url) else {
        return false;
    };
    url.query_pairs_mut().append_pair("query", "SELECT 1");
    matches!(
        agent
            .get(url.as_str())
            .set("X-ClickHouse-User", &config.user)
            .set("X-ClickHouse-Key", &config.password)
            .call(),
        Ok(response) if response.status() == 200
    )
}

fn respond(request: tiny_http::Request, status: u16, content_type: &str, body: String) {
    let header = Header::from_bytes("Content-Type", content_type).unwrap();
    let _ = request.respond(
        Response::from_string(body)
            .with_status_code(status)
            .with_header(header),
    );
}

fn http_server(config: Config, metrics: Arc<Metrics>, shutdown: Arc<AtomicBool>) {
    let server = match Server::http(&config.http_addr) {
        Ok(server) => server,
        Err(error) => {
            eprintln!(
                "ingest: failed to start HTTP server on {}: {error}",
                config.http_addr
            );
            return;
        }
    };
    let agent = ureq::AgentBuilder::new()
        .timeout(Duration::from_secs(2))
        .build();
    while !shutdown.load(Ordering::Relaxed) {
        match server.recv_timeout(Duration::from_millis(200)) {
            Ok(Some(request)) => {
                let path = request.url().split('?').next().unwrap_or("/");
                if request.method() == &tiny_http::Method::Options {
                    respond(request, 204, "text/plain", String::new());
                    continue;
                }
                match path {
                    "/healthz" => respond(request, 200, "text/plain; charset=utf-8", "ok\n".into()),
                    "/readyz" => {
                        if clickhouse_ping(&agent, &config) {
                            respond(request, 200, "text/plain; charset=utf-8", "ready\n".into());
                        } else {
                            respond(
                                request,
                                503,
                                "text/plain; charset=utf-8",
                                "clickhouse unavailable\n".into(),
                            );
                        }
                    }
                    "/metrics" => respond(
                        request,
                        200,
                        "text/plain; version=0.0.4; charset=utf-8",
                        metrics.render(),
                    ),
                    _ => respond(
                        request,
                        404,
                        "text/plain; charset=utf-8",
                        "not found\n".into(),
                    ),
                }
            }
            Ok(None) => {}
            Err(error) => {
                eprintln!("ingest: HTTP receive error: {error}");
            }
        }
    }
}

fn main() {
    let config = match Config::from_env() {
        Ok(config) => config,
        Err(error) => {
            eprintln!("ingest: configuration error: {error}");
            std::process::exit(2);
        }
    };
    let metrics = Arc::new(Metrics::new());
    let shutdown = Arc::new(AtomicBool::new(false));
    let _ = flag::register(SIGINT, shutdown.clone());
    let _ = flag::register(SIGTERM, shutdown.clone());

    let (tx, rx) = bounded::<Point>(100_000);

    let writer_config = config.clone();
    let writer_metrics = metrics.clone();
    let writer_shutdown = shutdown.clone();
    let writer = thread::spawn(move || {
        writer_loop(rx, writer_config, writer_metrics, writer_shutdown);
    });

    let tcp_config = config.clone();
    let tcp_metrics = metrics.clone();
    let tcp_tx = tx.clone();
    let tcp_shutdown = shutdown.clone();
    thread::spawn(move || tcp_listener(tcp_config, tcp_metrics, tcp_tx, tcp_shutdown));

    let udp_config = config.clone();
    let udp_metrics = metrics.clone();
    let udp_tx = tx.clone();
    let udp_shutdown = shutdown.clone();
    thread::spawn(move || udp_listener(udp_config, udp_metrics, udp_tx, udp_shutdown));

    http_server(config.clone(), metrics.clone(), shutdown.clone());
    drop(tx);
    let _ = writer.join();
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_config() -> Config {
        Config {
            clickhouse_url: "http://127.0.0.1:8123".into(),
            database: "graphite".into(),
            table: "metrics".into(),
            user: "brownfield".into(),
            password: "test".into(),
            carbon_addr: "127.0.0.1:0".into(),
            udp_addr: "127.0.0.1:0".into(),
            http_addr: "127.0.0.1:0".into(),
            batch_max_points: 10,
            batch_max_wait_ms: 100,
            retention_seconds: 30 * 24 * 60 * 60,
            future_skew_seconds: 300,
        }
    }

    #[test]
    fn parses_a_valid_plaintext_point() {
        let point = parse_point(
            "golden.gauge.cpu 42.5 1766000000",
            &test_config(),
            1766000100,
        )
        .unwrap_or_else(|_| panic!("valid point rejected"));
        assert_eq!(point.metric, "golden.gauge.cpu");
        assert_eq!(point.value, 42.5);
        assert_eq!(point.timestamp, 1766000000);
    }

    #[test]
    fn truncates_fractional_timestamps_like_go_carbon() {
        let config = test_config();
        let point = parse_point("gold.malformed.floatts 5 1766000000.9", &config, 1766000100)
            .unwrap_or_else(|_| panic!("fractional timestamp should be accepted"));
        assert_eq!(point.timestamp, 1766000000);
        let point = parse_point("golden.gauge.cpu 1 1766000000.1", &config, 1766000100)
            .unwrap_or_else(|_| panic!("fractional timestamp should be accepted"));
        assert_eq!(point.timestamp, 1766000000);
    }

    #[test]
    fn rejects_nan_and_non_numeric_timestamps() {
        let config = test_config();
        assert!(matches!(
            parse_point("golden.gauge.cpu 1 NaN", &config, 1766000100),
            Err(RejectReason::Invalid)
        ));
        assert!(matches!(
            parse_point("golden.gauge.cpu 1 not-a-timestamp", &config, 1766000100),
            Err(RejectReason::Invalid)
        ));
    }

    #[test]
    fn rejects_bad_value_and_bad_metric_names() {
        let config = test_config();
        assert!(matches!(
            parse_point("golden.gauge.cpu nope 1766000000", &config, 1766000100),
            Err(RejectReason::Invalid)
        ));
        assert!(matches!(
            parse_point("golden.gauge.* 1 1766000000", &config, 1766000100),
            Err(RejectReason::Invalid)
        ));
    }

    #[test]
    fn rejects_out_of_retention_and_future_points() {
        let config = test_config();
        assert!(matches!(
            parse_point("golden.gauge.cpu 1 1", &config, 1766000100),
            Err(RejectReason::Retention)
        ));
        assert!(matches!(
            parse_point("golden.gauge.cpu 1 1766001000", &config, 1766000100),
            Err(RejectReason::Retention)
        ));
    }

    #[test]
    fn histogram_buckets_are_cumulative() {
        let histogram = Histogram::new();
        histogram.observe(0.003);
        histogram.observe(0.08);
        assert_eq!(histogram.buckets[0].load(Ordering::Relaxed), 1);
        assert_eq!(histogram.buckets[4].load(Ordering::Relaxed), 2);
        assert_eq!(histogram.count.load(Ordering::Relaxed), 2);
    }
}
