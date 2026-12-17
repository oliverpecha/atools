#!/usr/bin/env python3
"""
Splice BASE_SHA production code with HEAD #[cfg(test)] items for Rust RED_ON_BASE.
Handles:
  - inline `#[cfg(test)] mod tests { ... }` / `#[cfg(test)] fn ... { ... }`
  - out-of-line `#[cfg(test)] mod foo_tests;`
  - nested `/* ... */` block comments, `//` line comments
  - regular/byte strings `"..."`, `b"..."`, raw strings `r#"..."#`, `br#"..."#`
  - char/byte literals `'{'`, `'\''`, `b'}'` without confusing lifetimes `'a`
Exit codes:
  0 = spliced successfully
  2 = unparseable #[cfg(test)] item (fail closed)
  3 = file did not exist on BASE (brand-new file)
  4 = no inline #[cfg(test)] delta in this file
"""
import re
import subprocess
import sys


def _skip_string(src: str, k: int) -> int:
    n = len(src)
    k += 1
    while k < n:
        ch = src[k]
        if ch == "\\":
            k += 2
            continue
        if ch == '"':
            return k + 1
        k += 1
    return n


def _skip_raw_string(src: str, k: int) -> int:
    n = len(src)
    # k points to 'r' (or 'b' followed by 'r')
    if src[k] == "b":
        k += 1
    if k >= n or src[k] != "r":
        return -1
    k += 1
    hashes = 0
    while k < n and src[k] == "#":
        hashes += 1
        k += 1
    if k >= n or src[k] != '"':
        return -1
    k += 1
    closing = '"' + ("#" * hashes)
    end = src.find(closing, k)
    return n if end == -1 else end + len(closing)


def _skip_char_literal(src: str, k: int) -> int:
    n = len(src)
    # k points to opening '\''
    if k + 1 >= n:
        return -1
    if src[k + 1] == "\\":
        # escaped char literal like '\'' or '\x7b' or '\u{7b}'
        j = k + 2
        while j < n and j < k + 12:
            if src[j] == "'":
                return j + 1
            if src[j] == "\n":
                return -1
            j += 1
        return -1
    # single non-quote character followed by closing quote (not lifetime `'a`)
    if k + 2 < n and src[k + 2] == "'" and src[k + 1] != "\n":
        return k + 3
    return -1


def _skip_block_comment(src: str, k: int) -> int:
    n = len(src)
    depth = 1
    k += 2
    while k < n and depth > 0:
        if src[k:k + 2] == "/*":
            depth += 1
            k += 2
        elif src[k:k + 2] == "*/":
            depth -= 1
            k += 2
        else:
            k += 1
    return k


def _skip_non_code(src: str, k: int) -> int:
    """If src[k] starts a comment, string, raw string, or char literal, return index after it; else -1."""
    n = len(src)
    ch = src[k]
    if ch == "/" and k + 1 < n:
        nxt = src[k + 1]
        if nxt == "/":
            nl = src.find("\n", k + 2)
            return n if nl == -1 else nl + 1
        if nxt == "*":
            return _skip_block_comment(src, k)
    if ch == '"':
        return _skip_string(src, k)
    if ch == "b" and k + 1 < n:
        if src[k + 1] == '"':
            return _skip_string(src, k + 1)
        if src[k + 1] == "'":
            res = _skip_char_literal(src, k + 1)
            if res != -1:
                return res
        if src[k + 1] == "r":
            res = _skip_raw_string(src, k)
            if res != -1:
                return res
    if ch == "r" and k + 1 < n and src[k + 1] in ('"', "#"):
        res = _skip_raw_string(src, k)
        if res != -1:
            return res
    if ch == "'":
        res = _skip_char_literal(src, k)
        if res != -1:
            return res
    return -1


def split_cfg_test(src: str):
    out_prod = []
    out_test = []
    i = 0
    n = len(src)
    pat = re.compile(r"(?m)^[ \t]*#\[cfg\(test\)\]")
    while True:
        m = pat.search(src, i)
        if not m:
            out_prod.append(src[i:])
            break
        out_prod.append(src[i:m.start()])
        k = m.end()
        # Scan past additional attributes #[...] and item header until first top-level '{' or ';'
        attr_depth = 0
        brace_pos = -1
        semi_pos = -1
        while k < n:
            skipped = _skip_non_code(src, k)
            if skipped != -1:
                k = skipped
                continue
            ch = src[k]
            if ch == "#" and k + 1 < n and src[k + 1] == "[":
                attr_depth += 1
                k += 2
                continue
            if attr_depth > 0:
                if ch == "[":
                    attr_depth += 1
                elif ch == "]":
                    attr_depth -= 1
                k += 1
                continue
            if ch == ";":
                semi_pos = k + 1
                break
            if ch == "{":
                brace_pos = k
                break
            k += 1

        if semi_pos != -1:
            out_test.append(src[m.start():semi_pos])
            i = semi_pos
            continue
        if brace_pos == -1:
            raise SystemExit(2)

        depth = 0
        k = brace_pos
        while k < n:
            skipped = _skip_non_code(src, k)
            if skipped != -1:
                k = skipped
                continue
            ch = src[k]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    k += 1
                    break
            k += 1
        if depth != 0:
            raise SystemExit(2)
        out_test.append(src[m.start():k])
        i = k
    return "".join(out_prod), "\n".join(out_test)


def main() -> int:
    import os
    if len(sys.argv) != 4:
        print("usage: rust_revert_prod.py <repo> <base_sha> <file_path>", file=sys.stderr)
        return 2
    repo, base, path = sys.argv[1], sys.argv[2], sys.argv[3]
    repo_abs = os.path.abspath(repo)
    abs_path = os.path.abspath(path) if os.path.isabs(path) else os.path.abspath(os.path.join(repo_abs, path))
    rel_path = os.path.relpath(abs_path, repo_abs).replace(os.sep, "/")
    if not os.path.exists(abs_path):
        return 4
    with open(abs_path, encoding="utf-8") as fh:
        head_src = fh.read()
    res = subprocess.run(
        ["git", "-C", repo_abs, "show", f"{base}:{rel_path}"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return 3
    base_prod, _ = split_cfg_test(res.stdout)
    head_prod, head_tests = split_cfg_test(head_src)
    if not head_tests.strip() or base_prod == head_prod:
        return 4
    with open(abs_path, "w", encoding="utf-8") as fh:
        fh.write(base_prod.rstrip() + "\n\n" + head_tests + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
