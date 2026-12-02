#!/usr/bin/env python3
import os
import re
import sys

KEYS = ["STATUS", "FILES_TOUCHED", "VERIFICATION", "KEY_INSIGHT_OR_BLOCKER", "NEXT_FOR_L1"]

# 16,000 tokens (~64 KB, 8x the original 2k-token / 8KB limit): preserves 25% head (4k tokens)
# + 75% tail (12k tokens) so early-turn root-cause findings and final errors stay focused.
DEFAULT_MAX_TOKENS = int(os.environ.get("ATOOLS_RETRIEVER_MAX_TOKENS", "2048"))
CHARS_PER_TOKEN = 4


def slice_by_token_budget(text: str, max_tokens: int = DEFAULT_MAX_TOKENS) -> str:
    max_chars = max(4096, max_tokens * CHARS_PER_TOKEN)
    if len(text) <= max_chars:
        return text
    lines = text.splitlines(keepends=True)
    head_budget = int(max_chars * 0.25)
    tail_budget = max_chars - head_budget

    head_lines = []
    head_len = 0
    head_idx = 0
    for i, ln in enumerate(lines):
        if head_len + len(ln) > head_budget and head_lines:
            break
        head_lines.append(ln)
        head_len += len(ln)
        head_idx = i + 1

    tail_lines = []
    tail_len = 0
    for j in range(len(lines) - 1, head_idx - 1, -1):
        ln = lines[j]
        if tail_len + len(ln) > tail_budget and tail_lines:
            break
        tail_lines.append(ln)
        tail_len += len(ln)
    tail_lines.reverse()

    omitted_chars = max(0, len(text) - (head_len + tail_len))
    omitted_tokens = omitted_chars // CHARS_PER_TOKEN
    marker = f"\n... [SNIPPED ~{omitted_tokens} MIDDLE TOKENS ({omitted_chars} bytes) TO FOCUS RETRIEVER ATTENTION] ...\n"
    combined = "".join(head_lines) + marker + "".join(tail_lines)
    if len(combined) > max_chars:
        combined = combined[-max_chars:]
    return combined


def _load_host_secrets() -> list[str]:
    secrets = []
    for k in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        v = os.environ.get(k, "").strip()
        if len(v) >= 12:
            secrets.append(v)
    env_file = "/root/.env"
    if os.path.isfile(env_file) and os.access(env_file, os.R_OK):
        try:
            with open(env_file, encoding="utf-8", errors="replace") as f:
                for raw in f:
                    line = raw.strip()
                    if line.startswith("export "):
                        line = line[7:].lstrip()
                    if "=" not in line or line.startswith("#"):
                        continue
                    k, v = line.split("=", 1)
                    if k.strip() in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "ATOOLS_TG_BOT_TOKEN"):
                        v = v.strip().strip("\"'")
                        if len(v) >= 12:
                            secrets.append(v)
        except Exception:
            pass
    return secrets


def scrub_secrets_text(s: str) -> str:
    for secret_val in _load_host_secrets():
        if secret_val in s:
            s = s.replace(secret_val, "[REDACTED_SECRET]")
    s = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED_SECRET]", s)
    s = re.sub(r"sk-[0-9A-Za-z_-]{20,}", "[REDACTED_SECRET]", s)
    s = re.sub(
        r"(?i)(GOOGLE_API_KEY|GEMINI_API_KEY|TOKEN|SECRET|PASSWORD)(\s*=\s*)[^\s]+",
        r"\1\2[REDACTED_SECRET]",
        s,
    )
    s = re.sub(
        r"(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._~+/-]+=*",
        r"\1[REDACTED_SECRET]",
        s,
    )
    return s


def redact(data: bytes, max_tokens: int = DEFAULT_MAX_TOKENS) -> str:
    s = data.decode("utf-8", "replace")
    s = re.sub(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])", "", s).replace("\r", "")
    s = scrub_secrets_text(s)
    return slice_by_token_budget(s.strip(), max_tokens=max_tokens)


def validate(text: str, allowed: set[str]) -> str:
    text = re.sub(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])", "", text).replace("\r", "")
    text = re.sub(
        r"(?i)(?:[^\n]*?)(STATUS:\s*(?:COMPLETED|BLOCKED|HIT_MAX_TURNS|FAILED_TESTS|CRASHED|DIGEST_ERROR|RETRIEVER_FALLBACK))",
        r"\n\1",
        text,
    )

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    start = max(0, len(lines) - 400)
    for i in range(len(lines) - 5, start - 1, -1):
        block = lines[i : i + 5]
        if len(block) != 5:
            continue
        vals = []
        ok = True
        for line, key in zip(block, KEYS):
            cleaned = re.sub(r"^[`*#>\s]+|[`*#>\s]+$", "", line)
            if not cleaned.startswith(key + ":"):
                ok = False
                break
            val = cleaned.split(":", 1)[1].strip()
            if val.startswith("[") and val.endswith("]"):
                val = val[1:-1].strip()
            if not val or len(val) > 1000:
                ok = False
                break
            vals.append(val)
        if ok and vals[0] in allowed:
            out_lines = [f"{k}: {v}" for k, v in zip(KEYS, vals)]
            # Preserve up to 10 optional structured detail lines (DETAILS: / - ...) emitted by Retriever after line 5
            extra_lines = []
            for extra in lines[i + 5 : i + 16]:
                cleaned_extra = re.sub(r"^[`*#>\s]+|[`*#>\s]+$", "", extra)
                if cleaned_extra.startswith(("DETAILS:", "TRIED:", "ROOT_CAUSE:", "FAILING_TESTS:", "- ")):
                    extra_lines.append(cleaned_extra[:500])
                elif extra.startswith("- "):
                    extra_lines.append(extra[:500])
                else:
                    break
            return "\n".join(out_lines + extra_lines)
    return ""


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(64)
    cmd = sys.argv[1]
    data = sys.stdin.buffer.read(4 * 1024 * 1024)
    if cmd == "redact":
        max_tok = int(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_MAX_TOKENS
        print(redact(data, max_tokens=max_tok), end="")
    elif cmd == "validate":
        out = validate(data.decode("utf-8", "replace"), set(sys.argv[2].split("|")))
        if not out:
            raise SystemExit(1)
        print(out)
    else:
        raise SystemExit(64)
