//! Transactional sleep: one connection holds a write lock, the other waits for it with a
//! busy timeout equal to the requested duration. `SQLITE_BUSY` means the time has passed.

use std::fmt;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, SystemTime};

use rusqlite::{Connection, ErrorCode, OpenFlags};

#[derive(Debug)]
pub enum Error {
    Io(io::Error),
    Sqlite(rusqlite::Error),
    /// The waiting connection got the lock, so no time was spent waiting for it.
    LockNotHeld,
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Io(error) => write!(f, "cannot create the database file: {error}"),
            Error::Sqlite(error) => write!(f, "sqlite: {error}"),
            Error::LockNotHeld => write!(
                f,
                "sqlite: the write lock was granted, the transaction did not wait"
            ),
        }
    }
}

impl std::error::Error for Error {}

impl From<rusqlite::Error> for Error {
    fn from(error: rusqlite::Error) -> Self {
        Error::Sqlite(error)
    }
}

/// Sleeps using a fresh database in the system temporary directory.
pub fn sleep(duration: Duration) -> Result<(), Error> {
    sleep_in(&std::env::temp_dir(), duration)
}

/// Sleeps using a fresh database file in `dir`; the file is removed afterwards.
pub fn sleep_in(dir: &Path, duration: Duration) -> Result<(), Error> {
    // Declared first, so it is dropped (and deleted) after both connections close.
    let database = TempDatabase::create(dir).map_err(Error::Io)?;
    let flags = OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX;

    let holder = Connection::open_with_flags(&database.path, flags)?;
    holder.execute_batch("BEGIN IMMEDIATE")?;

    let waiter = Connection::open_with_flags(&database.path, flags)?;
    waiter.busy_timeout(duration)?;
    match waiter.execute_batch("BEGIN IMMEDIATE") {
        Err(rusqlite::Error::SqliteFailure(error, _)) if error.code == ErrorCode::DatabaseBusy => {
            Ok(())
        }
        Err(error) => Err(error.into()),
        Ok(()) => Err(Error::LockNotHeld),
    }
}

struct TempDatabase {
    path: PathBuf,
}

impl TempDatabase {
    /// Creates an empty, uniquely named file, so concurrent sleeps never share a database.
    fn create(dir: &Path) -> io::Result<Self> {
        static COUNTER: AtomicU64 = AtomicU64::new(0);
        let nanos = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        loop {
            let n = COUNTER.fetch_add(1, Ordering::Relaxed);
            let path = dir.join(format!(
                "sleep-sqlite-{}-{nanos}-{n}.db",
                std::process::id()
            ));
            match fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&path)
            {
                Ok(_) => return Ok(Self { path }),
                Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(error) => return Err(error),
            }
        }
    }
}

impl Drop for TempDatabase {
    fn drop(&mut self) {
        for suffix in ["", "-journal", "-wal", "-shm"] {
            let mut path = self.path.clone().into_os_string();
            path.push(suffix);
            // Missing side files are normal; nothing else can be done about a failed delete here.
            let _ = fs::remove_file(path);
        }
    }
}
