"""Token-saving helpers for fleet workers (stdlib only).

Brings three controls into zdd-fleet, each behind a config switch (default ON):
  - FLEET_TOKENSAVER=1     compact long shell/tool output (limit: FLEET_OUTPUT_LIMIT=4000)
  - FLEET_TERSE=1          append short terse-response instructions
  - FLEET_PREFIX=1         keep prompt prefix parts in a fixed order for prompt caching
"""
import os
import re

DEFAULT_OUTPUT_LIMIT = 4000
HEAD_LINES = 40
TAIL_LINES = 40

ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
ANSI_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")
TS_PREFIX_RE = re.compile(
    r"^\s*(?:\[\d{2}:\d{2}:\d{2}\]|\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?)\s+"
)

GIT_SUB_RE = re.compile(
    r"\bgit\b(?:\s+-[Cc]\s+\S+|\s+--[A-Za-z0-9-]+(?:=\S+)?)*\s+(status|diff|show|log)\b"
)
TEST_CMD_RE = re.compile(
    r"\b(?:pytest|py\.test|unittest|nosetests|vitest|jest|mocha|ctest|rspec)\b"
    r"|\b(?:go|cargo|npm|pnpm|yarn|bun)\s+test\b"
)

PYTEST_HDR_RE = re.compile(r"^={3,}\s+(.+?)\s+={3,}$")
PYTEST_SUM_RE = re.compile(r"^={3,}.*\b(?:passed|failed|errors?|skipped|xfailed|warnings?)\b.*={3,}$")
UNITTEST_RAN_RE = re.compile(r"^Ran \d+ tests? in ")
UNITTEST_SEP_RE = re.compile(r"^={20,}$")
UNITTEST_DASH_RE = re.compile(r"^-{20,}$")
UNITTEST_FAIL_RE = re.compile(r"^(?:FAIL|ERROR):\s+")

TERSE_RULES = (
    "Response style (terse mode):\n"
    "- Answer tersely. Do not restate the task or narrate steps.\n"
    "- Report only the diff/changes (files + commit hash) and checks run + results."
)

_PREFIX_RANKS = {
    "rules": 0,
    "rules.md": 0,
    "rules_md": 0,
    "rules-dsh.md": 0,
    "terse": 1,
    "terse_rules": 1,
    "terse rules": 1,
    "lessons": 2,
    "lessons.md": 2,
    "lessons_md": 2,
    "template": 3,
    "task_template": 3,
    "task template": 3,
    "task-template.md": 3,
    "instructions": 3,
    "task": 5,
    "header": 5,
    "meta": 5,
    "issue_meta": 5,
    "context": 5,
    "body": 6,
    "issue": 6,
    "issue_body": 6,
    "issue body": 6,
    "prompt": 6,
}


def parse_bool(val, default=True):
    """Parse boolean config values from env strings, ints, or bools."""
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return val != 0
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def parse_int(val, default=DEFAULT_OUTPUT_LIMIT):
    """Parse a positive integer limit or return default."""
    if val is None or val == "":
        return default
    try:
        n = int(str(val).strip())
        return n if n > 0 else default
    except (TypeError, ValueError):
        return default


def tokensaver_enabled(cfg=None):
    env = os.environ.get("FLEET_TOKENSAVER")
    if env is not None and env != "":
        return parse_bool(env, True)
    return parse_bool((cfg or {}).get("tokensaver"), True)


def terse_enabled(cfg=None):
    env = os.environ.get("FLEET_TERSE")
    if env is not None and env != "":
        return parse_bool(env, True)
    return parse_bool((cfg or {}).get("terse"), True)


def prefix_enabled(cfg=None):
    env = os.environ.get("FLEET_PREFIX")
    if env is not None and env != "":
        return parse_bool(env, True)
    if cfg and "prefix" in cfg:
        return parse_bool(cfg.get("prefix"), True) and tokensaver_enabled(cfg)
    return tokensaver_enabled(cfg)


