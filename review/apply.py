"""How does a decision get into roest_format/markdown.toml?

By editing its text, not by writing it out again from the parsed values: that would drop the
comments, and a rule that is off is one of them.
"""

from __future__ import annotations

import re

from rules import toml_value


def set_enabled(text: str, decisions: dict[str, dict], changes: list[str]) -> str:
    """Comment or uncomment each decided rule's line in the `enable` list."""
    head, tail = text.split("\n]", 1)
    lines = head.split("\n")
    for index, line in enumerate(lines):
        if not (match := re.match(r'(\s*)(?:# )?("(MD\d+)",.*)', line)):
            continue
        decision = decisions.get(match[3], {}).get("decision")
        if decision not in ("on", "off"):
            continue
        lines[index] = match[1] + ("" if decision == "on" else "# ") + match[2]
        if lines[index] != line:
            changes.append(f"{match[3]}: turned {decision}")
    return "\n".join(lines) + "\n]" + tail


def set_setting(text: str, code: str, key: str, value: object, changes: list[str]) -> str:
    """Write `key = value` into the rule's section, adding the line or the section if missing."""
    line = f"{key} = {toml_value(value)}"
    section = re.search(rf"^\[{code}\]\n(?:(?!\[).*\n?)*", text, re.M)
    if section is None:
        # Sections are in rule order: before the first one for a later rule, else at the end.
        later = next((m for m in re.finditer(r"^\[(MD\d+)\]$", text, re.M) if m[1] > code), None)
        at = later.start() if later else len(text)
        changes.append(f"{code}.{key}: added as {toml_value(value)}, in a new section")
        return text[:at].rstrip("\n") + f"\n\n[{code}]\n{line}\n" + ("\n" if later else "") + text[at:]
    body = section[0]
    if existing := re.search(rf"^{re.escape(key)} = (.*)$", body, re.M):
        if existing[1] == toml_value(value):
            return text
        commented = body[: existing.start()].rstrip("\n").rsplit("\n", 1)[-1].startswith("#")
        changes.append(
            f"{code}.{key}: {existing[1]} became {toml_value(value)}"
            + (" (the comment above it may no longer hold)" if commented else "")
        )
        body = body[: existing.start()] + line + body[existing.end() :]
    else:
        changes.append(f"{code}.{key}: added as {toml_value(value)}")
        body = body.rstrip("\n") + f"\n{line}\n" + ("\n" if body.endswith("\n\n") else "")
    return text[: section.start()] + body + text[section.end() :]
