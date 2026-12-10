use std::process::Command;

#[test]
fn parity_w2_help_exits_zero() {
    let bin = env!("CARGO_BIN_EXE_abench");
    let out = Command::new(bin).arg("--help").output().expect("run abench --help");
    assert!(out.status.success(), "help failed: {}", String::from_utf8_lossy(&out.stderr));
}
