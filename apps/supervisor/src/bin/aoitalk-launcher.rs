//! `aoitalk-launcher`: start one verified backend generation under the
//! 58/85 launch barrier. See `aoitalk_supervisor::launcher`.

fn main() {
    let code = aoitalk_supervisor::launcher::run(std::env::args_os().skip(1));
    std::process::exit(code);
}
