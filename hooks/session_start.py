#!/usr/bin/env python3
"""agy SessionStart hook: inject the fleet rules once per conversation (standing context,
so each task message only carries the task)."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fleet.common import load_config  # noqa: E402
from fleet.tokensaver import prefix_enabled, stable_prefix, terse_rules  # noqa: E402

RULES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "RULES.md")


def build_system_message(rules_path=RULES, cfg=None):
    with open(rules_path, encoding="utf-8") as f:
        text = f.read()
    if cfg is None:
        cfg = load_config()
    terse = terse_rules(cfg)
    if prefix_enabled(cfg):
        return stable_prefix({"rules": text, "terse": terse})
    return f"{text.rstrip()}\n\n{terse}" if terse else text


def main():
    try:
        out = {"injectSteps": [{"systemMessage": {"systemMessage": build_system_message()}}]}
    except Exception:
        out = {}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
