"""Turn agy --output-format stream-json events into short human lines for the live view."""
import json
import time


def _clip(s, n=160):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "~"


def format_event(ev, slug=""):
    """Return a display line for one parsed event, or None to skip it."""
    t = time.strftime("%H:%M:%S")
    tag = f"{t} {slug}" if slug else t
    kind = ev.get("event")
    if kind == "init":
        init = ev.get("init") or {}
        return f"{tag} 🚀 session {ev.get('conversation_id', '?')[:8]} model={init.get('model', '?')}"
    if kind == "dispatch":
        return f"{tag} 📨 {_clip(ev.get('summary'), 200)}"
    if kind == "step_update":
        su = ev.get("step_update") or {}
        st, typ = su.get("state"), su.get("step_type")
        if typ == "tool":
            info = su.get("tool_info") or {}
            params = info.get("parameters") or {}
            arg = params.get("CommandLine") or params.get("TargetFile") or params.get("AbsolutePath") or json.dumps(params)[:120]
            if st == "ACTIVE":
                return f"{tag} 🔧 {info.get('name', su.get('tool_name', '?'))}: {_clip(arg)}"
            if st == "DONE":
                out = info.get("output", "")
                code = "❌" if "exited with code 0" not in out and "code" in out else "✅"
                return f"{tag}    {code} {su.get('duration_seconds', 0):.1f}s"
            return None
        if typ == "agent_response" and st == "DONE":
            u = su.get("usage") or {}
            return f"{tag} 💬 thought {su.get('duration_seconds', 0):.0f}s, {u.get('total_tokens', 0)} tok"
        if typ == "error_message":
            return f"{tag} ⚠️ error step"
        return None
    if kind == "result":
        r = ev.get("result") or {}
        icon = "🏁" if r.get("status") != "ERROR" else "💥"
        msg = r.get("response") or r.get("error") or ""
        return f"{tag} {icon} {r.get('status', '?')}: {_clip(msg, 300)}"
    return None
