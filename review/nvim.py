"""Go through every rumdl rule in Neovim, one Markdown file per rule, each with a box to tick.

`uv run --group review python review/nvim.py ~/github` writes the files and opens them in
Neovim with `review.lua` loaded for that session. A rule's file shows what the hook does to a
sample, what the rule reports in the repos named, and what other tools make of the same sample.

Saving a file applies it, through `python review/nvim.py save FILE`: a ticked "on" box turns the
rule on in `roest_format/markdown.toml`, the settings block is written there too, and the
decision with its reason goes to `decisions.toml`. The file is then written again from the result.

The files quote lines from the repos scanned, so they are written outside this repo.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from apply import set_enabled, set_setting
from rules import CONFIG, FENCE, ScanFailed, closes, compare, decide, find_repos, load_state, read_decisions, replace, run_rule, scan, toml_value

HERE = Path(__file__).resolve().parent
OUT = Path(
    os.environ.get("FORMAT_REVIEW_DIR")
    or Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "roest-format" / "review"
)
STATE = OUT / "state.json"
INDEX = OUT / "index.md"

FIX = {"fixes": "the hook fixes it", "fixes-some": "the hook fixes some", "reports": "the hook only reports it"}
GLYPH = {"on": "●", "off": "✕", "later": "◐", None: "○"}
# The language on the fence of a Markdown sample. Not "markdown": Neovim then parses the block as
# Markdown, and `:Render` draws every Markdown tree it finds, so the sample's headings came out as
# pictures over the block. The sample is there to be read as source.
SOURCE = "text"
# The sample's fence says so when the sample has no newline after its last line, which a fenced
# block cannot show and one rule is about.
NO_FINAL_NEWLINE = "no-final-newline"
# The box that asks for hits under each choice of a setting. Ticked, the counts are shown.
COUNT_BOX = "count hits on my Markdown under each choice (takes a few seconds)"
# Sample hits listed in a rule's file: enough to see the pattern.
EXAMPLES_SHOWN = 12
# Widest bar in the per-repo table, in characters.
BAR_WIDTH = 16
# A quoted source line longer than this is cut: some Markdown files hold a paragraph per line.
SOURCE_WIDTH = 160

LEGEND = """\
| Key | What it does |
| --- | --- |
| Enter | On a rule: opens it. On a box: ticks or unticks it, and saves. On a file path: opens that file at that line. |
| `]r` `[r` | Next rule, previous rule |
| `]u` | Next rule not decided yet |
| Backspace | Back to this list |
| `:w` | Save, which applies whatever you changed: a box, the reason, a setting, the sample |
| `g?` | This table, from anywhere |
| `:Render` | Draws the page as rendered Markdown. Enter still ticks a box. |

In a rule's file:

