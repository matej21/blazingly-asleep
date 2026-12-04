//! `sleep`, rewritten in Rust. Parses one duration and calls `std::thread::sleep`.

use std::env;
use std::process::ExitCode;
use std::thread;
use std::time::Duration;

const USAGE: &str = "\
Usage: sleep-rs SECONDS

Pause for SECONDS, a non-negative decimal number (e.g. 0, 1 or 0.1).

Options:
  -h, --help  Print this help
";

fn main() -> ExitCode {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [arg] = args.as_slice() else {
        eprintln!("sleep-rs: expected exactly one SECONDS argument");
        eprint!("{USAGE}");
        return ExitCode::FAILURE;
    };
    let arg = arg.to_string_lossy();
    if arg == "-h" || arg == "--help" {
        print!("{USAGE}");
        return ExitCode::SUCCESS;
    }
    match parse_seconds(&arg) {
        Some(duration) => {
            thread::sleep(duration);
            ExitCode::SUCCESS
        }
        None => {
            eprintln!("sleep-rs: invalid time interval '{arg}'");
            ExitCode::FAILURE
        }
    }
}

/// Parses `INT[.FRAC]` or `.FRAC` seconds; digits past nanosecond precision are truncated.
fn parse_seconds(input: &str) -> Option<Duration> {
    let (int, frac) = input.split_once('.').unwrap_or((input, ""));
    if int.is_empty() && frac.is_empty() {
        return None;
    }
    if !int.bytes().chain(frac.bytes()).all(|b| b.is_ascii_digit()) {
        return None;
    }
    let secs = if int.is_empty() { 0 } else { int.parse().ok()? };
    let mut nanos = 0;
    let mut scale = 100_000_000;
    for digit in frac.bytes().take(9) {
        nanos += u32::from(digit - b'0') * scale;
        scale /= 10;
    }
    Some(Duration::new(secs, nanos))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_supported_durations() {
        assert_eq!(parse_seconds("0"), Some(Duration::ZERO));
        assert_eq!(parse_seconds("1"), Some(Duration::from_secs(1)));
        assert_eq!(parse_seconds("0.1"), Some(Duration::from_millis(100)));
        assert_eq!(parse_seconds(".5"), Some(Duration::from_millis(500)));
        assert_eq!(parse_seconds("1.0000000019"), Some(Duration::new(1, 1)));
    }

    #[test]
    fn rejects_everything_else() {
        for bad in [
            "", ".", "-1", "+1", "1s", "abc", "1e3", "inf", "NaN", "1.2.3", " 1",
        ] {
            assert_eq!(parse_seconds(bad), None, "{bad:?}");
        }
    }
}
