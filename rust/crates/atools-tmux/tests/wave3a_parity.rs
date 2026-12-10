use std::process::Command;

#[test]
fn parity_w3a_help_exits_zero() {
    let bin = env!("CARGO_BIN_EXE_atools-tmux");
    let out = Command::new(bin).arg("--help").output().expect("run atools-tmux --help");
    assert!(out.status.success(), "help failed: {}", String::from_utf8_lossy(&out.stderr));
}