- Tick **on** and the rule is on in `markdown.toml` from that save.
- Tick **off** to record that you looked and decided against it.
- Untick both and the rule is off and undecided again.
- Write why after `Why:`. A reason with no box ticked keeps the rule on the list as a note.
- Change the sample or a setting and save: everything on the page is worked out again."""


# ---------------------------------------------------------------------------------------------
# Small pieces of Markdown
# ---------------------------------------------------------------------------------------------


def fenced(language: str, text: str) -> str:
    """`text` in a code fence long enough that no fence inside the text can close it."""
    longest = max((len(run) for run in re.findall(r"^\s*(`{3,})", text, re.M)), default=2)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}{'' if text.endswith(chr(10)) or not text else chr(10)}{fence}"


def diff_block(rows: list[dict]) -> str:
    lines = []
    for row in rows:
        lines.append({"same": " ", "add": "+", "del": "-"}[row["op"]] + row["text"])
        if row["noeol"]:
            lines.append("\\ No newline at end of file")
    return fenced("diff", "\n".join(lines) + "\n")


def changed(rows: list[dict]) -> bool:
    return any(row["op"] != "same" for row in rows)


def cell(text: object) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def count(number: int, noun: str) -> str:
    """"1 hit", "2 hits", "1,204 hits"."""
    return f"{number:,} {noun}{'' if number == 1 else 's'}"


def code(value: object) -> str:
    return "unset" if value is None else f"`{toml_value(value)}`"


def demoted(doc: str, by: int) -> str:
    """A rule's documentation, to sit under our headings: every heading `by` levels deeper, and its
    Markdown examples fenced as SOURCE."""
    lines, fence = [], None
    for line in doc.splitlines():
        if fence is None:
            if match := FENCE.match(line):
                fence = match[1]
                if match[2] in ("markdown", "md"):
                    line = line[: match.start(2)] + SOURCE
            elif match := re.match(r"(#{1,6}) ", line):
                line = "#" * min(6, len(match[1]) + by) + line[len(match[1]) :]
        elif closes(line, fence):
            fence = None
        lines.append(line)
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------
# State: everything a file is written from, kept so one save redoes one rule
# ---------------------------------------------------------------------------------------------


def choice_hits(repos: dict[str, Path], rule: dict) -> dict[str, dict[str, dict[str, int]]]:
    """For each setting with fixed choices: hits per repo under each choice.

    One scan of every repo per choice, one at a time because rumdl already uses every core. That
    is seconds for one rule and minutes for all of them, so it is done only where asked for.
    """
    counted: dict[str, dict[str, dict[str, int]]] = {}
    for setting in rule["settings"]:
        for choice in setting["choices"] or []:
            found = scan(repos, [rule["code"]], {rule["code"]: {setting["key"]: choice}})[rule["code"]]
            counted.setdefault(setting["key"], {})[str(choice)] = {repo: counts["hits"] for repo, counts in found["repos"].items()}
    return counted


def work_out(state: dict, rule: dict, settings_changed: bool = False) -> None:
    """Redo what a rule's file shows from its sample, and from its settings if they changed."""
    rule["run"] = run_rule(rule["code"], {}, rule["sample"])
    rule["compare"] = compare(rule["sample"])
    if settings_changed:
        repos = {name: Path(path) for name, path in state["repos"].items()}
        rule["impact"] = scan(repos, [rule["code"]], {}).get(rule["code"], {"repos": {}, "samples": []})
        if rule["choices"]:
            rule["choices"] = choice_hits(repos, rule)


def build(paths: list[Path]) -> dict:
    """The state for a fresh start: every rule, its sample run and compared, and the repos scanned."""
    print("Reading rumdl's rules…", flush=True)
    loaded = load_state()
    repos, skipped = find_repos(paths)
    rules = {}
    for rule in loaded["rules"]:
        sample = rule["examples"][rule["startExample"]]["text"] if rule["examples"] else ""
        rules[rule["code"]] = {
            **{key: rule[key] for key in ("code", "name", "aliases", "summary", "what", "category", "url", "fix", "rumdlDefault", "docText", "quiet", "settings")},
            "sample": sample,
            "problems": [],
        }
    by_topic = sorted(rules.values(), key=lambda rule: (rule["category"] == "other", rule["category"], rule["code"]))
    state = {
        "rules": rules,
        "order": [rule["code"] for rule in by_topic],
        "catalog": loaded["catalog"],
        "rumdl": loaded["rumdl"],
        "repos": {name: str(path) for name, path in repos.items()},
        "skipped": skipped,
        # Kept from the last start, for the repos named again this time.
        "excluded": [repo for repo in last_excluded() if repo in repos],
    }
    if repos:
        print(f"Scanning {len(repos)} repos with every rule on…", flush=True)
    impact = scan(repos, list(rules), {})
    print("Running each rule's sample through rumdl and the other tools…", flush=True)

    def finish(rule: dict) -> None:
        rule["impact"] = impact.get(rule["code"], {"repos": {}, "samples": []})
        rule["choices"] = {}
        work_out(state, rule)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(finish, rules.values()))
    return state


def last_excluded() -> list[str]:
    """The repos unticked in the last session, or none if its state cannot be read."""
    try:
        return json.loads(STATE.read_text()).get("excluded", [])
    except (OSError, ValueError):
        return []


