//! `sleep`, rewritten in Rust for organisations that need to know where the time went.
//!
//! Every sleep runs on a multi-threaded Tokio runtime inside a `tracing` span that is
//! exported through OpenTelemetry. The exporter is chosen by `OTEL_TRACES_EXPORTER`:
//! `console` (default, one line per span on stderr), `otlp` (gRPC to
//! `OTEL_EXPORTER_OTLP_ENDPOINT`) or `none`. Only `otlp` touches the network.

use std::process::ExitCode;
use std::time::Duration;

use clap::Parser;
use opentelemetry::trace::TracerProvider as _;
use opentelemetry_sdk::Resource;
use opentelemetry_sdk::error::OTelSdkResult;
use opentelemetry_sdk::runtime;
use opentelemetry_sdk::trace::span_processor_with_async_runtime::BatchSpanProcessor;
use opentelemetry_sdk::trace::{SdkTracerProvider, SpanData, SpanExporter};
use tracing_subscriber::filter::{EnvFilter, LevelFilter};
use tracing_subscriber::layer::SubscriberExt as _;
use tracing_subscriber::util::SubscriberInitExt as _;
use tracing_subscriber::{Layer as _, Registry};

/// Pause for SECONDS. Observably.
#[derive(Parser)]
#[command(version)]
struct Cli {
    /// How long to sleep: a non-negative decimal number of seconds (e.g. 0, 1 or 0.1)
    #[arg(value_name = "SECONDS", value_parser = parse_seconds)]
    duration: Duration,
}

#[tokio::main(flavor = "multi_thread")]
async fn main() -> ExitCode {
    let cli = Cli::parse();

    let provider = match init_telemetry() {
        Ok(provider) => provider,
        Err(message) => {
            eprintln!("sleep-enterprise: {message}");
            return ExitCode::FAILURE;
        }
    };

    sleep(cli.duration).await;

    // Shutdown blocks until the exporter has flushed; keep it off the runtime's workers.
    match tokio::task::spawn_blocking(move || provider.shutdown()).await {
        Ok(Ok(())) => ExitCode::SUCCESS,
        Ok(Err(error)) => {
            eprintln!("sleep-enterprise: failed to flush telemetry: {error}");
            ExitCode::FAILURE
        }
        Err(error) => {
            eprintln!("sleep-enterprise: telemetry shutdown task failed: {error}");
            ExitCode::FAILURE
        }
    }
}

#[tracing::instrument(name = "sleep", skip(duration), fields(sleep.requested_seconds = duration.as_secs_f64()))]
async fn sleep(duration: Duration) {
    tokio::time::sleep(duration).await;
}

fn init_telemetry() -> Result<SdkTracerProvider, String> {
    let resource = Resource::builder()
        .with_service_name(env!("CARGO_PKG_NAME"))
        .build();
    let builder = SdkTracerProvider::builder().with_resource(resource);
    let exporter = std::env::var("OTEL_TRACES_EXPORTER").unwrap_or_else(|_| "console".into());
    let provider = match exporter.as_str() {
        "console" => builder.with_simple_exporter(ConsoleExporter).build(),
        "none" => builder.build(),
        "otlp" => {
            let otlp = opentelemetry_otlp::SpanExporter::builder()
                .with_tonic()
                .build()
                .map_err(|error| format!("cannot create OTLP exporter: {error}"))?;
            builder
                .with_span_processor(BatchSpanProcessor::builder(otlp, runtime::Tokio).build())
                .build()
        }
        other => {
            return Err(format!(
                "unsupported OTEL_TRACES_EXPORTER '{other}' (expected console, otlp or none)"
            ));
        }
    };

    let tracer = provider.tracer(env!("CARGO_PKG_NAME"));
    let log_filter = EnvFilter::builder()
        .with_default_directive(LevelFilter::WARN.into())
        .from_env_lossy();
    Registry::default()
        .with(
            tracing_subscriber::fmt::layer()
                .with_writer(std::io::stderr)
                .with_filter(log_filter),
        )
        .with(
            tracing_opentelemetry::layer()
                .with_tracer(tracer)
                .with_filter(LevelFilter::INFO),
        )
        .try_init()
        .map_err(|error| format!("cannot install tracing subscriber: {error}"))?;
    Ok(provider)
}

/// Writes one line per finished span to stderr, so sleeping needs no collector.
#[derive(Debug)]
struct ConsoleExporter;

impl SpanExporter for ConsoleExporter {
    async fn export(&self, batch: Vec<SpanData>) -> OTelSdkResult {
        for span in batch {
            let elapsed = span
                .end_time
                .duration_since(span.start_time)
                .unwrap_or_default();
            let mut line = format!(
                "span {} trace_id={} span_id={} elapsed={elapsed:?}",
                span.name,
                span.span_context.trace_id(),
                span.span_context.span_id(),
            );
            for attribute in &span.attributes {
                line.push_str(&format!(" {}={}", attribute.key, attribute.value));
            }
            eprintln!("{line}");
        }
        Ok(())
    }
}

/// Parses `INT[.FRAC]` or `.FRAC` seconds; digits past nanosecond precision are truncated.
fn parse_seconds(input: &str) -> Result<Duration, String> {
    let invalid = || format!("invalid time interval '{input}'");
    let (int, frac) = input.split_once('.').unwrap_or((input, ""));
    if int.is_empty() && frac.is_empty() {
        return Err(invalid());
    }
    if !int.bytes().chain(frac.bytes()).all(|b| b.is_ascii_digit()) {
        return Err(invalid());
    }
    let secs = if int.is_empty() {
        0
    } else {
        int.parse().map_err(|_| invalid())?
    };
    let mut nanos = 0;
    let mut scale = 100_000_000;
    for digit in frac.bytes().take(9) {
        nanos += u32::from(digit - b'0') * scale;
        scale /= 10;
    }
    Ok(Duration::new(secs, nanos))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_supported_durations() {
        assert_eq!(parse_seconds("0"), Ok(Duration::ZERO));
        assert_eq!(parse_seconds("1"), Ok(Duration::from_secs(1)));
        assert_eq!(parse_seconds("0.1"), Ok(Duration::from_millis(100)));
        assert_eq!(parse_seconds(".5"), Ok(Duration::from_millis(500)));
        assert_eq!(parse_seconds("1.0000000019"), Ok(Duration::new(1, 1)));
    }

    #[test]
    fn rejects_everything_else() {
        for bad in [
            "", ".", "-1", "+1", "1s", "abc", "1e3", "inf", "NaN", "1.2.3", " 1",
        ] {
            assert!(parse_seconds(bad).is_err(), "{bad:?}");
        }
    }
}
