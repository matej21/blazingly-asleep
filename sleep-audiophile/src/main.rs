use std::process::ExitCode;

fn main() -> ExitCode {
    seconds::main(
        "sleep-audiophile",
        "Hardware-accelerated silence: play SECONDS of digital silence on the default audio output.",
        sleep_audiophile::sleep,
    )
}
