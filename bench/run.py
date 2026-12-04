#!/usr/bin/env python3
"""Benchmark GNU sleep against the Rust sleeps in this repository. Linux only.

    REDIS_URL=redis://127.0.0.1:6379 python3 bench/run.py

Steps: describe the machine, fetch dependencies, time clean release builds, count
dependencies, probe which variants have their infrastructure (audio output, Redis),
check behaviour, then measure every available variant with the harness (warm-up first,
then shuffled measured runs). A variant without its infrastructure is recorded as
unavailable and skipped. Raw data goes to bench/results/, and bench/report.py turns
it into the chart and the README tables.
"""

import argparse
import csv
import datetime
import json
import os
import platform
import random
import re
import shutil
import subprocess
import socket
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "bench" / "results"
SCRATCH = ROOT / "bench" / "build-tmp"
RUST_VARIANTS = [
    "sleep-rs",
    "sleep-enterprise",
    "sleep-sqlite",
    "sleep-audiophile",
    "sleep-distributed",
    "sleep-democratic",
]
CASES = {"sleep0": "0", "sleep1": "1"}
UNAVAILABLE = "unavailable"
# An address nothing listens on, and an ALSA configuration without any device.
DEAD_REDIS = "redis://127.0.0.1:1"
NO_AUDIO = {"ALSA_CONFIG_PATH": "/dev/null"}


def child_env() -> dict[str, str]:
    """The environment of every checked and measured process: minimal, so no OTEL_* or
    locale settings leak in. XDG_RUNTIME_DIR lets ALSA reach a sound server; REDIS_URL
    points sleep-distributed at Redis."""
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
    env.update({k: os.environ[k] for k in ("XDG_RUNTIME_DIR", "REDIS_URL") if k in os.environ})
    return env


CHILD_ENV = child_env()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=50, help="measured runs per variant and case (min 30)")
    parser.add_argument("--warmup", type=int, default=5, help="warm-up runs per variant and case")
    parser.add_argument("--builds", type=int, default=3, help="timed clean builds per Rust variant")
    parser.add_argument("--seed", type=int, default=None, help="shuffle seed (default: random, recorded)")
    parser.add_argument("--isolation", default=None, help="how the CPUs were shielded from other load, for the README")
    args = parser.parse_args()
    if args.runs < 30:
        sys.exit("--runs must be at least 30")
    seed = args.seed if args.seed is not None else random.SystemRandom().randrange(2**32)

    shutil.rmtree(SCRATCH, ignore_errors=True)
    SCRATCH.mkdir(parents=True)
    RESULTS.mkdir(parents=True, exist_ok=True)

    gnu = find_gnu_sleep()
    environment = describe_environment(gnu)
    environment["settings"] = {
        "runs": args.runs,
        "warmup": args.warmup,
        "builds": args.builds,
        "seed": seed,
        "isolation": args.isolation or UNAVAILABLE,
    }

    cargo_env = build_env()
    log("fetching dependencies (the only step that uses the network)")
    run_checked(["cargo", "fetch", "--locked"], env=cargo_env)
    log("building the harness (not timed)")
    run_checked(cargo_build("harness", SCRATCH / "harness-target"), env=cargo_env)
    harness = SCRATCH / "harness-target" / "release" / "harness"

    builds, binaries = timed_builds(args.builds, cargo_env)
    programs = {"gnu-sleep": gnu, **binaries}
    variants = {"gnu-sleep": describe_binary(gnu, version_line(gnu))}
    for name in RUST_VARIANTS:
        variants[name] = describe_binary(binaries[name], f"commit {environment['commit']}")
        variants[name].update(count_dependencies(name, cargo_env))
    for name, path in programs.items():
        variants[name]["unavailable_reason"] = probe(path)
    available = {name: path for name, path in programs.items() if variants[name]["unavailable_reason"] is None}
    for name in programs.keys() - available.keys():
        log(f"{name} is unavailable: {variants[name]['unavailable_reason']}")

    behaviour = check_behaviour(binaries, available)

    runs = measure(harness, available, args.runs, args.warmup, seed)
    floor = measure_harness_floor(harness)
    environment["harness_rss_floor_kib"] = floor

    environment["finished_utc"] = now_utc()
    write_json(RESULTS / "environment.json", environment)
    write_json(RESULTS / "variants.json", variants)
    write_csv(RESULTS / "builds.csv", builds)
    write_csv(RESULTS / "behaviour.csv", behaviour)
    write_csv(RESULTS / "runs.csv", runs)
    log(f"raw data written to {RESULTS.relative_to(ROOT)}/")

    import report  # bench/ is on sys.path because this script lives there

    report.main()


