fn main() {
    let code = abench::cli::run(std::env::args_os());
    std::process::exit(code);
}
