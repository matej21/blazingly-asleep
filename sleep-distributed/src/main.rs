use std::process::ExitCode;

fn main() -> ExitCode {
    seconds::main(
        "sleep-distributed",
        "Sleep as a service: wait SECONDS for an element on an empty Redis list at REDIS_URL.",
        sleep_distributed::sleep,
    )
}
