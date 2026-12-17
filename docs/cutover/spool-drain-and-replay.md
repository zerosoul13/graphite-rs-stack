# Go spool drain and replay (`carbon-relay-rs`, ADR 0002)

`carbon-relay-ng` spools undelivered Points through `nsqd.DiskQueue` under
`spool_dir`. `carbon-relay-rs` keeps the spool behaviour but uses its own
segment format (ADR 0002) and **refuses to start** when it finds a Go spool
metadata file with a non-zero depth:

```text
spool_hash_127_0_0_1_2003 in "/var/spool/carbon-relay-ng" still holds points spooled by the Go relay; drain them first
```

The refusal is deterministic and tested by
`crates/parity/tests/drop_in_contract.rs::witness_undrained_go_spool_is_refused_by_rust`
in `carbon-relay-rs`. Never delete a spool directory you have not inspected or
replayed: it contains the only copy of Points that were buffered during an
outage.

## Go spool format

A destination with route key `<route>` and address `<addr>` has destination
key `<route>_<addr>` with `.` `:` `/` replaced by `_`. Its queue name is
`spool_<route>_<addr>` (the same key scheme as `carbon-relay-rs`). Files in
`spool_dir`:

```text
spool_storage_sink_a_2003.diskqueue.meta.dat      # metadata, written atomically
spool_storage_sink_a_2003.diskqueue.000000.dat    # records
```

`meta.dat` has three lines:

```text
<depth>
<readFile>,<readPos>
<writeFile>,<writePos>
```

Each `.dat` record is a **4-byte big-endian signed length** followed by that
many bytes of the normalized Carbon line **without a trailing newline**. The
reader walks from `(readFile, readPos)` to `(writeFile, writePos)`, rolling to
the next numbered file at the segment limit. Records written after the last
metadata sync can exist past `writePos` (complete or torn); the Go relay
ignores them by default.

## Inspect first

```sh
python3 scripts/go_spool.py inspect /var/spool/carbon-relay-ng
python3 scripts/go_spool.py inspect /var/spool/carbon-relay-ng --json
python3 scripts/go_spool.py inspect /var/spool/carbon-relay-ng --strict
```

`inspect` reports, per queue:

- `depth`, read/write cursor, readable record count and bytes;
- `rust refuses start: yes/no` (yes when `depth != 0`);
- `metadata matches records: yes/no` and warnings for depth mismatch, missing
  files, truncated records, orphan data files, `.bad` files, or unindexed
  crash tails;
- tail details: complete records after `writePos`, partial trailing bytes.

`--strict` exits `1` on any inconsistency, warning or orphan file. Treat a
non-zero exit as a stop sign: investigate before replaying or starting Rust.

An empty directory, or one with only zero-depth metadata, is safe for Rust
startup (`rust refuses start: no`), but archive old files anyway so stale
`.bad`/data files do not confuse operators.

## Path A — preferred: let the Go relay drain

1. Keep the Go relay running with the original config. Restore or pause the
   downstream destinations if they are down so the spool can drain.
2. Wait for every queue to reach depth `0`. Poll with:

   ```sh
   python3 scripts/go_spool.py inspect /var/spool/carbon-relay-ng --strict
   ```

   or watch the Go relay's spool/destination counters.
3. Stop the Go relay gracefully (SIGTERM) and make sure the process exited so
   it cannot write again.
4. Confirm with `inspect --strict` that all queues are empty. Move the old
   `spool_*.diskqueue.*` files to an archive directory.
5. Start `carbon-relay-rs` with its own (empty) `spool_dir`.

## Path B — replay the Go spool

Use this when the Go relay is already stopped or cannot drain (for example a
destination was decommissioned or the Go binary cannot be restarted).

1. **Stop the Go relay** (or confirm no process is writing `spool_dir`).
2. **Inspect** the directory (above). Do not replay a queue whose readable
   record count does not equal its metadata depth, or whose files are torn
   mid-record.
