//! Broken-pipe-safe stdout and atomic file writes.

use std::fs::{self, File};
use std::io::{self, ErrorKind, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use std::process;

fn die_pipe(err: io::Error) -> ! {
    if err.kind() == ErrorKind::BrokenPipe {
        process::exit(0);
    }
    let _ = writeln!(io::stderr(), "stdout write error: {err}");
    process::exit(1);
}

pub(crate) fn write_out(text: &str) {
    let mut out = io::stdout().lock();
    if let Err(err) = out.write_all(text.as_bytes()) {
        die_pipe(err);
    }
    if let Err(err) = out.flush() {
        die_pipe(err);
    }
}

pub(crate) fn println_out(line: &str) {
    write_out(&format!("{line}\n"));
}

pub(crate) fn println_err(line: &str) {
    let mut err = io::stderr().lock();
    if let Err(e) = writeln!(err, "{line}") {
        if e.kind() == ErrorKind::BrokenPipe {
            process::exit(0);
        }
    }
}

pub(crate) fn read_replace(path: &Path) -> io::Result<String> {
    let bytes = fs::read(path)?;
    Ok(String::from_utf8_lossy(&bytes).into_owned())
}

pub(crate) fn atomic_write(path: &Path, data: &[u8]) -> io::Result<()> {
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    if parent != Path::new(".") || path.parent().is_some() {
        fs::create_dir_all(parent)?;
    }
    let mut tmp = tempfile::NamedTempFile::new_in(parent)?;
    {
        let file = tmp.as_file_mut();
        file.set_permissions(std::fs::Permissions::from_mode(0o600))?;
        file.write_all(data)?;
        file.sync_all()?;
    }
    tmp.persist(path).map_err(|err| err.error)?;
    if let Ok(dir) = File::open(parent) {
        let _ = dir.sync_all();
    }
    Ok(())
}

pub(crate) fn atomic_write_str(path: &Path, data: &str) -> io::Result<()> {
    atomic_write(path, data.as_bytes())
}

pub(crate) fn atomic_append(path: &Path, extra: &str) -> io::Result<()> {
    let mut buf = if path.is_file() {
        fs::read(path)?
    } else {
        Vec::new()
    };
    buf.extend_from_slice(extra.as_bytes());
    atomic_write(path, &buf)
}
