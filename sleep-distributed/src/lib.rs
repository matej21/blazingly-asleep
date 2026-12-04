//! Sleep as a service: `BLPOP` on a list nobody will ever push to, with the requested
//! duration as the server-side timeout. An empty reply means the time has passed.

use std::fmt;
use std::time::{Duration, SystemTime};

use redis::Commands as _;

#[derive(Debug)]
pub enum Error {
    MissingUrl,
    Redis(redis::RedisError),
    /// Someone pushed to our private key, so the wait ended early.
    Interrupted,
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::MissingUrl => write!(f, "REDIS_URL is not set"),
            Error::Redis(error) => write!(f, "redis: {error}"),
            Error::Interrupted => write!(
                f,
                "redis: the sleep key received an element, the wait ended early"
            ),
        }
    }
}

impl std::error::Error for Error {}

impl From<redis::RedisError> for Error {
    fn from(error: redis::RedisError) -> Self {
        Error::Redis(error)
    }
}

/// Sleeps on the Redis server named by `REDIS_URL`.
pub fn sleep(duration: Duration) -> Result<(), Error> {
    // BLPOP treats a zero timeout as "wait forever", so zero never reaches the server.
    if duration.is_zero() {
        return Ok(());
    }
    let url = std::env::var("REDIS_URL").map_err(|_| Error::MissingUrl)?;
    let mut connection = redis::Client::open(url)?.get_connection()?;
    let reply: Option<(String, String)> = connection.blpop(unique_key(), duration.as_secs_f64())?;
    match reply {
        None => Ok(()),
        Some(_) => Err(Error::Interrupted),
    }
}

/// A key no other sleep uses, so concurrent sleeps never wake each other.
fn unique_key() -> String {
    let nanos = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    format!("sleep-distributed:{}:{nanos}", std::process::id())
}
