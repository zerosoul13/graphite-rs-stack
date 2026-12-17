use crate::prom::ApiMetrics;
use crate::series::MetricMeta;
use std::env;
use std::sync::Arc;
use std::time::{Duration, Instant};
use url::Url;

#[derive(Clone, Debug)]
pub struct Config {
    pub clickhouse_url: String,
    pub database: String,
    pub table: String,
    pub user: String,
    pub password: String,
    pub http_addr: String,
    pub prometheus_addr: String,
    pub default_step_seconds: u64,
    pub max_range_seconds: i64,
}

impl Config {
    pub fn from_env() -> Result<Self, String> {
        let config = Self {
            clickhouse_url: env_or("CLICKHOUSE_URL", "http://127.0.0.1:8123"),
            database: env_or("CLICKHOUSE_DATABASE", "graphite"),
            table: env_or("CLICKHOUSE_TABLE", "metrics"),
            user: env_or("CLICKHOUSE_USER", "brownfield"),
            password: env_or("CLICKHOUSE_PASSWORD", "brownfield-demo"),
            http_addr: env_or("HTTP_ADDR", "0.0.0.0:8080"),
            prometheus_addr: env_or("PROMETHEUS_ADDR", ""),
            default_step_seconds: env_parse("DEFAULT_STEP_SECONDS", 60)?,
            max_range_seconds: env_parse("MAX_RANGE_SECONDS", 31 * 24 * 60 * 60)?,
        };
        if !valid_identifier(&config.database) || !valid_identifier(&config.table) {
            return Err(
                "CLICKHOUSE_DATABASE and CLICKHOUSE_TABLE must be simple SQL identifiers".into(),
            );
        }
        if config.default_step_seconds == 0 {
            return Err("DEFAULT_STEP_SECONDS must be greater than zero".into());
        }
        if config.max_range_seconds <= 0 {
            return Err("MAX_RANGE_SECONDS must be greater than zero".into());
        }
        Url::parse(&config.clickhouse_url)
            .map_err(|error| format!("invalid CLICKHOUSE_URL: {error}"))?;
        Ok(config)
    }