def output_limit(cfg=None):
    env = os.environ.get("FLEET_OUTPUT_LIMIT")
    if env is not None and env != "":
        return parse_int(env, DEFAULT_OUTPUT_LIMIT)
    return parse_int((cfg or {}).get("output_limit"), DEFAULT_OUTPUT_LIMIT)


def terse_rules(cfg=None):
    """Return the terse-response instruction block when FLEET_TERSE=1, else empty string."""
    return TERSE_RULES if terse_enabled(cfg) else ""


def strip_ansi(text):
    """Remove ANSI escape sequences and collapse carriage-return overwrites."""
    s = text.replace("\r\n", "\n")
    s = ANSI_OSC_RE.sub("", s)
    s = ANSI_CSI_RE.sub("", s)
    s = ANSI_ESC_RE.sub("", s)
    if "\r" not in s:
        return s
    out = []
    for raw_line in s.split("\n"):
        if "\r" in raw_line:
            parts = [p for p in raw_line.split("\r") if p]
            out.append(parts[-1] if parts else "")
        else:
            out.append(raw_line)
    return "\n".join(out)


def _collapse_repeated(lines):
    """Collapse runs of >=3 identical lines (modulo leading timestamp) into '… (N similar lines)'."""
    out = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            if not out or out[-1] != "":
                out.append("")
            i += 1
            continue
        key = TS_PREFIX_RE.sub("", line).rstrip()
        j = i + 1
        while j < n:
            nxt = lines[j]
            if not nxt.strip():
                break
            if TS_PREFIX_RE.sub("", nxt).rstrip() != key:
                break
            j += 1
        run_len = j - i
        out.append(line)
        if run_len >= 3:
            out.append(f"… ({run_len - 1} similar lines)")
        elif run_len == 2:
            out.append(lines[i + 1])
        i = j
    return out


def _compact_git_status(lines):
    out = []
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if s.startswith('(use "git ') and s.endswith(")"):
            continue
        out.append(ln)
    return out or lines


def _compact_git_diff(lines):
    out = []
    ctx_buf = []

    def flush_ctx():
        if not ctx_buf:
            return
        if len(ctx_buf) <= 2:
            out.extend(ctx_buf)
        else:
            out.append(ctx_buf[0])
            out.append(" ...")
            out.append(ctx_buf[-1])
        ctx_buf.clear()

    in_hunk = False
    for ln in lines:
        if ln.startswith(("diff --git ", "index ", "--- ", "+++ ", "new file ", "deleted file ",
                          "rename ", "Binary files ")):
            flush_ctx()
            in_hunk = False
            out.append(ln)
        elif ln.startswith("@@ "):
            flush_ctx()
            in_hunk = True
            out.append(ln)
        elif in_hunk and ln.startswith(("+", "-", "\\")):
            flush_ctx()
            out.append(ln)
        elif in_hunk and (ln.startswith(" ") or ln == ""):
            ctx_buf.append(ln)
        else:
            flush_ctx()
            in_hunk = False
            out.append(ln)
    flush_ctx()
    return out


def _compact_git_log(lines):
    """Condense verbose `git log` blocks into `<short_hash> <subject>` when commit headers exist."""
    commits = []
    cur_hash = ""
    cur_subj = ""
    in_meta = False
    saw_commit = False

    def flush():
        if cur_hash:
            commits.append(f"{cur_hash} {cur_subj}".strip())

    for ln in lines:
        if ln.startswith("commit "):
            parts = ln.split()
            if len(parts) >= 2 and re.match(r"^[0-9a-f]{7,40}$", parts[1]):
                saw_commit = True
                flush()
                cur_hash = parts[1][:7]
                cur_subj = ""
                in_meta = True
                continue
        if not saw_commit:
            continue
        if in_meta:
            if not ln.strip():
                in_meta = False
            continue
        if not cur_subj and ln.strip():
            cur_subj = ln.strip()
    flush()
    return commits if saw_commit and commits else lines


