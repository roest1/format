"""Does markdown.toml show everything rumdl can do, with nothing decided out of sight?

Run with `uv run python tests/check_rules.py`.
"""

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).parent.parent
CONFIG = REPO / "roest_format" / "markdown.toml"
DECISIONS = REPO / "decisions.toml"
TITLES = {
    "THE FORMATTER FIXES THESE": "Always",
    "THE FORMATTER FIXES SOME OF THESE": "Sometimes",
    "ONLY THE LINTER CATCHES THESE": "None",
}
# rumdl can fix these only when the setting is true, whatever its own metadata says.
OPT_IN_FIX = {"MD013": "reflow", "MD028": "fix", "MD033": "fix", "MD036": "fix", "MD041": "fix"}
# Left at rumdl's default on purpose: empty, or useless beside `enable` and --no-cache.
UNLISTED = {"disable", "extend-enable", "extend-disable", "include", "exclude", "cache"}


def rumdl(*args: str) -> str:
    return subprocess.run(["rumdl", *args], capture_output=True, text=True, check=True).stdout


text = CONFIG.read_text()
config = tomllib.loads(text)
problems = []

section, listed = None, {}
for line in text.split("\n]", 1)[0].splitlines():
    section = TITLES.get(line.strip("# "), section)
    if match := re.match(r'\s*(?:# )?"(MD\d+)",', line):
        if match[1] in listed:
            problems.append(f"{match[1]} is listed twice")
        listed[match[1]] = section

known = {rule["code"]: rule["fix_availability"] for rule in json.loads(rumdl("rule", "-o", "json"))}
problems += [f"{code} is not listed" for code in known.keys() - listed.keys()]
problems += [f"{code} is listed but rumdl has no such rule" for code in listed.keys() - known.keys()]
for code in known.keys() & listed.keys():
    expected = known[code]
    if code in OPT_IN_FIX:
        if config[code][OPT_IN_FIX[code]]:
            continue
        expected = "None"
    if listed[code] != expected:
        problems.append(f"{code} is in the wrong section: rumdl's fix is {expected}")

for code, settings in config.items():
    if code.startswith("MD") and "enabled" in settings:
        problems.append(f"{code} has an `enabled` key, which overrides the list")

# Compared with the defaults, not read from `rumdl config --config`: that leaves out any setting a
# rule's section does not name, which is the very thing to catch.
defaults = tomllib.loads(rumdl("config", "--defaults", "--no-config", "--output", "toml"))
for table, settings in defaults.items():
    if table != "global" and not table.startswith("MD"):
        continue
    for key in settings.keys() - config.get(table, {}).keys():
        if key == "enabled" or (table == "global" and key in UNLISTED) or (table, key) == ("MD007", "indent"):
            continue
        problems.append(f"{table}.{key} is rumdl's default and not written down")

# A rule switched by hand in one file and not the other leaves a reason that argues for the
# opposite of what the hook does.
on = set(config["global"]["enable"])
decisions = tomllib.loads(DECISIONS.read_text())
problems += [f"{code} is on, and decisions.toml has no decision for it" for code in on - decisions.keys()]
for code, entry in decisions.items():
    decision = entry.get("decision") if isinstance(entry, dict) else None
    if code not in known:
        problems.append(f"{code} is in decisions.toml but rumdl has no such rule")
    elif decision not in ("on", "off", "later"):
        problems.append(f"{code} has the decision {decision!r} in decisions.toml, not on, off or later")
    elif (decision == "on") != (code in on):
        problems.append(f"{code} is {decision!r} in decisions.toml and {'on' if code in on else 'off'} in markdown.toml")

print("\n".join(sorted(problems)) or f"{len(listed)} rules listed, {len(config['global']['enable'])} on")
sys.exit(bool(problems))
