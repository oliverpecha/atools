#!/usr/bin/env python3
import re, sys

KEYS = ["STATUS", "FILES_TOUCHED", "VERIFICATION", "KEY_INSIGHT_OR_BLOCKER", "NEXT_FOR_L1"]

def redact(data):
    s = data.decode("utf-8", "replace")
    s = re.sub(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])", "", s).replace("\r", "")
    pats = [
        r"AIza[0-9A-Za-z_-]{20,}",
        r"sk-[0-9A-Za-z_-]{20,}",
        r"(?i)(GOOGLE_API_KEY|GEMINI_API_KEY|TOKEN|SECRET|PASSWORD)\s*=\s*[^\s]+",
        r"(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._~+/-]+=*"
    ]
    for p in pats:
        s = re.sub(p, "[REDACTED_SECRET]", s)
    return "\n".join(s.splitlines()[-120:])[-8192:]

def validate(text, allowed):
    # Strip ANSI and normalize linebreaks
    text = re.sub(r"\x1b(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])", "", text).replace("\r", "")
    # Find any line containing STATUS: <ALLOWED> and split it to its own line
    text = re.sub(r"(?i)(?:.*?[^\n\w])?(STATUS:\s*(?:COMPLETED|BLOCKED|HIT_MAX_TURNS|FAILED_TESTS|CRASHED|DIGEST_ERROR|RETRIEVER_FALLBACK))", r"\n\1", text)
    
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    start = max(0, len(lines) - 400)
    for i in range(len(lines) - 5, start - 1, -1):
        block = lines[i:i+5]
        if len(block) != 5:
            continue
        vals = []
        ok = True
        for line, key in zip(block, KEYS):
            # Allow key anywhere in line if model prepended asterisks or backticks
            cleaned = re.sub(r"^[`*#>\s]+|[`*#>\s]+$", "", line)
            if not cleaned.startswith(key + ":"):
                ok = False
                break
            val = cleaned.split(":", 1)[1].strip()
            # Clean brackets
            if val.startswith("[") and val.endswith("]"):
                val = val[1:-1].strip()
            if not val or len(val) > 1000:
                ok = False
                break
            vals.append(val)
        if ok and vals[0] in allowed:
            return "\n".join(f"{k}: {v}" for k, v in zip(KEYS, vals))
    return ""

if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(64)
    cmd = sys.argv[1]
    data = sys.stdin.buffer.read(65536)
    if cmd == "redact":
        print(redact(data), end="")
    elif cmd == "validate":
        out = validate(data.decode("utf-8", "replace"), set(sys.argv[2].split("|")))
        if not out:
            raise SystemExit(1)
        print(out)
    else:
        raise SystemExit(64)