3. **Choose the replay target.** Replay writes plaintext Carbon lines with a
   trailing newline. Point it at:
   - the `carbon-relay-rs` plaintext `listen_addr` with a route that sends to
     the same destination(s) as the old Go route (recommended: it validates,
     routes and can spool during another outage); or
   - a plaintext Carbon endpoint directly.

   A Go spool record is a normalized plaintext line even when the destination
   used `pickle=true` (pickle encoding happens at send time). Do not send
   plaintext replay lines to a pickle-only listener; use the relay's plaintext
   input or a plaintext sink port.
4. **Dry-run** to confirm counts and target:

   ```sh
   python3 scripts/go_spool.py replay /var/spool/carbon-relay-ng \
     --host 127.0.0.1 --port 2003 --dry-run --json
   ```

5. **Replay**, optionally archiving the Go spool only after all selected queues
   were written to the socket:

   ```sh
   python3 scripts/go_spool.py replay /var/spool/carbon-relay-ng \
     --host 127.0.0.1 --port 2003 --batch-lines 500 --archive /var/spool/go-archive
   ```

   Options:
   - `--queue NAME` (repeatable): replay only selected queues; default is all.
   - `--include-tail`: also replay **complete** records after `writePos` (a
     crash tail). Without it, replay refuses when a complete tail exists so
     records are not silently skipped. Torn partial trailing bytes are never
     sent.
   - `--delay-ms N`: pace batches if the target needs backpressure.
   - `--batch-lines N`: lines per socket write (default 500).

6. **Verify**:
   - Check `carbon-relay-rs` counters (`carbon_relay_points_accepted_total`,
     `carbon_relay_points_sent_total`, destination drops) and the downstream
     sink/ClickHouse rows.
   - Re-run `python3 scripts/go_spool.py inspect /var/spool/go-archive` if you
     archived, or `inspect <spool_dir> --strict` to confirm no metaless/orphan
     files remain.
   - Keep the archive until the shadow/cutover window is over and duplicates
     are understood.

### Delivery semantics and failure handling

- Replay is **at-least-once**. Plaintext Carbon has no per-line acknowledgement,
  so a connection failure after some bytes were sent leaves the Go spool
  untouched (no archive), and a retry can duplicate lines already delivered.
  Duplicates are permitted by the spool contract and the `ReplacingMergeTree`
  ClickHouse schema (`FINAL` resolves last-write-wins by `received_at`).
- `--archive` runs only after every selected queue was written successfully. It
  moves metadata, data files and `.bad` artifacts into the archive directory
  and writes `archive-manifest-<UTC timestamp>.json` with the replay target
  and per-queue record counts.
- If `replay` exits non-zero, nothing is archived. Inspect the error (connection
  refused, depth mismatch, crash tail, truncated record) and fix before
  retrying.
- The replay tool reads the Go format only. It does not read the
  `carbon-relay-rs` segment format; if you have already started Rust and it
  wrote its own spool files, use a separate directory for the Go spool and do
  not mix them.

## Rolling back to the Go relay

`carbon-relay-ng` cannot read `carbon-relay-rs` spool segments either. Before
stopping a running Rust relay during rollback, let it drain to its destinations
(watch `carbon_relay_spool_live_depth` and destination queue depth), or keep
its `spool_dir` intact for later drain. Start the Go relay with its original
config and its original Go-format `spool_dir`; do not point it at the Rust
`spool_dir`.

## Verification status

`scripts/go_spool.py` is covered by `tests/test_cutover_spool.py` (run in CI):
metadata parsing, multi-file read cursors, depth mismatch, torn records,
crash-tail detection and `--include-tail`, dry-run, batch replay to a TCP sink,
archive + manifest, queue filtering, and failure-preserves-spool.

The format implementation is derived from `nsqd/diskqueue.go` at
`carbon-relay-ng` v1.5.22 (`e1c18be`) and the record layout is exercised with
synthetic fixtures. A round trip against a live Go relay's spool is **not yet
in CI** — verify on a copy of your own spool directory before cutover.