def totals(impact: dict, excluded: list[str]) -> dict:
    rows = sorted(((repo, counts) for repo, counts in impact["repos"].items() if repo not in excluded), key=lambda row: -row[1]["hits"])
    return {
        "rows": rows,
        "hits": sum(counts["hits"] for _, counts in rows),
        "files": sum(counts["files"] for _, counts in rows),
        "fixable": sum(counts["fixable"] for _, counts in rows),
    }


# ---------------------------------------------------------------------------------------------
# Writing a rule's file
# ---------------------------------------------------------------------------------------------


def hook_section(rule: dict) -> list[str]:
    run = rule["run"]
    final = rule["sample"].endswith("\n") or not rule["sample"]
    lines = [
        "## What the hook does",
        "",
        "Only this rule is on, with the settings below. Edit the sample and save to try your own.",
        "",
        "### Sample",
        "",
        fenced(SOURCE if final else f"{SOURCE} {NO_FINAL_NEWLINE}", rule["sample"]),
        "",
    ]
    if not final:
        lines += [f"`{NO_FINAL_NEWLINE}` on the fence means the sample ends without a newline. Delete the word to give it one.", ""]
    if "error" in run:
        return [*lines, "### After the hook", "", fenced("text", run["error"])]
    left = list(run["left"])
    fixed = len(run["warnings"]) - len(left)
    if not run["warnings"]:
        lines += ["### After the hook: nothing reported", ""]
        lines.append(
            "This rule reports nothing on any sample with these settings. It needs a setting first, or files on "
            "disk, or another flavor: see its documentation below."
            if rule["quiet"]
            else "Nothing reported on this sample with these settings."
        )
        return lines
    lines += [f"### After the hook: {len(run['warnings'])} reported, {fixed} fixed, {len(left)} left for you", ""]
    if changed(run["diff"]):
        lines += [diff_block(run["diff"]), ""]
    else:
        lines += ["The hook changes nothing here. It fails the commit until you fix these by hand.", ""]
    for warning in run["warnings"]:
        # A warning still there after the fix, matched by message since the fix can move its line.
        stays = next((item for item in left if item["message"] == warning["message"]), None)
        if stays:
            left.remove(stays)
        lines.append(f"- line {warning['line']}: {warning['message']} ({'left for you' if stays else 'fixed'})")
    return lines


def settings_section(rule: dict, config: dict, excluded: list[str], state_has_repos: bool) -> list[str]:
    lines = ["## Settings", ""]
    if not rule["settings"]:
        return [*lines, "This rule has no settings."]
    current = config.get(rule["code"], {})
    block = [f"[{rule['code']}]"]
    for setting in rule["settings"]:
        value = current.get(setting["key"])
        block.append(f"# {setting['key']} =" if value is None else f"{setting['key']} = {toml_value(value)}")
    lines += [
        "Change a value and save: it is written to `markdown.toml`, and this page is worked out again.",
        "A line starting with `#` is a setting rumdl leaves unset. Remove the `#` and give it a value to set it.",
        "",
        fenced("toml", "\n".join(block) + "\n"),
        "",
    ]
    if state_has_repos and any(setting["choices"] for setting in rule["settings"]):
        lines += [f"- [{'x' if rule['choices'] else ' '}] {COUNT_BOX}", ""]
    for setting in rule["settings"]:
        described = " ".join(setting["description"].split("\n\n")[0].split())
        lines.append(f"- `{setting['key']}`, rumdl's default {code(setting['default'])}. {described}")
        if setting["choices"]:
            lines.append(f"  Choices: {', '.join(f'`{choice}`' for choice in setting['choices'])}.")
        if hits := rule["choices"].get(setting["key"]):
            counted = [f"`{choice}` {sum(n for repo, n in by_repo.items() if repo not in excluded):,}" for choice, by_repo in hits.items()]
            lines.append(f"  Hits on my Markdown under each choice: {' · '.join(counted)}.")
    return lines


