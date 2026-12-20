CREATE DATABASE IF NOT EXISTS graphite;

CREATE TABLE IF NOT EXISTS graphite.metrics
(
    metric String,
    value Float64,
    timestamp DateTime('UTC'),
    received_at DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(received_at)
PARTITION BY toYYYYMM(timestamp)
ORDER BY (metric, timestamp)
TTL toDateTime(timestamp) + INTERVAL 30 DAY DELETE
SETTINGS ttl_only_drop_parts = 1;


-- Materialized lower-archive rollups written by go-carbon-rs for multi-archive
-- storage-schemas.conf retentions (DROP-STO-03). The starter schema is
-- single-archive, so it produces no rows here.
CREATE TABLE IF NOT EXISTS graphite.metrics_rollups
(
    metric String,
    step UInt32,
    timestamp DateTime('UTC'),
    value Float64,
    received_at DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(received_at)
PARTITION BY toYYYYMM(timestamp)
ORDER BY (metric, step, timestamp)
TTL toDateTime(timestamp) + INTERVAL 30 DAY DELETE
SETTINGS ttl_only_drop_parts = 1;
