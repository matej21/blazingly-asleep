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
![Time to sleep for one second](bench/results/chart.svg)

### Runtime

50 measured runs per variant and per case. "vs GNU" compares medians. CPU time and peak RSS are medians over the `sleep 1` runs and come from `wait4()` on the measured process, so they would include any child process it waited for; none of the variants starts one.

| Variant | Required infrastructure | `sleep 1` median | vs GNU | `sleep 1` p95 | `sleep 0` median | vs GNU | `sleep 0` p95 | CPU time (user + sys) | Peak RSS |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| GNU sleep | None | 1,001.08 ms | – | 1,001.81 ms | 0.875 ms | – | 1.475 ms | 816 µs | 1,748 KiB |
| sleep-rs | None | 1,001.23 ms | +0.14 ms (1.00×) | 1,001.83 ms | 0.926 ms | +0.051 ms (1.06×) | 1.556 ms | 1,002 µs | 1,932 KiB |
| sleep-enterprise | None (an OTLP collector is optional) | 1,003.60 ms | +2.52 ms (1.00×) | 1,004.22 ms | 2.959 ms | +2.084 ms (3.38×) | 4.358 ms | 2,141 µs | 4,556 KiB |
| sleep-sqlite | Writable temporary directory | 1,005.10 ms | +4.02 ms (1.00×) | 1,006.98 ms | 1.695 ms | +0.820 ms (1.94×) | 2.526 ms | 3,095 µs | 4,150 KiB |
| sleep-audiophile | Audio output | 1,034.67 ms | +33.59 ms (1.03×) | 1,053.27 ms | 42.598 ms | +41.723 ms (48.68×) | 121.953 ms | 14,446 µs¹ | 8,244 KiB¹ |
| sleep-distributed | Redis | 1,039.37 ms | +38.28 ms (1.04×) | 1,096.16 ms | 1.029 ms | +0.154 ms (1.18×) | 1.774 ms | 1,428 µs² | 2,632 KiB² |
| sleep-democratic | 2 of 3 backends (SQLite, audio output, Redis) | 1,033.92 ms | +32.84 ms (1.03×) | 1,041.60 ms | 3.879 ms | +3.004 ms (4.43×) | 5.076 ms | 15,924 µs³ | 10,302 KiB³ |

¹ The client process only. The sound server, which mixes and plays the silence in its own process, is not included.  
² The client process only. The Redis server's CPU time and memory are not included.  
³ One process: the three backends run as threads inside it, so these figures include all three clients. It starts no child processes. The Redis server and the sound server are not included.

### Build

| Variant | Binary size (stripped) | Clean release build, median of 3 | Direct dependencies | Transitive dependencies |
|---|---:|---:|---:|---:|
| GNU sleep | 35,496 B (standalone binary) | N/A | N/A | N/A |
| sleep-rs | 312,936 B (8.8×) | 1.92 s | 0 | 0 |
| sleep-enterprise | 3,132,512 B (88.2×) | 67.64 s | 8 | 98 |
| sleep-sqlite | 2,393,592 B (67.4×) | 37.12 s | 2 | 15 |
| sleep-audiophile | 317,600 B (8.9×) | 2.12 s | 1 | 1 |
| sleep-distributed | 857,288 B (24.2×) | 21.51 s | 2 | 44 |
| sleep-democratic | 2,968,384 B (83.6×) | 57.10 s | 4 | 60 |

Dependencies are counted with `cargo tree` for the host target: direct ones are listed in the crate's `Cargo.toml` (workspace crates included), transitive ones are every crate built, build dependencies and proc macros included.

### How many times could you have run `sleep 1` while compiling it?

| Variant | Clean release build, median | Its own `sleep 1`, median | Complete `sleep 1` runs per build |
|---|---:|---:|---:|
| sleep-rs | 1,919 ms | 1,001.23 ms | **1** (1.92) |
| sleep-enterprise | 67,637 ms | 1,003.60 ms | **67** (67.39) |
| sleep-sqlite | 37,124 ms | 1,005.10 ms | **36** (36.94) |
| sleep-audiophile | 2,124 ms | 1,034.67 ms | **2** (2.05) |
| sleep-distributed | 21,510 ms | 1,039.37 ms | **20** (20.70) |
| sleep-democratic | 57,102 ms | 1,033.92 ms | **55** (55.23) |

### Environment of this run

- Run: 2026-12-04T16:05:21+00:00 to 2026-12-04T16:21:40+00:00 (UTC), repository at 07bfade
- Machine: HP ZBook Firefly 14 inch G11 A Mobile Workstation PC, AMD Ryzen 7 PRO 8840HS w/ Radeon 780M Graphics, 16 logical CPUs
- CPUs used: 1 logical CPU (8); SMT sibling 9 outside the affinity mask
- Isolation from other load: exclusive reservation of one physical core (2 vCPUs, one SMT pair) out of a pool of CPUs 8-15; the benchmark ran on one thread of it and the sibling thread was held idle; desktop and user services were confined to CPUs outside active reservations; the Redis container was allowed on CPUs 8-15
- CPU frequency governor: powersave; boost: 1; on AC power: True
- Load average at start: 2.33, 3.50, 3.12
- OS: Ubuntu 25.10, Linux 6.17.0-41-generic, ldd (Ubuntu GLIBC 2.42-0ubuntu3.1) 2.42
- Rust: rustc 1.95.0 (59807616e 2026-04-14) (LLVM 22.1.2), cargo 1.95.0 (f2d3ce0bd 2026-03-21), target x86_64-unknown-linux-gnu
- Python: 3.13.7
- Audio: ALSA `default` device; sound server: PipeWire (libpipewire 1.4.7)
- Redis: Redis 8.12.0 (loopback)
- Environment of the measured processes: `LC_ALL`, `PATH`, `REDIS_URL`, `XDG_RUNTIME_DIR`
- GNU sleep: `/usr/bin/gnusleep`, sleep (GNU coreutils) 9.5, 35,496 bytes, standalone binary
- `sleep` on `PATH` is not GNU: `/usr/bin/sleep` → `/usr/lib/cargo/bin/coreutils/sleep`, /usr/bin/sleep (uutils coreutils) 0.2.2, 10,832,184 bytes, a multicall binary with 115 hard links. It is not part of this comparison.
- Settings: 5 warm-up + 50 measured runs per variant and case, 3 clean builds per Rust variant, shuffle seed 1297223296
- Lowest peak RSS the harness can report (a do-nothing static binary): 512 KiB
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

## License

Licensed under either of [Apache License, Version 2.0](LICENSE-APACHE) or [MIT license](LICENSE-MIT) at your option.
