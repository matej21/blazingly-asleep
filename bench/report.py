#!/usr/bin/env python3
"""Turn the raw data in bench/results/ into summary.json, chart.svg and the README results block.

    python3 bench/report.py

Reads only saved files, so it can be re-run without re-measuring anything.
"""

import csv
import json
import math
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "bench" / "results"
README = ROOT / "README.md"
CHART = RESULTS / "chart.svg"
BEGIN, END = "<!-- results:begin -->", "<!-- results:end -->"
VARIANTS = [
    "gnu-sleep",
    "sleep-rs",
    "sleep-enterprise",
    "sleep-sqlite",
    "sleep-audiophile",
    "sleep-distributed",
    "sleep-democratic",
]
RUST_VARIANTS = VARIANTS[1:]
LABELS = {v: v for v in VARIANTS} | {"gnu-sleep": "GNU sleep"}
INFRASTRUCTURE = {
    "gnu-sleep": "None",
    "sleep-rs": "None",
    "sleep-enterprise": "None (an OTLP collector is optional)",
    "sleep-sqlite": "Writable temporary directory",
    "sleep-audiophile": "Audio output",
    "sleep-distributed": "Redis",
    "sleep-democratic": "2 of 3 backends (SQLite, audio output, Redis)",
}
# Footnote markers for the CPU and RSS columns.
NOTES = {"sleep-audiophile": "¹", "sleep-distributed": "²", "sleep-democratic": "³"}
UNAVAILABLE = "unavailable"