def _compact_unittest(lines):
    blocks = []
    summary = []
    i = 0
    n = len(lines)
    while i < n:
        if UNITTEST_SEP_RE.match(lines[i]) and i + 1 < n and UNITTEST_FAIL_RE.match(lines[i + 1]):
            block = [lines[i], lines[i + 1]]
            i += 2
            while i < n:
                if UNITTEST_SEP_RE.match(lines[i]):
                    break
                if UNITTEST_DASH_RE.match(lines[i]) and i + 1 < n and UNITTEST_RAN_RE.match(lines[i + 1]):
                    break
                block.append(lines[i])
                i += 1
            blocks.extend(block)
            continue
        if UNITTEST_RAN_RE.match(lines[i]):
            summary = lines[i : min(n, i + 4)]
            break
        i += 1
    if blocks or summary:
        res = blocks + ([""] if blocks and summary else []) + [ln for ln in summary if ln.strip()]
        return res
    return None


def _compact_pytest(lines):
    sections = []
    summary_line = ""
    standalone_failures = []
    cur_title = ""
    cur_lines = []
    keep_titles = {"FAILURES", "ERRORS", "short test summary info"}

    def flush_section():
        if cur_title in keep_titles and cur_lines:
            sections.extend(cur_lines)

    for ln in lines:
        m = PYTEST_HDR_RE.match(ln)
        if m:
            flush_section()
            title = m.group(1).strip()
            if title in keep_titles:
                cur_title = title
                cur_lines = [ln]
                continue
            cur_title = ""
            cur_lines = []
            if PYTEST_SUM_RE.match(ln):
                summary_line = ln
            continue
        if cur_title in keep_titles:
            cur_lines.append(ln)
        elif ln.startswith(("FAILED ", "ERROR ")):
            standalone_failures.append(ln)
        elif PYTEST_SUM_RE.match(ln):
            summary_line = ln
    flush_section()

    out = []
    if sections:
        out.extend(sections)
    for ln in standalone_failures:
        if ln not in out:
            out.append(ln)
    if summary_line and summary_line not in out:
        out.append(summary_line)
    return out if out else None


def _compact_generic_test(lines):
    fail_re = re.compile(
        r"(?:^---\s*FAIL:|^FAIL\b|^ERROR\b|\bFAILED\b|AssertionError|Traceback|panic:|panicked at|^\s*●\s+|^\s*[✗×]\s+)"
    )
    kept = []
    for idx, ln in enumerate(lines):
        if fail_re.search(ln):
            kept.append(ln)
            for nxt in lines[idx + 1 : idx + 4]:
                if nxt not in kept and nxt.strip():
                    kept.append(nxt)
    tail = [ln for ln in lines[-5:] if ln.strip() and ln not in kept]
    res = kept + tail
    return res if res else None


def _is_test_runner(cmd_str, lines):
    if TEST_CMD_RE.search(cmd_str):
        return True
    sample = "\n".join(lines[:30] + lines[-20:])
    if "=== test session starts ===" in sample or "=== FAILURES ===" in sample:
        return True
    if any(UNITTEST_RAN_RE.match(ln) for ln in lines[-15:]):
        return True
    return False


def _compact_test_output(lines):
    if any(UNITTEST_RAN_RE.match(ln) for ln in lines[-20:]):
        res = _compact_unittest(lines)
        if res:
            return res
    if any("====" in ln for ln in lines):
        res = _compact_pytest(lines)
        if res:
            return res
    res = _compact_generic_test(lines)
    return res if res else lines