def log(message: str) -> None:
    print(f"[bench] {message}", file=sys.stderr, flush=True)


def now_utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def run_checked(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, check=True, **kwargs)


def capture(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return UNAVAILABLE


def read_text(path: str) -> str:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return UNAVAILABLE


def first_line(text: str) -> str:
    return (text.splitlines() or [UNAVAILABLE])[0]


def probe(program: Path) -> str | None:
    """None if `program 0.1` succeeds here, otherwise its error: the infrastructure is missing."""
    done = subprocess.run([str(program), "0.1"], env=CHILD_ENV, capture_output=True, text=True)
    return None if done.returncode == 0 else first_line(done.stderr.strip()) or f"exit code {done.returncode}"


def version_line(program: Path) -> str:
    return first_line(capture([str(program), "--version"]))


def find_gnu_sleep() -> Path:
    """GNU sleep, run as found (a multicall binary dispatches on argv[0])."""
    candidates = [os.environ.get("GNU_SLEEP"), shutil.which("sleep"), shutil.which("gnusleep")]
    for candidate in filter(None, candidates):
        path = Path(candidate).absolute()
        if "GNU coreutils" in version_line(path):
            return path
    sys.exit("GNU sleep not found: set GNU_SLEEP=/path/to/gnu/sleep")


def describe_binary(path: Path, version: str) -> dict:
    real = path.resolve()
    stat = real.stat()
    multicall = real.name not in {"sleep", "gnusleep", path.name} or stat.st_nlink > 1
    return {
        "path": shown_path(path),
        "resolved_path": shown_path(real),
        "version": version,
        "size_bytes": stat.st_size,
        "hard_links": stat.st_nlink,
        "multicall": multicall,
    }


def shown_path(path: Path) -> str:
    """Paths inside the repository are recorded relative to it."""
    return str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)


