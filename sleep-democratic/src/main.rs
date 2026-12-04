//! Quorum-based timekeeping: the SQLite, audio and Redis sleeps run concurrently and each
//! successful return is one vote that the time has passed. Two votes end the sleep.
//! The coordinator keeps no clock of its own; it only counts votes.

use std::fmt;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, SystemTime};

const QUORUM: usize = 2;

/// Each backend gets the ballot directory, for any files it needs, and the duration.
type Backend = fn(&Path, Duration) -> Result<(), String>;

const BACKENDS: [(&str, Backend); 3] = [
    ("sqlite", |dir, d| {
        sleep_sqlite::sleep_in(dir, d).map_err(|e| e.to_string())
    }),
    ("audio", |_, d| {
        sleep_audiophile::sleep(d).map_err(|e| e.to_string())
    }),
    ("redis", |_, d| {
        sleep_distributed::sleep(d).map_err(|e| e.to_string())
    }),
];

fn main() -> ExitCode {
    seconds::main(
        "sleep-democratic",
        "Quorum-based timekeeping: sleep for SECONDS once 2 of 3 backends (SQLite, audio output, Redis) agree.",
        sleep,
    )
}

#[derive(Debug)]
enum Error {
    Ballot(io::Error),
    NoQuorum { failures: Vec<String> },
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Ballot(error) => write!(f, "cannot prepare the ballot directory: {error}"),
            Error::NoQuorum { failures } => write!(
                f,
                "no quorum: {} of {} backends failed, {QUORUM} votes needed ({})",
                failures.len(),
                BACKENDS.len(),
                failures.join("; ")
            ),
        }
    }
}

fn sleep(duration: Duration) -> Result<(), Error> {
    // Owned here and dropped on every return, so backends still running leave no files behind.
    let ballot = Ballot::create().map_err(Error::Ballot)?;
    let (votes_tx, votes_rx) = mpsc::channel();
    for (name, backend) in BACKENDS {
        let tx = votes_tx.clone();
        let dir = ballot.dir.clone();
        thread::Builder::new()
            .name(name.into())
            .spawn(move || {
                // The receiver is gone once the vote is decided; a late result has nowhere to go.
                let _ = tx.send(backend(&dir, duration));
            })
            .map_err(Error::Ballot)?;
    }
    drop(votes_tx);

    let mut votes = 0;
    let mut failures = Vec::new();
    // Ends early on a decision; otherwise when every backend has reported or died.
    for result in votes_rx {
        match result {
            Ok(()) => votes += 1,
            // Backend errors name their backend already.
            Err(error) => failures.push(error),
        }
        if votes == QUORUM {
            for failure in &failures {
                eprintln!("warning: backend did not vote: {failure}");
            }
            // Backends still running are stopped when the process exits.
            return Ok(());
        }
        if BACKENDS.len() - failures.len() < QUORUM {
            break;
        }
    }
    Err(Error::NoQuorum { failures })
}

/// A private directory for the SQLite backend's database, removed when the vote is over.
struct Ballot {
    dir: PathBuf,
}

impl Ballot {
    fn create() -> io::Result<Self> {
        let nanos = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        let dir =
            std::env::temp_dir().join(format!("sleep-democratic-{}-{nanos}", std::process::id()));
        fs::create_dir(&dir)?;
        Ok(Self { dir })
    }
}

impl Drop for Ballot {
    fn drop(&mut self) {
        // Nothing else can be done about a failed cleanup at this point.
        let _ = fs::remove_dir_all(&self.dir);
    }
}
