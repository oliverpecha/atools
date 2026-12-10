//! Shared IO, time, JSON, and process helpers.

mod io;
mod proc;
mod pyfmt;
mod time;

pub(crate) use io::{
    atomic_append, atomic_write_str, println_err, println_out, read_replace, write_out,
};
pub(crate) use proc::{
    capture_git_diff_stat, copy_tree, elapsed_secs, exit_code_py, kill_process_group,
    monotonic_elapsed, new_session, python_run, shlex_quote, signal_pid, wait_child, which,
};
pub(crate) use pyfmt::{
    num_f, num_i, obj_pairs, py_float, py_int, py_json_dumps, py_json_dumps_pretty,
    py_list_strings, py_repr, py_splitlines, py_str, py_str_repr, py_truthy, py_tuple_strs,
    round_digits,
};
pub(crate) use time::{utc_hms, utc_now, utc_stamp};