def impact_section(state: dict, rule: dict) -> list[str]:
    lines = ["## On my Markdown", ""]
    if not state["repos"]:
        return [*lines, "No repos were named when this was started, so there is nothing to count."]
    excluded = state["excluded"]
    total = totals(rule["impact"], excluded)
    scanned = len(state["repos"]) - len(excluded)
    if not total["hits"]:
        return [*lines, f"0 hits in {count(scanned, 'repo')}. Turning this rule on changes nothing there today."]
    lines += [
        f"**{count(total['hits'], 'hit')}** in {count(total['files'], 'file')}, across {count(scanned, 'repo')}. "
        f"The hook fixes {total['fixable']:,} and leaves {total['hits'] - total['fixable']:,} for you.",
        "",
        "| Repo | Hits | Files | |",
        "| --- | ---: | ---: | --- |",
    ]
    most = total["rows"][0][1]["hits"]
    for repo, counts in total["rows"]:
        bar = "█" * max(1, round(BAR_WIDTH * counts["hits"] / most))
        lines.append(f"| {cell(repo)} | {counts['hits']:,} | {counts['files']:,} | {bar} |")
    lines += ["", "Examples. Enter on one opens the file at that line.", ""]
    home = str(Path.home())
    # In the table's order, so the examples come from the repos with the most hits.
    rank = {repo: place for place, (repo, _) in enumerate(total["rows"])}
    for sample in sorted((s for s in rule["impact"]["samples"] if s["repo"] in rank), key=lambda s: rank[s["repo"]])[:EXAMPLES_SHOWN]:
        path = f"{state['repos'][sample['repo']]}/{sample['file']}"
        path = "~" + path[len(home) :] if path.startswith(home + "/") else path
        lines.append(f"- {path}:{sample['line']} · {sample['message']}")
        # Indented six spaces: a code block inside the list item, so the quoted line stays literal.
        lines += ["", f"      {sample['text'][:SOURCE_WIDTH]}", ""]
    return lines[:-1]


def hit_list(hits: list[dict] | dict) -> list[str]:
    if isinstance(hits, dict):
        return [f"Failed: {hits.get('error')}"]
    if not hits:
        return ["Reports nothing."]
    return [f"- line {hit['line']}: `{hit['rule']}` {hit.get('name') or ''} · {hit['message']}".replace("  ", " ") for hit in hits]


def formatter(name: str, result: dict | None, run: dict) -> list[str]:
    lines = [f"### {name}", ""]
    if result is None:
        return [*lines, "Not installed."]
    if "error" in result:
        return [*lines, f"Failed: {result['error']}"]
    if not changed(result["diff"]):
        return [*lines, "Leaves the sample as it is."]
    if result["output"] == run.get("fixed"):
        return [*lines, "Same result as rumdl's fix."]
    return [*lines, "Rewrites the sample, and not to what rumdl's fix gives:", "", diff_block(result["diff"])]


def others_section(state: dict, rule: dict) -> list[str]:
    catalog, others, versions = state["catalog"], rule["compare"], state["catalog"].get("versions", {})
    lines = ["## Other tools on the same sample", "", "Each with its own defaults."]
    if problem := catalog.get("error") or others.get("nodeError"):
        lines += ["", f"Prettier, markdownlint and remark-lint: {problem}"]
    else:
        lines += ["", *formatter(f"Prettier {versions.get('prettier', '')}", others.get("prettier"), rule["run"])]
    lines += ["", *formatter(f"mdformat {versions.get('mdformat', '')}", others.get("mdformat"), rule["run"])]
    if "markdownlint" in catalog:
        lines += ["", f"### markdownlint {versions.get('markdownlint', '')}", ""]
        if theirs := catalog["markdownlint"]["rules"].get(rule["code"]):
            same_rule = theirs["name"] == rule["name"] or theirs["name"] in rule["aliases"]
            lines.append(
                f"`{rule['code']}` {theirs['name']}: {theirs['summary']}. "
                + ("On by default, like every markdownlint rule." if same_rule else f"**A different rule from rumdl's {rule['name']}, under the same number.**")
            )
            if rule["code"] in catalog["markdownlint"]["offForPrettier"]:
                lines.append("Its own `prettier` style turns this rule off, which leaves the formatting to Prettier.")
            if rule["code"] in catalog["markdownlint"]["offWhenRelaxed"]:
                lines.append("Its own `relaxed` style turns this rule off.")
            if theirs["settings"]:
                ours = {setting["key"].replace("-", "_"): setting for setting in rule["settings"]}
                lines += ["", "| Its setting | markdownlint's default | rumdl's default |", "| --- | --- | --- |"]
                for key, default in theirs["settings"].items():
                    mine = code(ours[key]["default"]) if key in ours else "no such setting"
                    differs = key in ours and ours[key]["default"] != default
                    lines.append(f"| `{key}` | {cell(code(default))} | {cell(mine)}{' **differs**' if differs else ''} |")
        else:
            lines.append(f"markdownlint has no rule {rule['code']}: this one is rumdl's own.")
        if "markdownlint" in others:
            hits = others["markdownlint"].get("warnings", others["markdownlint"])
            mine = [hit for hit in hits if hit["rule"] == rule["code"]] if isinstance(hits, list) else hits
            rest = [hit for hit in hits if hit["rule"] != rule["code"]] if isinstance(hits, list) else []
            lines += ["", "On this sample, with every rule on:", "", *hit_list(mine)]
            if rest:
                names = sorted({hit["rule"] for hit in rest})
                lines += ["", f"Its other rules report {len(rest)} more: {', '.join(names)}."]
    if "remark" in others:
        lines += ["", "### remark-lint", "", "It has no rule numbers, so a rule that fires here is its nearest match."]
        for preset, hits in others["remark"].items():
            lines += ["", f"Preset `{preset}` ({len(catalog.get('remark', {}).get(preset, []))} rules):", "", *hit_list(hits)]
    return lines


