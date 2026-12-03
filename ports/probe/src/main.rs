//! Prints the size and field offsets of every struct that crosses the C / Rust
//! boundary, as the Rust declarations have them. `corpus/probe/layout_probe.c`
//! prints the same lines from the C headers; the checker diffs the two on the
//! target.

fn main() {
    for line in qnx_ipc::kernel_layout_lines() {
        println!("{line}");
    }
    for line in gateway_proto::layout_lines() {
        println!("{line}");
    }
}