def describe_environment(gnu: Path) -> dict:
    cpu_model = UNAVAILABLE
    for line in read_text("/proc/cpuinfo").splitlines():
        if line.startswith("model name"):
            cpu_model = line.split(":", 1)[1].strip()
            break
    affinity = sorted(os.sched_getaffinity(0))
    siblings: set[int] = set()
    for cpu in affinity:
        siblings |= parse_cpu_list(read_text(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list"))
    os_name = UNAVAILABLE
    for line in read_text("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            os_name = line.split("=", 1)[1].strip('"')
    ac_online = [read_text(str(p / "online")) for p in Path("/sys/class/power_supply").glob("A*")]
    system_sleep = shutil.which("sleep")
    rustc = capture(["rustc", "-vV"])
    return {
        "started_utc": now_utc(),
        "machine": machine_name(),
        "cpu_model": cpu_model,
        "logical_cpus": os.cpu_count(),
        "affinity_cpus": affinity,
        "smt_siblings_outside_affinity": sorted(siblings - set(affinity)),
        "governors": sorted({read_text(f"/sys/devices/system/cpu/cpu{c}/cpufreq/scaling_governor") for c in affinity}),
        "cpufreq_boost": read_text("/sys/devices/system/cpu/cpufreq/boost"),
        "on_ac_power": ac_online[0] == "1" if ac_online and ac_online[0] != UNAVAILABLE else UNAVAILABLE,
        "load_average_at_start": list(os.getloadavg()),
        "os": os_name,
        "kernel": platform.release(),
        "libc": first_line(capture(["ldd", "--version"])),
        "rustc": first_line(rustc),
        "llvm": next((l.split(": ", 1)[1] for l in rustc.splitlines() if l.startswith("LLVM version")), UNAVAILABLE),
        "host_triple": rust_host(),
        "cargo": capture(["cargo", "-V"]),
        "python": platform.python_version(),
        "gnu_sleep": {"path": str(gnu), "version": version_line(gnu)},
        "commit": first_line(capture(["git", "describe", "--always", "--dirty"])),
        "child_environment": sorted(CHILD_ENV),
        "sound_server": sound_server(),
        "redis": redis_version(),
        "system_sleep": describe_binary(Path(system_sleep), version_line(Path(system_sleep))) if system_sleep else UNAVAILABLE,
    }


def sound_server() -> str:
    """The sound server behind ALSA's default device, if its socket is where clients look."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and Path(runtime, "pipewire-0").exists():
        linked = [l for l in capture(["pipewire", "--version"]).splitlines() if l.startswith("Linked with")]
        return f"PipeWire ({linked[0].removeprefix('Linked with ')})" if linked else "PipeWire"
    if runtime and Path(runtime, "pulse", "native").exists():
        return "PulseAudio"
    return UNAVAILABLE


def redis_version() -> str:
    """Server version from INFO, read over a plain socket; the URL itself is not recorded."""
    url = urllib.parse.urlparse(CHILD_ENV.get("REDIS_URL", ""))
    if url.scheme != "redis" or not url.hostname:
        return UNAVAILABLE
    try:
        with socket.create_connection((url.hostname, url.port or 6379), timeout=2) as conn:
            conn.sendall(b"*2\r\n$4\r\nINFO\r\n$6\r\nserver\r\n")
            reply = conn.recv(65536).decode(errors="replace")
    except OSError:
        return UNAVAILABLE
    version = re.search(r"redis_version:(\S+)", reply)
    where = "loopback" if url.hostname in {"127.0.0.1", "::1", "localhost"} else "remote"
    return f"Redis {version.group(1)} ({where})" if version else UNAVAILABLE


def machine_name() -> str:
    vendor = read_text("/sys/class/dmi/id/sys_vendor")
    product = read_text("/sys/class/dmi/id/product_name")
    if product == UNAVAILABLE:
        return UNAVAILABLE
    return product if vendor == UNAVAILABLE or product.startswith(vendor) else f"{vendor} {product}"


def parse_cpu_list(text: str) -> set[int]:
    cpus: set[int] = set()
    if text == UNAVAILABLE:
        return cpus
    for part in text.split(","):
        low, _, high = part.partition("-")
        cpus.update(range(int(low), int(high or low) + 1))
    return cpus


def rust_host() -> str:
    for line in capture(["rustc", "-vV"]).splitlines():
        if line.startswith("host: "):
            return line.removeprefix("host: ")
    sys.exit("cannot determine the Rust host triple")


def build_env() -> dict[str, str]:
    """Cargo environment that ignores any compile cache, wrapper, linker or flags from user config."""
    env = dict(os.environ)
    host = rust_host().upper().replace("-", "_")
    env.update(
        {
            "RUSTC_WRAPPER": "",
            "CARGO_BUILD_RUSTC_WRAPPER": "",
            "RUSTC_WORKSPACE_WRAPPER": "",
            "CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER": "",
            "RUSTFLAGS": "",
            "CARGO_INCREMENTAL": "0",
            f"CARGO_TARGET_{host}_LINKER": "cc",
            "CARGO_TERM_COLOR": "never",
        }
    )
    env.pop("CARGO_ENCODED_RUSTFLAGS", None)
    env.pop("CARGO_BUILD_TARGET", None)
    return env


def cargo_build(package: str, target_dir: Path) -> list[str]:
    return ["cargo", "build", "--release", "--locked", "--offline", "-v", "-p", package, "--target-dir", str(target_dir)]


RUSTC_CALL = re.compile(r"Running `(\S+) .*--crate-name")


def timed_builds(repetitions: int, env: dict[str, str]) -> tuple[list[dict], dict[str, Path]]:
    rows = []
    binaries: dict[str, Path] = {}
    for rep in range(1, repetitions + 1):
        order = RUST_VARIANTS if rep % 2 else RUST_VARIANTS[::-1]
        for variant in order:
            target_dir = SCRATCH / f"{variant}-target"
            shutil.rmtree(target_dir, ignore_errors=True)
            target_dir.mkdir()
            log(f"clean release build {rep}/{repetitions}: {variant}")
            started = time.perf_counter_ns()
            done = subprocess.run(cargo_build(variant, target_dir), cwd=ROOT, env=env, capture_output=True, text=True)
            wall_ns = time.perf_counter_ns() - started
            if done.returncode != 0:
                sys.exit(f"build of {variant} failed:\n{done.stderr}")
            compilers = {Path(m.group(1)).name for m in RUSTC_CALL.finditer(done.stderr)}
            if compilers != {"rustc"}:
                sys.exit(f"build of {variant} went through a wrapper: {sorted(compilers)}")
            rows.append(
                {
                    "variant": variant,
                    "rep": rep,
                    "wall_ms": round(wall_ns / 1e6, 3),
                    "crates_compiled": done.stderr.count("Compiling "),
                    "compiler": "rustc",
                }
            )
            kept = SCRATCH / "bin" / variant
            kept.parent.mkdir(exist_ok=True)
            shutil.copy2(target_dir / "release" / variant, kept)
            binaries[variant] = kept
    return rows, binaries


def tree_packages(package: str, env: dict[str, str], *extra: str) -> set[str]:
    out = subprocess.run(
        ["cargo", "tree", "--locked", "--offline", "-p", package, "--prefix", "none", *extra],
        cwd=ROOT, env=env, check=True, capture_output=True, text=True,
    ).stdout
    packages = {" ".join(line.split()[:2]) for line in out.splitlines() if line.strip()}
    return {p for p in packages if not p.startswith(f"{package} ")}


def count_dependencies(package: str, env: dict[str, str]) -> dict:
    """Direct: normal dependencies in Cargo.toml. Transitive: every crate built for the host, build deps included."""
    return {
        "direct_dependencies": len(tree_packages(package, env, "-e", "normal", "--depth", "1")),
        "transitive_dependencies": len(tree_packages(package, env, "-e", "normal,build")),
    }


def check_behaviour(binaries: dict[str, Path], available: dict[str, Path]) -> list[dict]:
    """Checks the compatibility contract: 0, 0.1 and 1 seconds, two concurrent instances,
    --help, nonzero exit on bad input; and the quorum of sleep-democratic with backends down.
    Checks that need infrastructure an unavailable variant lacks are recorded as unavailable."""
    timed = [
        (["0"], "exit 0", lambda code, ms, out: code == 0 and ms < 1000),
        (["0.1"], "exit 0 after >= 100 ms", lambda code, ms, out: code == 0 and 100 <= ms < 1000),
        (["1"], "exit 0 after >= 1000 ms", lambda code, ms, out: code == 0 and 1000 <= ms < 2000),
    ]
    offline = [
        (["--help"], "exit 0 with usage on stdout", lambda code, ms, out: code == 0 and "Usage" in out),
        (["abc"], "nonzero exit", lambda code, ms, out: code != 0),
        (["-1"], "nonzero exit", lambda code, ms, out: code != 0),
        ([], "nonzero exit", lambda code, ms, out: code != 0),
    ]
    rows = []
    temp_dir = Path(tempfile.gettempdir())
    temp_before = set(temp_dir.glob("sleep-*"))

    def record(variant, check, expected, passed, exit_code, ms):
        rows.append({"variant": variant, "check": check, "expected": expected, "exit_code": exit_code,
                     "wall_ms": round(ms, 3) if ms is not None else "", "result": passed})

    for variant, binary in binaries.items():
        for needs_infrastructure, cases in ((True, timed), (False, offline)):
            for argv, expected, ok in cases:
                check = " ".join(argv) or "(no arguments)"
                if needs_infrastructure and variant not in available:
                    record(variant, check, expected, UNAVAILABLE, "", None)
                    continue
                code, ms, out = run_once(binary, argv, CHILD_ENV)
                record(variant, check, expected, "pass" if ok(code, ms, out) else "FAIL", code, ms)
        if variant in available:
            codes, ms = run_concurrently(binary, ["0.5"], CHILD_ENV, 2)
            passed = codes == [0, 0] and 500 <= ms < 900
            record(variant, "two instances of 0.5 at once", "both exit 0 within 900 ms", "pass" if passed else "FAIL",
                   " ".join(map(str, codes)), ms)

    democratic = binaries["sleep-democratic"]
    audio_up = "sleep-audiophile" in available
    redis_up = "sleep-distributed" in available
    for check, env, expected_ok, needs in (
        ("1, Redis unreachable", {**CHILD_ENV, "REDIS_URL": DEAD_REDIS}, True, audio_up),
        ("1, no audio device", {**CHILD_ENV, **NO_AUDIO}, True, redis_up),
        ("1, no audio device and Redis unreachable", {**CHILD_ENV, **NO_AUDIO, "REDIS_URL": DEAD_REDIS}, False, True),
    ):
        expected = "exit 0 after >= 1000 ms (2 of 3 votes)" if expected_ok else "nonzero exit (no quorum)"
        if not needs:
            record("sleep-democratic", check, expected, UNAVAILABLE, "", None)
            continue
        code, ms, _ = run_once(democratic, ["1"], env)
        passed = (code == 0 and ms >= 1000) if expected_ok else code != 0
        record("sleep-democratic", check, expected, "pass" if passed else "FAIL", code, ms)

    left_behind = sorted(str(p) for p in set(temp_dir.glob("sleep-*")) - temp_before)
    record("all", "temporary files after all checks", "none left behind",
           "FAIL" if left_behind else "pass", " ".join(left_behind), None)

    failed = [r for r in rows if r["result"] == "FAIL"]
    if failed:
        sys.exit(f"behaviour check failed: {failed}")
    passed = sum(r["result"] == "pass" for r in rows)
    log(f"behaviour check: {passed} passed, {len(rows) - passed} unavailable, 0 failed")
    return rows


def run_once(binary: Path, argv: list[str], env: dict[str, str]) -> tuple[int, float, str]:
    started = time.perf_counter_ns()
    done = subprocess.run([str(binary), *argv], env=env, capture_output=True, text=True)
    return done.returncode, (time.perf_counter_ns() - started) / 1e6, done.stdout


def run_concurrently(binary: Path, argv: list[str], env: dict[str, str], count: int) -> tuple[list[int], float]:
    started = time.perf_counter_ns()
    processes = [subprocess.Popen([str(binary), *argv], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                 for _ in range(count)]
    codes = [p.wait() for p in processes]
    return codes, (time.perf_counter_ns() - started) / 1e6


def run_harness(harness: Path, jobs: list[list[str]]) -> dict[str, dict]:
    """Each job is [id, program, *args]."""
    plan = SCRATCH / "plan.tsv"
    out = SCRATCH / "harness-out.csv"
    plan.write_text("".join("\t".join(job) + "\n" for job in jobs))
    run_checked([str(harness), str(plan), str(out)], env=CHILD_ENV)
    with out.open() as f:
        return {row["id"]: row for row in csv.DictReader(f)}


def measure(harness: Path, programs: dict[str, Path], runs: int, warmup: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    planned = []
    for phase, count in (("warmup", warmup), ("measured", runs)):
        block = [(phase, v, case) for v in programs for case in CASES for _ in range(count)]
        rng.shuffle(block)
        planned += block
    jobs = [[str(i), str(programs[v]), CASES[case]] for i, (_, v, case) in enumerate(planned)]
    log(f"measuring {len(jobs)} processes ({warmup} warm-up + {runs} measured per variant and case, shuffled)")
    samples = run_harness(harness, jobs)
    rows = []
    for i, (phase, variant, case) in enumerate(planned):
        sample = samples[str(i)]
        # Failed runs stay in the raw data; the report never counts them as a sleep.
        if sample["exit_code"] != "0":
            log(f"{variant} {case} run {i} exited with {sample['exit_code']}")
        rows.append({"seq": i, "phase": phase, "variant": variant, "case": case, **{k: v for k, v in sample.items() if k != "id"}})
    return rows


def measure_harness_floor(harness: Path) -> int | str:
    """Peak RSS the harness reports for a do-nothing static binary: the lowest value it can report."""
    source = SCRATCH / "noop.s"
    binary = SCRATCH / "noop"
    source.write_text(".globl _start\n_start:\n  mov $60, %eax\n  xor %edi, %edi\n  syscall\n")
    if platform.machine() != "x86_64" or capture(["cc", "-nostdlib", "-static", "-o", str(binary), str(source)]) == UNAVAILABLE:
        return UNAVAILABLE
    samples = run_harness(harness, [[str(i), str(binary)] for i in range(10)])
    return max(int(s["max_rss_kib"]) for s in samples.values())


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n")


def write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
