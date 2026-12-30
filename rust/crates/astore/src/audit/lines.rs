//! Python `str.splitlines` (universal newlines, no extra trailing line).

fn break_len(bytes: &[u8], i: usize) -> usize {
    let b = bytes[i];
    if b == b'\r' && i + 1 < bytes.len() && bytes[i + 1] == b'\n' {
        return 2;
    }
    if matches!(b, b'\n' | b'\r' | 0x0b | 0x0c | 0x1c | 0x1d | 0x1e) {
        return 1;
    }
    if b == 0xc2 && i + 1 < bytes.len() && bytes[i + 1] == 0x85 {
        return 2;
    }
    if b == 0xe2
        && i + 2 < bytes.len()
        && bytes[i + 1] == 0x80
        && (bytes[i + 2] == 0xa8 || bytes[i + 2] == 0xa9)
    {
        return 3;
    }
    0
}

pub(crate) fn py_splitlines(text: &str) -> Vec<&str> {
    let bytes = text.as_bytes();
    let mut lines = Vec::new();
    let mut start = 0usize;
    let mut i = 0usize;
    while i < bytes.len() {
        let n = break_len(bytes, i);
        if n > 0 {
            lines.push(&text[start..i]);
            i += n;
            start = i;
        } else {
            i += 1;
        }
    }
    if start < bytes.len() {
        lines.push(&text[start..]);
    }
    lines
}

pub(crate) fn py_line_count(text: &str) -> usize {
    py_splitlines(text).len()
}