def _fit_limit(lines, lim):
    """Ensure joined lines fit within `lim` characters while keeping head and tail."""
    max_line = max(120, lim // 8)
    clipped = []
    for ln in lines:
        if len(ln) > max_line:
            half = max(40, (max_line - 3) // 2)
            clipped.append(ln[:half] + " … " + ln[-half:])
        else:
            clipped.append(ln)
    out = "\n".join(clipped)
    if len(out) <= lim:
        return out

    total = len(clipped)
    for k in range(min(HEAD_LINES, total // 2), 0, -1):
        omitted = total - 2 * k
        cand_lines = (
            clipped[:k] + [f"… ({omitted} lines omitted)"] + clipped[-k:]
            if omitted > 0
            else clipped
        )
        cand = "\n".join(cand_lines)
        if len(cand) <= lim:
            return cand

    if lim < 30:
        return out[:lim]
    marker = "\n… (truncated)\n"
    avail = lim - len(marker)
    head_n = avail // 2
    tail_n = avail - head_n
    return out[:head_n] + marker + (out[-tail_n:] if tail_n > 0 else "")


def compact_with_stats(cmd, text, limit=None, cfg=None):
    """Compact long tool/shell output and return (compacted_text, chars_before, chars_after)."""
    if text is None:
        return "", 0, 0
    raw = text if isinstance(text, str) else str(text)
    before = len(raw)
    lim = output_limit(cfg) if limit is None else int(limit)
    if not tokensaver_enabled(cfg) or before <= lim:
        return raw, before, before

    cleaned = strip_ansi(raw)
    lines = [ln.rstrip() for ln in cleaned.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()

    cmd_str = " ".join(str(x) for x in cmd) if isinstance(cmd, (list, tuple)) else str(cmd or "")
    git_m = GIT_SUB_RE.search(cmd_str)
    if git_m:
        sub = git_m.group(1)
        if sub == "status":
            lines = _compact_git_status(lines)
        elif sub in ("diff", "show"):
            lines = _compact_git_diff(lines)
        elif sub == "log":
            lines = _compact_git_log(lines)
    elif _is_test_runner(cmd_str, lines):
        lines = _compact_test_output(lines)

    lines = _collapse_repeated(lines)
    if len(lines) > HEAD_LINES + TAIL_LINES:
        omitted = len(lines) - (HEAD_LINES + TAIL_LINES)
        lines = lines[:HEAD_LINES] + [f"… ({omitted} lines omitted)"] + lines[-TAIL_LINES:]

    out = _fit_limit(lines, lim)
    if len(out) >= before:
        return raw, before, before
    return out, before, len(out)


def compact_output(cmd, text, limit=None, cfg=None):
    """Shrink long tool/shell output before it enters the model conversation."""
    out, _, _ = compact_with_stats(cmd, text, limit=limit, cfg=cfg)
    return out


def stable_prefix(parts):
    """Build a task message with unchanging parts first in a fixed order and issue body last."""
    if not parts:
        return ""
    if isinstance(parts, dict):
        items = list(parts.items())
    elif isinstance(parts, (list, tuple)):
        if all(isinstance(p, (list, tuple)) and len(p) == 2 for p in parts):
            items = list(parts)
        else:
            cleaned = [str(p).strip() for p in parts if p is not None and str(p).strip()]
            return "\n\n".join(cleaned)
    else:
        return str(parts).strip()

    ranked = []
    for idx, (k, v) in enumerate(items):
        if v is None:
            continue
        text = str(v).strip()
        if not text:
            continue
        kl = str(k).strip().lower()
        rank = _PREFIX_RANKS.get(kl, 4)
        ranked.append((rank, kl if rank == 4 else "", idx, text))
    ranked.sort(key=lambda x: (x[0], x[1], x[2]))
    return "\n\n".join(item[3] for item in ranked)


def saved_line(before, after):
    """Format a compact_output savings note for the `📊 this turn:` comment."""
    saved_chars = max(0, int(before) - int(after))
    if saved_chars <= 0:
        return ""
    saved_tokens = max(1, saved_chars // 4)
    return f"💾 compact_output saved ~{saved_tokens:,} tokens ({int(before):,} → {int(after):,} chars)"
