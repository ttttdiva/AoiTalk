//! `aoitalk-supervisor`: unified Windows service supervisor for AoiTalk.

fn main() {
    let code = aoitalk_supervisor::cli::run(std::env::args_os().skip(1));
    std::process::exit(code);
}