def rule_file(state: dict, rule: dict, config: dict, decisions: dict) -> str:
    code_, decision = rule["code"], decisions.get(rule["code"], {})
    on = code_ in config["global"]["enable"]
    off = not on and decision.get("decision") == "off"
    in_markdownlint = "markdownlint" in state["catalog"] and code_ in state["catalog"]["markdownlint"]["rules"]
    facts = [
        FIX[rule["fix"]],
        "on by default in rumdl" if rule["rumdlDefault"] else "opt-in in rumdl: off unless asked for",
        "in markdownlint" if in_markdownlint else "rumdl's own, not in markdownlint",
        "Prettier formats this itself" if code_ in state["catalog"].get("markdownlint", {}).get("offForPrettier", []) else "",
        f"topic: {rule['category']}",
    ]
    lines = [
        f"# {code_} {rule['name']}",
        "",
        f"**{rule['summary']}.** {rule['what']}".strip(),
        "",
        f"- [{'x' if on else ' '}] on",
        f"- [{'x' if off else ' '}] off",
        "",
        f"Why: {decision.get('reason', '')}".rstrip() + (" " if not decision.get("reason") else ""),
        "",
        *(line for problem in rule["problems"] for line in (f"> **Not applied:** {problem}", "")),
        " · ".join(fact[0].upper() + fact[1:] for fact in facts if fact) + ".",
        "",
        *hook_section(rule),
        "",
        *settings_section(rule, config, state["excluded"], bool(state["repos"])),
        "",
        *impact_section(state, rule),
        "",
        *others_section(state, rule),
        "",
        "## rumdl's documentation",
        "",
        f"<{rule['url']}>",
        "",
        demoted(rule["docText"], 2),
    ]
    return "\n".join(lines).rstrip("\n") + "\n"


