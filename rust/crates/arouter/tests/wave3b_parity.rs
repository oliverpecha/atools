use std::process::Command;

#[test]
fn parity_w3b_help_exits_zero() {
    let bin = env!("CARGO_BIN_EXE_arouter");
    let out = Command::new(bin).arg("--help").output().expect("run arouter --help");
    assert!(out.status.success(), "help failed: {}", String::from_utf8_lossy(&out.stderr));
}
