We rewrote sleep in Rust. It still takes one second, but now we know where the time goes.

# blazingly-asleep

`blazingly-asleep` is a set of memory-safe replacements for `sleep(1)` and a reproducible benchmark that measures how long each of them takes to sleep for one second.

| Variant | Implementation |
|---|---|
| GNU sleep | The baseline. GNU coreutils, run directly as a binary. |
| `sleep-rs` | Parses the duration and calls `std::thread::sleep`. No dependencies. |
| `sleep-enterprise` | `clap`, a multi-threaded Tokio runtime, `tracing` and OpenTelemetry. Every sleep is a span. |
| `sleep-sqlite` | Transactional sleep. One connection holds `BEGIN IMMEDIATE`, a second one waits for it with a busy timeout of the requested length. `SQLITE_BUSY` is success. |
| `sleep-audiophile` | Hardware-accelerated silence. Plays the requested length of digital silence on the default ALSA output and waits for the device to drain it. |
| `sleep-distributed` | Sleep as a service. `BLPOP` on an empty, unique Redis key with the requested timeout. |
| `sleep-democratic` | Quorum-based timekeeping. Runs the SQLite, audio and Redis sleeps concurrently and returns once two of them agree that the time has passed. |

All variants accept one positional argument in seconds: `0`, `1` and `0.1` are supported, which is the full compatibility scope. `--help` prints usage; invalid input exits with a nonzero code.

Unplugging your speakers no longer prevents the passage of time, provided Redis is available.

## Results

<!-- results:begin -->
<!-- results:end -->

## Usage

```console
$ cargo build --release
$ target/release/sleep-rs 1
$ target/release/sleep-enterprise 0.1
span sleep trace_id=bcd8d524af909c9b7958cbc9c3985a01 span_id=c2f042dd13bbe09f elapsed=101.303712ms code.file.path=sleep-enterprise/src/main.rs code.module.name=sleep_enterprise code.line.number=60 thread.id=1 thread.name=main target=sleep_enterprise sleep.requested_seconds=0.1 busy_ns=9839 idle_ns=101295125
$ REDIS_URL=redis://127.0.0.1:6379 target/release/sleep-distributed 1
$ REDIS_URL=redis://127.0.0.1:6379 target/release/sleep-democratic 1
```

Without an audio output, `sleep-audiophile` does not fall back to a timer:

```console
$ target/release/sleep-audiophile 1
error: no audio output device found
```

`sleep-enterprise` exports its span through `OTEL_TRACES_EXPORTER`: `console` (the default, one line per span on stderr), `otlp` (gRPC to `OTEL_EXPORTER_OTLP_ENDPOINT`) or `none`. Only `otlp` uses the network. If the span cannot be delivered, the sleep is reported as failed.

`sleep-audiophile` binds `libasound.so.2` directly, so building it needs the ALSA runtime library but not its development headers.

## Methodology

- **One command.** `python3 bench/run.py` does everything below, writes the raw data to [`bench/results/`](bench/results/) and regenerates the chart and the tables in this README from it. `python3 bench/report.py` regenerates them from the saved data alone.
- **Processes are measured directly.** A small Rust harness ([`bench/harness`](bench/harness/src/main.rs)) starts each process with `fork()` and `execv()`, without a shell, and collects it with `wait4()`. Wall-clock time runs from just before `fork()` to the return of `wait4()`. CPU time (user + system) and peak RSS come from the `rusage` of `wait4()`. `fork()` is used instead of `posix_spawn()` because a child that shares the parent's address space inherits the parent's RSS into its own peak.
- **Same conditions for everyone.** Every process gets the same minimal environment (listed with the results) and has stdin, stdout and stderr connected to `/dev/null`.
- **Warm-up and shuffling.** Each variant runs `sleep 0` and `sleep 1` a few times as warm-up, then at least 30 measured times each. Warm-up and measured runs are shuffled with a recorded seed, so no variant always runs after another. Medians and nearest-rank p95 are reported.
- **No fast failures.** Before measuring, each variant runs `sleep 0.1`. A variant that fails because its infrastructure is missing (no audio output, no Redis) is recorded as unavailable and skipped. A measured case with any failed run, or with a successful `sleep 1` shorter than one second, gets no statistics and no bar.
- **Behaviour is checked first.** Every Rust variant must handle `0`, `0.1`, `1`, two concurrent instances, `--help` and bad input; `sleep-democratic` must reach a quorum with Redis or the audio output down and must fail without both; no check may leave files in the temporary directory. The results are in [`bench/results/behaviour.csv`](bench/results/behaviour.csv).
- **Clean builds.** Dependencies are fetched first (`cargo fetch --locked`); this is the only step that uses the network. Each variant is then built with `cargo build --release --locked --offline -p <variant>` in a new, empty target directory, several times, alternating the order. Compiler wrappers (such as compile caches), user `RUSTFLAGS` and a user-configured linker are switched off, and the build log is checked for any compiler other than `rustc`. All variants share one release profile: `opt-level = 3`, `lto = true`, `codegen-units = 1`, `strip = true`.
- **Network.** Nothing in the measurement uses the network except `sleep-distributed` and `sleep-democratic`, which talk to the Redis named by `REDIS_URL`; in the published run Redis listens on loopback.
- **Environment.** Values the script cannot read reliably are printed as `unavailable`.

## Reproducing

Linux, a Rust toolchain, Python 3 and a C compiler (for the RSS floor check) are needed. Audio output and Redis are optional; variants that need them are reported as unavailable without them.

```console
$ docker run -d --rm --name sleep-redis -p 127.0.0.1:6379:6379 redis:8-alpine
$ REDIS_URL=redis://127.0.0.1:6379 python3 bench/run.py
```

`bench/run.py --help` lists the options (number of runs, warm-up, clean builds, seed). For stable numbers, run it on CPUs that nothing else uses.