def index_file(state: dict, config: dict, decisions: dict) -> str:
    def status(code_: str) -> str | None:
        if code_ in config["global"]["enable"]:
            return "on"
        found = decisions.get(code_, {}).get("decision")
        return found if found in ("off", "later") else None

    codes = state["order"]
    counted = {name: sum(status(code_) == name for code_ in codes) for name in ("on", "off", "later")}
    decided = counted["on"] + counted["off"]
    lines = [
        f"# rumdl rules: {decided} of {len(codes)} decided",
        "",
        f"{counted['on']} on · {counted['off']} off · {counted['later']} with a note · {len(codes) - decided} to go. "
        "A rule ticked on is on in `roest_format/markdown.toml` from that save. Reasons are in `decisions.toml`.",
        "",
        "## How to use this",
        "",
        LEGEND,
        "",
        "## Rules",
        "",
        f"{GLYPH['on']} on · {GLYPH['off']} off · {GLYPH['later']} has a note · {GLYPH[None]} not decided. Enter on a rule opens it.",
    ]
    topic = None
    for code_ in codes:
        rule = state["rules"][code_]
        if rule["category"] != topic:
            topic = rule["category"]
            members = [c for c in codes if state["rules"][c]["category"] == topic]
            done = sum(status(c) in ("on", "off") for c in members)
            lines += ["", f"### {topic}: {done} of {len(members)} decided", ""]
        hits = f"{count(totals(rule['impact'], state['excluded'])['hits'], 'hit')} · " if state["repos"] else ""
        reason = decisions.get(code_, {}).get("reason")
        lines.append(f"- {GLYPH[status(code_)]} {code_} {rule['name']} · {hits}{FIX[rule['fix']]}" + (f" · {reason}" if reason else ""))
    if state["repos"]:
        lines += [
            "",
            "## Repos scanned",
            "",
            "Counted: the `.md` and `.markdown` files git tracks in each, which are the ones the hook is given.",
            "Untick a repo whose Markdown is not yours to format and save. Every count on every page is worked",
            "out again without it."
            + (f" {state['skipped']} linked worktrees and submodules were skipped: they repeat a repo already here." if state["skipped"] else ""),
            "",
        ]
        for repo in sorted(state["repos"]):
            hits = sum(rule["impact"]["repos"].get(repo, {}).get("hits", 0) for rule in state["rules"].values())
            lines.append(f"- [{' ' if repo in state['excluded'] else 'x'}] {repo} · {count(hits, 'hit')} with every rule on")
    return "\n".join(lines) + "\n"


def write_all(state: dict, only: str | None = None) -> None:
    """Write the state, the index, and every rule's file, or just the one rule's."""
    config, decisions = tomllib.loads(CONFIG.read_text()), read_decisions()
    OUT.mkdir(parents=True, exist_ok=True)
    for code_ in [only] if only else state["order"]:
        (OUT / f"{code_}.md").write_text(rule_file(state, state["rules"][code_], config, decisions))
    INDEX.write_text(index_file(state, config, decisions))
    undecided = [c for c in state["order"] if c not in config["global"]["enable"] and decisions.get(c, {}).get("decision") != "off"]
    # What review.lua reads to move between rules: small, so it is not the whole state.
    (OUT / "status.json").write_text(json.dumps({"order": state["order"], "undecided": undecided}))
    # Every save starts by reading this file, so half of one would stop all the saves after it.
    replace(STATE, json.dumps(state))


# ---------------------------------------------------------------------------------------------
# Reading a saved file back
# ---------------------------------------------------------------------------------------------


def block_after(text: str, heading: str, language: str) -> tuple[str, str] | None:
    """The first code block in `language` after `heading`: its fence's other words, and its body."""
    start = text.find(f"\n{heading}")
    if start < 0:
        return None
    match = re.search(rf"^(`{{3,}}){language}([^\n]*)\n(.*?)^\1[ \t]*$", text[start:], re.M | re.S)
    return (match[2].strip(), match[3]) if match else None