def main() -> None:
    environment = json.loads((RESULTS / "environment.json").read_text())
    variants = json.loads((RESULTS / "variants.json").read_text())
    runs = read_csv(RESULTS / "runs.csv")
    builds = read_csv(RESULTS / "builds.csv")

    summary = summarize(variants, runs, builds)
    (RESULTS / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    CHART.write_text(chart(summary, environment["settings"]["runs"]))
    block = results_block(summary, variants, environment)
    text = README.read_text()
    head, rest = text.split(BEGIN, 1)
    _, tail = rest.split(END, 1)
    README.write_text(f"{head}{BEGIN}\n{block}\n{END}{tail}")
    print(f"[report] wrote {RESULTS.relative_to(ROOT)}/summary.json, {CHART.relative_to(ROOT)} and README.md")


def read_csv(path: Path) -> list[dict]:
    with path.open() as f:
        return list(csv.DictReader(f))


def p95(values: list[float]) -> float:
    """Nearest-rank 95th percentile."""
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def summarize_case(rows: list[dict], minimum_ms: float) -> dict:
    """Statistics over successful runs. A case with any failed run, or with a "successful"
    run shorter than the requested sleep, gets no statistics: it did not sleep."""
    failed = [r for r in rows if r["exit_code"] != "0" or int(r["wall_ns"]) / 1e6 < minimum_ms]
    if not rows or failed:
        return {"runs": len(rows), "failed_runs": len(failed), "valid": False}
    wall_ms = [int(r["wall_ns"]) / 1e6 for r in rows]
    cpu_us = [int(r["user_us"]) + int(r["sys_us"]) for r in rows]
    rss_kib = [int(r["max_rss_kib"]) for r in rows]
    return {
        "runs": len(rows),
        "failed_runs": 0,
        "valid": True,
        "wall_ms_median": statistics.median(wall_ms),
        "wall_ms_p95": p95(wall_ms),
        "cpu_us_median": statistics.median(cpu_us),
        "cpu_us_p95": p95(cpu_us),
        "max_rss_kib_median": statistics.median(rss_kib),
        "max_rss_kib_max": max(rss_kib),
    }


def summarize(variants: dict, runs: list[dict], builds: list[dict]) -> dict:
    summary = {}
    for variant in VARIANTS:
        info = variants[variant]
        entry: dict = {
            "size_bytes": info["size_bytes"],
            "multicall": info["multicall"],
            "available": info["unavailable_reason"] is None,
            "unavailable_reason": info["unavailable_reason"],
        }
        for case, minimum_ms in (("sleep0", 0.0), ("sleep1", 1000.0)):
            rows = [r for r in runs if r["variant"] == variant and r["case"] == case and r["phase"] == "measured"]
            entry[case] = summarize_case(rows, minimum_ms)
        if variant in RUST_VARIANTS:
            build_ms = [float(b["wall_ms"]) for b in builds if b["variant"] == variant]
            entry["build"] = {
                "runs": len(build_ms),
                "wall_ms_median": statistics.median(build_ms),
                "wall_ms_min": min(build_ms),
                "wall_ms_max": max(build_ms),
                "crates_compiled": sorted({int(b["crates_compiled"]) for b in builds if b["variant"] == variant}),
            }
            entry["direct_dependencies"] = info["direct_dependencies"]
            entry["transitive_dependencies"] = info["transitive_dependencies"]
            if entry["sleep1"]["valid"]:
                sleeps = entry["build"]["wall_ms_median"] / entry["sleep1"]["wall_ms_median"]
                entry["sleep1_runs_per_clean_build"] = {"exact": sleeps, "whole": math.floor(sleeps)}
        summary[variant] = entry
    return summary


def num(value: float, decimals: int = 0) -> str:
    return f"{value:,.{decimals}f}"


def missing(entry: dict, case: str) -> str:
    if not entry["available"]:
        return UNAVAILABLE
    return f"failed ({entry[case]['failed_runs']} of {entry[case]['runs']} runs)"


def results_block(summary: dict, variants: dict, environment: dict) -> str:
    settings = environment["settings"]
    gnu = summary["gnu-sleep"]

    def wall(entry: dict, case: str, stat: str, decimals: int) -> str:
        return f"{num(entry[case][stat], decimals)} ms" if entry[case]["valid"] else missing(entry, case)

    def delta(entry: dict, case: str, decimals: int) -> str:
        if not entry[case]["valid"] or not gnu[case]["valid"]:
            return "–"
        value, base = entry[case]["wall_ms_median"], gnu[case]["wall_ms_median"]
        sign = "+" if value >= base else "−"
        return f"{sign}{num(abs(value - base), decimals)} ms ({value / base:.2f}×)"

    def usage(entry: dict, variant: str, stat: str, unit: str) -> str:
        if not entry["sleep1"]["valid"]:
            return missing(entry, "sleep1")
        return f"{num(entry['sleep1'][stat])} {unit}{NOTES.get(variant, '')}"

    runtime = [
        "| Variant | Required infrastructure | `sleep 1` median | vs GNU | `sleep 1` p95 | `sleep 0` median | vs GNU "
        "| `sleep 0` p95 | CPU time (user + sys) | Peak RSS |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for variant in VARIANTS:
        e = summary[variant]
        runtime.append(
            f"| {LABELS[variant]} | {INFRASTRUCTURE[variant]} "
            f"| {wall(e, 'sleep1', 'wall_ms_median', 2)} | {delta(e, 'sleep1', 2) if variant != 'gnu-sleep' else '–'} "
            f"| {wall(e, 'sleep1', 'wall_ms_p95', 2)} "
            f"| {wall(e, 'sleep0', 'wall_ms_median', 3)} | {delta(e, 'sleep0', 3) if variant != 'gnu-sleep' else '–'} "
            f"| {wall(e, 'sleep0', 'wall_ms_p95', 3)} "
            f"| {usage(e, variant, 'cpu_us_median', 'µs')} | {usage(e, variant, 'max_rss_kib_median', 'KiB')} |"
        )

    size_note = "multicall binary" if gnu["multicall"] else "standalone binary"
    build = [
        f"| Variant | Binary size (stripped) | Clean release build, median of {settings['builds']} "
        "| Direct dependencies | Transitive dependencies |",
        "|---|---:|---:|---:|---:|",
        f"| GNU sleep | {num(gnu['size_bytes'])} B ({size_note}) | N/A | N/A | N/A |",
    ]
    for variant in RUST_VARIANTS:
        e = summary[variant]
        build.append(
            f"| {variant} | {num(e['size_bytes'])} B ({e['size_bytes'] / gnu['size_bytes']:.1f}×) "
            f"| {num(e['build']['wall_ms_median'] / 1000, 2)} s | {e['direct_dependencies']} | {e['transitive_dependencies']} |"
        )

    while_compiling = [
        "| Variant | Clean release build, median | Its own `sleep 1`, median | Complete `sleep 1` runs per build |",
        "|---|---:|---:|---:|",
    ]
    for variant in RUST_VARIANTS:
        e = summary[variant]
        if "sleep1_runs_per_clean_build" in e:
            answer = e["sleep1_runs_per_clean_build"]
            cells = f"{num(e['sleep1']['wall_ms_median'], 2)} ms | **{answer['whole']}** ({answer['exact']:.2f})"
        else:
            cells = f"{missing(e, 'sleep1')} | {UNAVAILABLE}"
        while_compiling.append(f"| {variant} | {num(e['build']['wall_ms_median'])} ms | {cells} |")

    unavailable = [
        f"- {LABELS[v]} was unavailable in this run: `{summary[v]['unavailable_reason']}`"
        for v in VARIANTS
        if not summary[v]["available"]
    ]
    n = settings["runs"]
    return "\n".join(
        [
            "![Time to sleep for one second](bench/results/chart.svg)",
            "",
            *unavailable,
            *([""] if unavailable else []),
            "### Runtime",
            "",
            f"{n} measured runs per variant and per case. \"vs GNU\" compares medians. CPU time and peak RSS "
            "are medians over the `sleep 1` runs and come from `wait4()` on the measured process, so they would "
            "include any child process it waited for; none of the variants starts one.",
            "",
            *runtime,
            "",
            "¹ The client process only. The sound server, which mixes and plays the silence in its own process, "
            "is not included.  ",
            "² The client process only. The Redis server's CPU time and memory are not included.  ",
            "³ One process: the three backends run as threads inside it, so these figures include all three "
            "clients. It starts no child processes. The Redis server and the sound server are not included.",
            "",
            "### Build",
            "",
            *build,
            "",
            "Dependencies are counted with `cargo tree` for the host target: direct ones are listed in the "
            "crate's `Cargo.toml` (workspace crates included), transitive ones are every crate built, "
            "build dependencies and proc macros included.",
            "",
            "### How many times could you have run `sleep 1` while compiling it?",
            "",
            *while_compiling,
            "",
            "### Environment of this run",
            "",
            *environment_lines(environment, variants),
        ]
    )


def environment_lines(env: dict, variants: dict) -> list[str]:
    settings = env["settings"]
    affinity = env["affinity_cpus"]
    siblings = env["smt_siblings_outside_affinity"]
    system_sleep = env["system_sleep"]
    floor = env["harness_rss_floor_kib"]
    gnu = variants["gnu-sleep"]
    lines = [
        f"- Run: {env['started_utc']} to {env['finished_utc']} (UTC), repository at {env['commit']}",
        f"- Machine: {env['machine']}, {env['cpu_model']}, {env['logical_cpus']} logical CPUs",
        f"- CPUs used: {len(affinity)} logical CPU{'s' if len(affinity) != 1 else ''} ({', '.join(map(str, affinity))})"
        + (
            f"; SMT sibling{'s' if len(siblings) != 1 else ''} {', '.join(map(str, siblings))} outside the affinity mask"
            if siblings
            else ""
        ),
        f"- Isolation from other load: {settings['isolation']}",
        f"- CPU frequency governor: {', '.join(env['governors'])}; boost: {env['cpufreq_boost']}; "
        f"on AC power: {env['on_ac_power']}",
        f"- Load average at start: {', '.join(f'{v:.2f}' for v in env['load_average_at_start'])}",
        f"- OS: {env['os']}, Linux {env['kernel']}, {env['libc']}",
        f"- Rust: {env['rustc']} (LLVM {env['llvm']}), {env['cargo']}, target {env['host_triple']}",
        f"- Python: {env['python']}",
        f"- Audio: ALSA `default` device; sound server: {env['sound_server']}",
        f"- Redis: {env['redis']}",
        f"- Environment of the measured processes: {', '.join(f'`{k}`' for k in env['child_environment'])}",
        f"- GNU sleep: `{gnu['path']}`, {gnu['version']}, {num(gnu['size_bytes'])} bytes, "
        + ("multicall binary" if gnu["multicall"] else "standalone binary"),
    ]
    if isinstance(system_sleep, dict) and system_sleep["resolved_path"] != gnu["resolved_path"]:
        lines.append(
            f"- `sleep` on `PATH` is not GNU: `{system_sleep['path']}` → `{system_sleep['resolved_path']}`, "
            f"{system_sleep['version']}, {num(system_sleep['size_bytes'])} bytes"
            + (f", a multicall binary with {system_sleep['hard_links']} hard links" if system_sleep["multicall"] else "")
            + ". It is not part of this comparison."
        )
    lines += [
        f"- Settings: {settings['warmup']} warm-up + {settings['runs']} measured runs per variant and case, "
        f"{settings['builds']} clean builds per Rust variant, shuffle seed {settings['seed']}",
        "- Lowest peak RSS the harness can report (a do-nothing static binary): "
        + (f"{floor} KiB" if isinstance(floor, int) else floor),
    ]
    return lines


def chart(summary: dict, runs: int) -> str:
    """A plain bar chart of the median `sleep 1` wall-clock, Y axis from zero.
    Variants that were unavailable or failed get a label and no bar."""
    width, height = 980, 460
    left, right, top, bottom = 80, 24, 92, 72
    plot_w, plot_h = width - left - right, height - top - bottom
    values = {v: summary[v]["sleep1"]["wall_ms_median"] for v in VARIANTS if summary[v]["sleep1"]["valid"]}
    step = 200
    y_max = math.ceil(max(values.values()) * 1.1 / step) * step
    y = lambda v: top + plot_h * (1 - v / y_max)  # noqa: E731
    slot = plot_w / len(VARIANTS)
    bar_w = slot * 0.6
    ink, ink2, grid, axis, bar = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#257de0"
    font = 'font-family="system-ui, -apple-system, Segoe UI, Roboto, sans-serif"'
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" {font}>',
        "<title>Time to sleep for one second</title>",
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{left}" y="36" font-size="22" font-weight="600" fill="{ink}">Time to sleep for one second</text>',
        f'<text x="{left}" y="62" font-size="14" fill="{ink2}">'
        f"Median wall-clock time of sleep 1 in milliseconds, {runs} runs per variant</text>",
    ]
    for tick in range(0, y_max + 1, step):
        ty = y(tick)
        out.append(
            f'<line x1="{left}" x2="{width - right}" y1="{ty:.1f}" y2="{ty:.1f}" '
            f'stroke="{grid if tick else axis}" stroke-width="1"/>'
        )
        out.append(f'<text x="{left - 10}" y="{ty + 4:.1f}" font-size="12" fill="{ink2}" text-anchor="end">{tick:,}</text>')
    for i, variant in enumerate(VARIANTS):
        cx = left + slot * (i + 0.5)
        y1 = y(0)
        if variant in values:
            value = values[variant]
            x0, x1, y0, r = cx - bar_w / 2, cx + bar_w / 2, y(value), 4
            out.append(
                f'<path d="M{x0:.1f},{y1:.1f} V{y0 + r:.1f} Q{x0:.1f},{y0:.1f} {x0 + r:.1f},{y0:.1f} '
                f'H{x1 - r:.1f} Q{x1:.1f},{y0:.1f} {x1:.1f},{y0 + r:.1f} V{y1:.1f} Z" fill="{bar}">'
                f"<title>{LABELS[variant]}: {value:.2f} ms</title></path>"
            )
            out.append(
                f'<text x="{cx:.1f}" y="{y0 - 8:.1f}" font-size="13" fill="{ink}" text-anchor="middle">{value:,.2f}</text>'
            )
        else:
            status = "failed" if summary[variant]["available"] else UNAVAILABLE
            out.append(
                f'<text x="{cx:.1f}" y="{y1 - 10:.1f}" font-size="13" fill="{ink2}" text-anchor="middle">{status}</text>'
            )
        out.append(f'<text x="{cx:.1f}" y="{y1 + 24:.1f}" font-size="13" fill="{ink}" text-anchor="middle">{LABELS[variant]}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    main()
