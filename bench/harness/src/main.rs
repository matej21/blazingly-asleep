//! Runs a plan of commands one at a time, without a shell, and records per process:
//! wall-clock time, user and system CPU time and peak RSS.
//!
//! Usage: harness PLAN.tsv OUT.csv
//! PLAN lines: `id<TAB>program<TAB>arg...` (program is an absolute path).
//! OUT columns: id,wall_ns,user_us,sys_us,max_rss_kib,exit_code
//!
//! The child is created with fork(), not posix_spawn()/vfork(): with a shared address
//! space, the kernel would fold the harness's own RSS into the child's peak RSS.

use std::ffi::CString;
use std::fs;
use std::io::{self, Write};
use std::process::ExitCode;
use std::ptr;
use std::time::Instant;

struct Job {
    id: String,
    program: CString,
    argv: Vec<CString>,
}

struct Sample {
    wall_ns: u128,
    user_us: i64,
    sys_us: i64,
    max_rss_kib: i64,
    exit_code: i32,
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [plan_path, out_path] = args.as_slice() else {
        eprintln!("usage: harness PLAN.tsv OUT.csv");
        return ExitCode::from(2);
    };
    match run(plan_path, out_path) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("harness: {error}");
            ExitCode::FAILURE
        }
    }
}

fn run(plan_path: &str, out_path: &str) -> io::Result<()> {
    let jobs = parse_plan(&fs::read_to_string(plan_path)?)?;
    // Every child gets the same minimal environment, so no OTEL_* or locale variable leaks in.
    let env = [c"PATH=/usr/bin:/bin", c"LC_ALL=C"];
    let mut envp: Vec<*const libc::c_char> = env.iter().map(|v| v.as_ptr()).collect();
    envp.push(ptr::null());
    let dev_null = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open("/dev/null")?;

    let mut out = io::BufWriter::new(fs::File::create(out_path)?);
    writeln!(out, "id,wall_ns,user_us,sys_us,max_rss_kib,exit_code")?;
    for job in &jobs {
        let sample = measure(job, &envp, &dev_null)?;
        writeln!(
            out,
            "{},{},{},{},{},{}",
            job.id,
            sample.wall_ns,
            sample.user_us,
            sample.sys_us,
            sample.max_rss_kib,
            sample.exit_code
        )?;
    }
    out.flush()
}

fn parse_plan(plan: &str) -> io::Result<Vec<Job>> {
    let invalid = |message: String| io::Error::new(io::ErrorKind::InvalidData, message);
    plan.lines()
        .filter(|line| !line.is_empty())
        .map(|line| {
            let mut fields = line.split('\t');
            let id = fields.next().unwrap_or_default().to_owned();
            let program = fields
                .next()
                .ok_or_else(|| invalid(format!("plan line without program: {line:?}")))?;
            let argv = std::iter::once(program)
                .chain(fields)
                .map(|arg| CString::new(arg).map_err(|_| invalid(format!("NUL byte in {line:?}"))))
                .collect::<io::Result<Vec<_>>>()?;
            Ok(Job {
                id,
                program: argv[0].clone(),
                argv,
            })
        })
        .collect()
}

fn measure(job: &Job, envp: &[*const libc::c_char], dev_null: &fs::File) -> io::Result<Sample> {
    use std::os::fd::AsRawFd;

    // Built before fork(): the child must not allocate.
    let mut argv: Vec<*const libc::c_char> = job.argv.iter().map(|a| a.as_ptr()).collect();
    argv.push(ptr::null());
    let null_fd = dev_null.as_raw_fd();

    let started = Instant::now();
    // SAFETY: the harness is single-threaded; the child only calls async-signal-safe
    // functions (dup2, execve, _exit) before replacing itself.
    let pid = unsafe { libc::fork() };
    if pid < 0 {
        return Err(io::Error::last_os_error());
    }
    if pid == 0 {
        unsafe {
            libc::dup2(null_fd, 0);
            libc::dup2(null_fd, 1);
            libc::dup2(null_fd, 2);
            libc::execve(job.program.as_ptr(), argv.as_ptr(), envp.as_ptr());
            libc::_exit(127);
        }
    }

    let mut status = 0;
    // SAFETY: rusage is plain old data; wait4 fills it for the child we just forked.
    let mut usage: libc::rusage = unsafe { std::mem::zeroed() };
    if unsafe { libc::wait4(pid, &mut status, 0, &mut usage) } < 0 {
        return Err(io::Error::last_os_error());
    }
    let wall_ns = started.elapsed().as_nanos();

    let exit_code = if libc::WIFEXITED(status) {
        libc::WEXITSTATUS(status)
    } else {
        -libc::WTERMSIG(status)
    };
    let micros = |tv: libc::timeval| tv.tv_sec * 1_000_000 + tv.tv_usec;
    Ok(Sample {
        wall_ns,
        user_us: micros(usage.ru_utime),
        sys_us: micros(usage.ru_stime),
        max_rss_kib: usage.ru_maxrss,
        exit_code,
    })
}