def save_rule(state: dict, code_: str, text: str) -> tuple[str, bool]:
    """Apply a rule's saved file. Returns a line to show, and whether something was not applied."""
    rule = state["rules"][code_]
    head = text.split("\n## ", 1)[0]
    on = bool(re.search(r"^- \[[xX]\] on\b", head, re.M))
    off = bool(re.search(r"^- \[[xX]\] off\b", head, re.M))
    # To the next blank line, not the end of the line: an editor that wraps text as it is typed
    # would otherwise lose all but the first line of a long reason.
    reason = " ".join((re.search(r"^Why:(.*(?:\n.*\S.*)*)", head, re.M) or ["", ""])[1].split())
    problems, changes = [], []

    before = rule["sample"]
    if sample := block_after(text, "### Sample", SOURCE):
        words, body = sample
        rule["sample"] = body[:-1] if NO_FINAL_NEWLINE in words and body.endswith("\n") else body

    config_text = CONFIG.read_text()
    current = tomllib.loads(config_text).get(code_, {})
    # Only where the page has a settings block: without one, the first TOML after the heading is
    # an example in rumdl's documentation.
    if block := rule["settings"] and block_after(text, "## Settings", "toml"):
        try:
            wanted = {key: value for key, value in tomllib.loads(block[1]).get(code_, {}).items() if current.get(key) != value}
        except tomllib.TOMLDecodeError as error:
            wanted = {}
            problems.append(f"the settings block is not valid TOML ({error}). The settings were left as they were.")
        if wanted:
            # Tried before it is written, so a value rumdl rejects never reaches markdown.toml.
            trial = run_rule(code_, wanted, rule["sample"])
            refused = [trial["error"]] if "error" in trial else trial["configWarnings"]
            if refused:
                problems.append(f"rumdl refused the settings ({' '.join(refused)}). They were left as they were.")
            else:
                for key, value in wanted.items():
                    config_text = set_setting(config_text, code_, key, value, changes)

    if on and off:
        problems.append("both boxes are ticked. Untick one and save again.")
    else:
        config_text = set_enabled(config_text, {code_: {"decision": "on" if on else "off"}}, changes)
    tomllib.loads(config_text)  # Never replace a readable config with one that is not.
    if changes:
        replace(CONFIG, config_text)
    # After the config, so a config that could not be written leaves no decision that disagrees.
    if not (on and off):
        decide(code_, "on" if on else "off" if off else "later" if reason else None, reason)

    settings_changed = any(change.startswith(f"{code_}.") for change in changes)
    count = bool(re.search(rf"^- \[[xX]\] {re.escape(COUNT_BOX)}", text, re.M))
    if not count:
        rule["choices"] = {}
    elif not rule["choices"]:
        rule["choices"] = choice_hits({name: Path(path) for name, path in state["repos"].items()}, rule)
    rule["problems"] = problems
    if settings_changed or rule["sample"] != before:
        work_out(state, rule, settings_changed)
    write_all(state, only=code_)
    if problems:
        return f"{code_} not applied: {problems[0]}", True
    now = "on in markdown.toml" if on else "off, decided" if off else "noted, not decided" if reason else "not decided"
    return f"{code_} is {now}." + (f" Changed: {'; '.join(changes)}." if changes else ""), False


def save_index(state: dict, text: str) -> str:
    """Apply the saved index: which repos count."""
    boxes = dict((name, mark) for mark, name in re.findall(r"^- \[([ xX])\] (.+?) ·", text, re.M))
    state["excluded"] = sorted(repo for repo in state["repos"] if boxes.get(repo, "x") == " ")
    write_all(state)
    return f"Counting {len(state['repos']) - len(state['excluded'])} of {count(len(state['repos']), 'repo')}."


def save(path: Path) -> int:
    state = json.loads(STATE.read_text())
    if path.name == INDEX.name:
        print(save_index(state, path.read_text()))
        return 0
    if path.stem not in state["rules"]:
        return 0
    try:
        message, failed = save_rule(state, path.stem, path.read_text())
    except ScanFailed as error:
        # What was saved is already in markdown.toml, but no page gets the short count.
        message, failed = f"{path.stem}: the counts were not updated. {error}", True
    print(message)
    return 2 if failed else 0


def main() -> None:
    if sys.argv[1:2] == ["save"]:
        sys.exit(save(Path(sys.argv[2]).resolve()))
    paths = [Path(arg) for arg in sys.argv[1:]]
    if missing := [str(path) for path in paths if not path.expanduser().is_dir()]:
        sys.exit(f"Not a folder: {', '.join(missing)}")
    write_all(build(paths))
    print(f"Wrote {OUT}", flush=True)
    env = {**os.environ, "FORMAT_REVIEW_DIR": str(OUT), "FORMAT_REVIEW_PYTHON": sys.executable, "FORMAT_REVIEW_SCRIPT": str(Path(__file__).resolve())}
    if os.environ.get("FORMAT_REVIEW_NO_EDITOR"):
        return
    os.execvpe("nvim", ["nvim", "-S", str(HERE / "review.lua"), str(INDEX)], env)


if __name__ == "__main__":
    main()