    pub fn table_ref(&self) -> String {
        format!("`{}`.`{}`", self.database, self.table)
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

pub fn valid_identifier(value: &str) -> bool {
    let mut chars = value.chars();
    matches!(chars.next(), Some(c) if c.is_ascii_alphabetic() || c == '_')
        && chars.all(|c| c.is_ascii_alphanumeric() || c == '_')
}

#[derive(Clone, Debug, PartialEq)]
pub struct PointRow {
    pub metric: String,
    pub timestamp: i64,
    pub value: f64,
}

pub trait MetricSource: Send + Sync {
    fn metric_meta(&self) -> Result<Vec<MetricMeta>, String>;
    fn fetch_points(&self, names: &[String], start: i64, end: i64)
        -> Result<Vec<PointRow>, String>;
}

pub struct ClickHouseSource {
    config: Config,
    metrics: Arc<ApiMetrics>,
    agent: ureq::Agent,
}

impl ClickHouseSource {
    pub fn new(config: Config, metrics: Arc<ApiMetrics>) -> Self {
        let agent = ureq::AgentBuilder::new()
            .timeout_connect(Duration::from_secs(2))
            .timeout(Duration::from_secs(15))
            .build();
        Self {
            config,
            metrics,
            agent,
        }
    }

    fn execute(&self, sql: &str, params: &[(&str, String)]) -> Result<String, String> {
        let mut url = Url::parse(&self.config.clickhouse_url)
            .map_err(|error| format!("invalid ClickHouse URL: {error}"))?;
        if !params.is_empty() {
            let mut query_pairs = url.query_pairs_mut();
            for (name, value) in params {
                query_pairs.append_pair(&format!("param_{name}"), value);
            }
        }
        let response = self
            .agent
            .post(url.as_str())
            .set("X-ClickHouse-User", &self.config.user)
            .set("X-ClickHouse-Key", &self.config.password)
            .set("Content-Type", "text/plain; charset=utf-8")
            .send_string(sql);
        match response {
            Ok(response) => response
                .into_string()
                .map_err(|error| format!("failed to read ClickHouse response: {error}")),
            Err(ureq::Error::Status(status, response)) => {
                let body = response.into_string().unwrap_or_default();
                Err(format!("ClickHouse HTTP {status}: {}", body.trim()))
            }
            Err(error) => Err(format!("ClickHouse request failed: {error}")),
        }
    }

    pub fn ping(&self) -> bool {
        match self.execute("SELECT 1", &[]) {
            Ok(body) => body.trim() == "1",
            Err(_) => false,
        }
    }

    fn query_metric_meta(&self) -> Result<Vec<MetricMeta>, String> {
        let sql = format!(
            "SELECT metric, toUnixTimestamp(min(timestamp)), toUnixTimestamp(max(timestamp)) \
             FROM {} FINAL WHERE metric != '' GROUP BY metric ORDER BY metric \
             FORMAT TabSeparatedRaw",
            self.config.table_ref()
        );
        let started = Instant::now();
        let result = self.execute(&sql, &[]);
        let elapsed = started.elapsed().as_secs_f64();
        match result {
            Ok(body) => {
                let parsed = parse_metric_meta(&body);
                match &parsed {
                    Ok(metrics) => {
                        self.metrics
                            .observe_clickhouse_query(metrics.len(), elapsed, true)
                    }
                    Err(_) => self.metrics.observe_clickhouse_query(0, elapsed, false),
                }
                parsed
            }
            Err(error) => {
                self.metrics.observe_clickhouse_query(0, elapsed, false);
                Err(error)
            }
        }
    }
}

impl MetricSource for ClickHouseSource {
    fn metric_meta(&self) -> Result<Vec<MetricMeta>, String> {
        self.query_metric_meta()
    }

    fn fetch_points(
        &self,
        names: &[String],
        start: i64,
        end: i64,
    ) -> Result<Vec<PointRow>, String> {
        if names.is_empty() || end <= start {
            return Ok(Vec::new());
        }
        let mut unique_names: Vec<String> = names.to_vec();
        unique_names.sort();
        unique_names.dedup();

        let mut parameters = Vec::with_capacity(unique_names.len());
        let mut placeholders = Vec::with_capacity(unique_names.len());
        for (index, name) in unique_names.iter().enumerate() {
            let key = format!("m{index}");
            placeholders.push(format!("{{{key}:String}}"));
            parameters.push((key, name.clone()));
        }
        let param_refs: Vec<(&str, String)> = parameters
            .iter()
            .map(|(key, value)| (key.as_str(), value.clone()))
            .collect();
        let sql = format!(
            "SELECT metric, toUnixTimestamp(timestamp), value FROM {} FINAL \
             WHERE timestamp >= toDateTime({start}) AND timestamp < toDateTime({end}) \
             AND metric IN ({}) ORDER BY metric, timestamp FORMAT TabSeparatedRaw",
            self.config.table_ref(),
            placeholders.join(", ")
        );
        let started = Instant::now();
        let result = self.execute(&sql, &param_refs);
        let elapsed = started.elapsed().as_secs_f64();
        match result {
            Ok(body) => match parse_points(&body) {
                Ok(rows) => {
                    self.metrics
                        .observe_clickhouse_query(rows.len(), elapsed, true);
                    Ok(rows)
                }
                Err(error) => {
                    self.metrics.observe_clickhouse_query(0, elapsed, false);
                    Err(error)
                }
            },
            Err(error) => {
                self.metrics.observe_clickhouse_query(0, elapsed, false);
                Err(error)
            }
        }
    }
}

fn parse_metric_meta(body: &str) -> Result<Vec<MetricMeta>, String> {
    let mut metrics = Vec::new();
    for (line_number, line) in body.lines().enumerate() {
        if line.trim().is_empty() {
            continue;
        }
        let fields: Vec<&str> = line.split('\t').collect();
        if fields.len() != 3 {
            return Err(format!(
                "unexpected ClickHouse metadata row {}: expected 3 fields, got {}",
                line_number + 1,
                fields.len()
            ));
        }
        let min_ts = fields[1]
            .parse::<i64>()
            .map_err(|error| format!("invalid minimum timestamp: {error}"))?;
        let max_ts = fields[2]
            .parse::<i64>()
            .map_err(|error| format!("invalid maximum timestamp: {error}"))?;
        metrics.push(MetricMeta {
            name: fields[0].to_string(),
            min_ts,
            max_ts,
        });
    }
    Ok(metrics)
}

fn parse_points(body: &str) -> Result<Vec<PointRow>, String> {
    let mut rows = Vec::new();
    for (line_number, line) in body.lines().enumerate() {
        if line.trim().is_empty() {
            continue;
        }
        let fields: Vec<&str> = line.split('\t').collect();
        if fields.len() != 3 {
            return Err(format!(
                "unexpected ClickHouse point row {}: expected 3 fields, got {}",
                line_number + 1,
                fields.len()
            ));
        }
        let timestamp = fields[1]
            .parse::<i64>()
            .map_err(|error| format!("invalid point timestamp: {error}"))?;
        let value = fields[2]
            .parse::<f64>()
            .map_err(|error| format!("invalid point value: {error}"))?;
        if !value.is_finite() {
            return Err("ClickHouse returned a non-finite point value".into());
        }
        rows.push(PointRow {
            metric: fields[0].to_string(),
            timestamp,
            value,
        });
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_identifiers() {
        assert!(valid_identifier("graphite"));
        assert!(valid_identifier("_metrics_2"));
        assert!(!valid_identifier(""));
        assert!(!valid_identifier("graphite.metrics"));
        assert!(!valid_identifier("metrics; DROP TABLE"));
    }

    #[test]
    fn parses_metadata_and_points() {
        let metadata = parse_metric_meta("golden.gauge.cpu\t100\t200\n").unwrap();
        assert_eq!(metadata.len(), 1);
        assert_eq!(metadata[0].name, "golden.gauge.cpu");
        assert_eq!(metadata[0].min_ts, 100);
        assert_eq!(metadata[0].max_ts, 200);

        let points = parse_points("golden.gauge.cpu\t100\t42.5\n").unwrap();
        assert_eq!(
            points,
            vec![PointRow {
                metric: "golden.gauge.cpu".into(),
                timestamp: 100,
                value: 42.5,
            }]
        );
    }
}
