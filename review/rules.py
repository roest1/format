"""What does each rumdl rule do, to a sample and to real Markdown, and what was decided about it?

`nvim.py` draws this for the reader. Here is what it draws from: rumdl's own account of its rules,
one rule run on one text, what Prettier, mdformat, markdownlint and remark-lint make of the same
text, a scan of the files the hook would be given in whole repos, and `decisions.toml`.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CONFIG = REPO / "roest_format" / "markdown.toml"
DECISIONS = REPO / "decisions.toml"
DECISIONS_HEADER = """\
# What was decided about each rumdl rule, and why. `review/nvim.py` writes this file when a rule's
# page is saved. What the hook runs is in `roest_format/markdown.toml`, settings included.
#
# decision: "on", "off", or "later" for a rule with a note and no decision. A rule with no entry
# has neither.
"""

# Next to the interpreter first: under `uv run` that is the version pyproject.toml pins, which is
# the one the hook runs.
RUMDL = shutil.which("rumdl", path=str(Path(sys.executable).parent)) or shutil.which("rumdl") or "rumdl"

# A rule's sample hits kept from each repo: enough to see the pattern without holding every hit
# of a rule that fires tens of thousands of times.
SAMPLES_PER_REPO = 3
# How deep below a path on the command line a repo is looked for: `~/github/orgs/<org>/<repo>`.
REPO_SEARCH_DEPTH = 3
# Bytes one rumdl run of a scan may use. A scan of my repos needs well under 1 GB, but rumdl's MD060
# copies a whole table for each of its rows (0.4.5, 2026-12-31): one table of 10,753 rows would take
# about 21 GB.
SCAN_MEMORY = 4 * 1024**3
# What pre-commit counts as Markdown, so what the hook is given: its `markdown` type is these two
# extensions in any case (identify 2.6.20, 2027-01-01). rumdl alone also reads .mdx, .qmd and .Rmd.
HOOK_EXTENSIONS = (".md", ".markdown")
# Bytes of file paths given to one rumdl run. Linux allows about 2 MB of arguments and macOS 1 MB;
# this leaves room for the environment, which counts toward the same limit.
ARGUMENT_BYTES = 256 * 1024


def rumdl(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([RUMDL, *args], input=stdin, capture_output=True, text=True)


# ---------------------------------------------------------------------------------------------
# TOML: the stdlib reads it but does not write it.
# ---------------------------------------------------------------------------------------------


def toml_value(value: object) -> str:
    """One value as TOML. Raises TypeError for a type no rumdl setting uses."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        # Every escape JSON writes is one a TOML basic string accepts.
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(key)} = {toml_value(item)}" for key, item in value.items()) + "}"
    raise TypeError(f"no TOML for {type(value).__name__}")


def toml_table(name: str, values: dict) -> list[str]:
    return [f"[{name}]", *(f"{key} = {toml_value(value)}" for key, value in values.items() if value is not None)]


def config_for(codes: list[str], overrides: dict[str, dict]) -> str:
    """markdown.toml with only `codes` on, and each rule's settings replaced by its overrides."""
    base = tomllib.loads(CONFIG.read_text())
    lines = toml_table("global", {**base["global"], "enable": codes})
    lines += ["", *toml_table("code-block-tools", base.get("code-block-tools", {}))]
    for code in codes:
        settings = {**base.get(code, {}), **overrides.get(code, {})}
        if settings:
            lines += ["", *toml_table(code, settings)]
    return "\n".join(lines) + "\n"


class config_file:
    """A context manager: the path of a temporary rumdl config, deleted on exit."""

    def __init__(self, codes: list[str], overrides: dict[str, dict]):
        self.text = config_for(codes, overrides)

    def __enter__(self) -> str:
        handle = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False)
        handle.write(self.text)
        handle.close()
        self.path = handle.name
        return self.path

    def __exit__(self, *_: object) -> None:
        os.unlink(self.path)


# ---------------------------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------------------------

def replace(path: Path, text: str) -> None:
    """Give `path` this text, all of it or none: written beside it and renamed, so a crash mid-write
    cannot leave half a file."""
    scratch = path.with_name(path.name + ".tmp")
    scratch.write_text(text)
    scratch.replace(path)


def read_decisions() -> dict[str, dict]:
    return tomllib.loads(DECISIONS.read_text()) if DECISIONS.exists() else {}


def write_decisions(decisions: dict[str, dict]) -> None:
    lines = [DECISIONS_HEADER.rstrip("\n")]
    for code in sorted(decisions):
        lines += ["", *toml_table(code, decisions[code])]
    text = "\n".join(lines) + "\n"
    tomllib.loads(text)  # Never replace a readable file with one that is not.
    replace(DECISIONS, text)


def decide(code: str, decision: str | None, reason: str) -> None:
    """Record one rule's decision ("on", "off" or "later"), or forget it when `decision` is None."""
    decisions = read_decisions()
    if decision is None:
        decisions.pop(code, None)
    else:
        decisions[code] = {"decision": decision, "reason": reason.strip()}
    write_decisions(decisions)


# ---------------------------------------------------------------------------------------------
# What rumdl says about its own rules
# ---------------------------------------------------------------------------------------------

# The language is empty for an info string that does not start with a word, such as `{r}`. It has to
# match all the same: a fence missed here makes its closing line look like the next one's opening.
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*([\w+-]*)[^`]*$")


def closes(line: str, fence: str) -> bool:
    """Whether `line` ends the code block that `fence` opened. One indented four spaces does not: it is
    part of the block, such as a fenced example inside the example."""
    return bool(re.match(rf"^ {{0,3}}{re.escape(fence)}{re.escape(fence[0])}*\s*$", line))


def doc_examples(doc: str) -> list[dict]:
    """The Markdown code blocks in a rule's documentation, each labeled by the heading above it."""
    examples, heading, fence, body = [], "", None, []
    for line in doc.splitlines():
        if fence is None:
            if match := FENCE.match(line):
                fence, language, body = match[1], match[2], []
                keep = language in ("markdown", "md")
            elif line.startswith("#"):
                heading = line.lstrip("# ").strip()
        elif closes(line, fence):
            if keep and body:
                examples.append({"label": heading, "text": "\n".join(body) + "\n"})
            fence = None
        else:
            body.append(line)
    return examples


# Samples for the rules whose documentation has no example that works as pasted: it draws a
# tab as an arrow, fences the example as a shell block, or needs a character a page cannot show.
SAMPLES = {
    "MD010": "* Shopping list\n\t* Fruits\n\t\t* Apples\n\t* Vegetables\n",
    "MD014": '```bash\n$ npm install\n```\n\n```bash\n$ echo "Hello, World!"\n```\n',
    "MD047": "# Title\n\nThe file ends here, with no newline after this line.",
    "MD064": "This sentence has  two spaces in it, and here are   three.\n",
    "MD065": "Some text before the rule.\n***\nSome text after it.\n",
    "MD083": "# CafÃ© menu\n\nThis line has a broken dash â€“ and a broken apostrophe â€™.\n",
    "MD084": "A zero-width space ends this line.\u200b\nTwo in a row\u200b\u200b sit inside this one.\n",
    "MD092": "# Notes\n\n<<<<<<< HEAD\nOur line.\n=======\nTheir line.\n>>>>>>> feature\n",
}


def reported_examples(examples: dict[str, list[dict]]) -> dict[str, set[int]]:
    """For each rule, the indexes of its examples that the rule reports on, in one rumdl run."""
    codes = list(examples)
    with tempfile.TemporaryDirectory() as folder, config_file(codes, {}) as config:
        for code, items in examples.items():
            for index, example in enumerate(items):
                Path(folder, f"{code}-{index}.md").write_text(example["text"])
        found = rumdl("check", "--no-cache", "--config", config, "--output-format", "json-lines", folder)
    # 1 is "found something". Anything else read as "no rule reports anything" would open every
    # page on the wrong example and call every rule quiet.
    if found.returncode not in (0, 1):
        raise RuntimeError(f"rumdl could not run the rules' examples: {found.stderr.strip()[-400:]}")
    reported: dict[str, set[int]] = {code: set() for code in codes}
    for line in found.stdout.splitlines():
        hit = json.loads(line)
        code, index = Path(hit["file"]).stem.split("-")
        if hit["rule"] == code:
            reported[code].add(int(index))
    return reported


def start_example(examples: list[dict], reported: set[int]) -> int:
    """Index of the example to open with: one the rule reports on, and that the docs call wrong if any is."""
    wrong = [
        index
        for index, example in enumerate(examples)
        if re.search(r"incorrect|flagged|❌|⚠|sample", example["label"], re.I) and "not flagged" not in example["label"].lower()
    ]
    return next((i for i in wrong if i in reported), min(reported, default=wrong[0] if wrong else 0))


def default_rules() -> set[str]:
    """The rules rumdl runs with no config at all. The rest are opt-in."""
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "empty.md").write_text("")
        result = rumdl("check", "--no-config", "--no-cache", "--verbose", folder)
    found = set(re.findall(r"^\s+- (MD\d+) \(", result.stdout + result.stderr, re.M))
    if not found:
        # Every page would say "opt-in in rumdl", which is wrong for most rules.
        raise RuntimeError("`rumdl check --verbose` no longer lists its enabled rules as `- MD001 (…)`")
    return found


def first_paragraph(doc: str, heading: str) -> str:
    """The first paragraph under a heading of a rule's documentation, or "" without that heading."""
    match = re.search(rf"^## {heading}\n+((?:.+\n?)+)", doc, re.M)
    return " ".join(match[1].split()) if match else ""


def choices(setting: dict) -> list | None:
    """The values a setting's schema lists, without the snake_case spellings of kebab-case ones."""
    found = setting.get("enum") or next((part["enum"] for part in setting.get("anyOf", []) if "enum" in part), None)
    if not found:
        return None
    return [value for value in found if not (isinstance(value, str) and "_" in value and value.replace("_", "-") in found)]


def rule_settings(code: str, config: dict, schema: dict) -> list[dict]:
    """Every setting of a rule: the ones markdown.toml writes down, then the ones unset by default."""
    described = {
        key: setting
        for key, setting in schema.get(code, {}).get("properties", {}).items()
        if key not in ("enabled", "severity") and not ("_" in key and key.replace("_", "-") in schema[code]["properties"])
    }
    current = config.get(code, {})
    settings = []
    for key in [*current, *(key for key in described if key not in current)]:
        setting = described.get(key, {})
        settings.append(
            {
                "key": key,
                "value": current.get(key),
                "default": setting.get("default"),
                "description": setting.get("description", ""),
                "choices": choices(setting),
            }
        )
    return settings


def listed_fixes() -> dict[str, str]:
    """How much of each rule the hook can fix, from the section of markdown.toml that lists it."""
    titles = {
        "THE FORMATTER FIXES THESE": "fixes",
        "THE FORMATTER FIXES SOME OF THESE": "fixes-some",
        "ONLY THE LINTER CATCHES THESE": "reports",
    }
    section, listed = None, {}
    for line in CONFIG.read_text().split("\n]", 1)[0].splitlines():
        section = titles.get(line.strip("# "), section)
        if match := re.match(r'\s*(?:# )?"(MD\d+)",', line):
            listed[match[1]] = section
    return listed


def node_catalog() -> dict:
    """What the JavaScript tools ship, or `{"error": …}` when they are not installed."""
    if problem := node_missing():
        return {"error": problem}
    result = subprocess.run(["node", str(HERE / "compare.mjs"), "--catalog"], capture_output=True, text=True)
    if result.returncode:
        return {"error": last_line(result.stderr)}
    return json.loads(result.stdout)


def node_missing() -> str | None:
    """Why compare.mjs cannot run, or None when it can."""
    if not shutil.which("node"):
        return "node is not installed."
    if not (HERE / "node_modules").exists():
        return "Not installed. Run `bun install` in review/."
    return None


def last_line(stderr: str) -> str:
    """The line of a failed command's output that names the error, which Node prints last."""
    return (stderr.strip().splitlines() or ["it failed and said nothing"])[-1]


def load_state() -> dict:
    """Every rule with its documentation, samples and settings, and what the other tools ship."""
    config = tomllib.loads(CONFIG.read_text())
    schema = json.loads(rumdl("schema", "print").stdout)["$defs"]
    fixes = listed_fixes()
    described = json.loads(rumdl("rule", "-o", "json", "--explain").stdout)
    examples = {
        rule["code"]: [
            *([{"label": "Sample", "text": SAMPLES[rule["code"]]}] if rule["code"] in SAMPLES else []),
            *doc_examples(rule["explanation"]),
        ]
        for rule in described
    }
    reported = reported_examples(examples)
    by_default = default_rules()
    rules = []
    for rule in described:
        code, doc = rule["code"], rule["explanation"]
        rules.append(
            {
                "code": code,
                "name": rule["name"],
                "aliases": rule["aliases"],
                "summary": rule["summary"],
                "what": first_paragraph(doc, "What this rule does"),
                "category": rule["category"],
                "url": rule["url"],
                "fix": fixes.get(code, "reports"),
                "rumdlDefault": code in by_default,
                "docText": doc,
                "examples": examples[code],
                "startExample": start_example(examples[code], reported[code]),
                "quiet": not reported[code],
                "settings": rule_settings(code, config, schema),
            }
        )
    catalog = node_catalog()
    try:
        import mdformat

        catalog.setdefault("versions", {})["mdformat"] = mdformat.__version__
    except ImportError:
        pass
    return {
        "rules": rules,
        "catalog": catalog,
        "rumdl": rumdl("--version").stdout.strip(),
    }


# ---------------------------------------------------------------------------------------------
# One rule on one text
# ---------------------------------------------------------------------------------------------


def diff_rows(before: str, after: str) -> list[dict]:
    """A line diff, each row with `op` ("same", "del" or "add"), `text` without its newline, and
    `noeol` when the line ends the text without a newline."""
    old, new = before.splitlines(keepends=True), after.splitlines(keepends=True)

    def rows(op: str, lines: list[str]) -> list[dict]:
        return [{"op": op, "text": line.rstrip("\n"), "noeol": not line.endswith("\n")} for line in lines]

    found = []
    for tag, a1, a2, b1, b2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        found += rows("same", old[a1:a2]) if tag == "equal" else rows("del", old[a1:a2]) + rows("add", new[b1:b2])
    return found


def config_warnings(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith(("[config", "Config error"))]


def run_rule(code: str, settings: dict, text: str) -> dict:
    """What the hook would do to `text` with only this rule on: `rumdl check --fix`, as the hook runs it."""
    with config_file([code], {code: settings}) as config:
        base = ["check", "--no-cache", "--config", config, "--stdin", "--stdin-filename", "sample.md"]
        found = rumdl(*base, "--output-format", "json", stdin=text)
        if found.returncode not in (0, 1):
            return {"error": found.stderr.strip() or found.stdout.strip()}
        fixed = rumdl(*base, "--fix", stdin=text).stdout
        left = rumdl(*base, "--output-format", "json", stdin=fixed)

    def warnings(result: subprocess.CompletedProcess[str]) -> list[dict]:
        return [
            {"line": hit["line"], "column": hit["column"], "message": hit["message"], "fixable": hit["fixable"]}
            for hit in json.loads(result.stdout or "[]")
        ]

    return {
        "warnings": warnings(found),
        "left": warnings(left),
        "fixed": fixed,
        "diff": diff_rows(text, fixed),
        "configWarnings": config_warnings(found.stderr),
    }


# ---------------------------------------------------------------------------------------------
# The other tools on the same text
# ---------------------------------------------------------------------------------------------

def compare(text: str) -> dict:
    """What Prettier, mdformat, markdownlint and remark-lint do with `text`, each with its defaults."""
    result: dict = {}
    if problem := node_missing():
        result["nodeError"] = problem
    else:
        node = subprocess.run(
            ["node", str(HERE / "compare.mjs")], input=json.dumps({"text": text}), capture_output=True, text=True
        )
        if node.returncode:
            result["nodeError"] = last_line(node.stderr)
        else:
            result = json.loads(node.stdout)
    try:
        import mdformat

        result["mdformat"] = {"output": mdformat.text(text, extensions={"gfm", "frontmatter"})}
    except ImportError:
        result["mdformat"] = {"error": "Not installed. Start this with `uv run --group review`."}
    except Exception as error:  # noqa: BLE001 - a formatter that fails on a sample is a result to show, not a crash
        result["mdformat"] = {"error": str(error)}
    for tool in ("prettier", "mdformat"):
        if "output" in result.get(tool, {}):
            result[tool]["diff"] = diff_rows(text, result[tool]["output"])
    return result


# ---------------------------------------------------------------------------------------------
# The rules on real Markdown
# ---------------------------------------------------------------------------------------------


def find_repos(paths: list[Path]) -> tuple[dict[str, Path], int]:
    """The git clones at or below `paths`, by display name, and how many linked worktrees were skipped.

    A linked worktree is another branch of a clone already counted, so scanning it would count
    the same files twice. A fork is left out too, unless it is one of `paths` itself: its Markdown is
    other people's, and would weigh in on which rules suit mine.
    """
    paths = [path.expanduser().resolve() for path in paths]
    if not paths:
        return {}, 0
    parent = Path(os.path.commonpath(paths))
    if len(paths) == 1 and (paths[0] / ".git").exists():
        parent = parent.parent
    repos, skipped, forks = {}, 0, 0

    def is_fork(folder: Path) -> bool:
        remotes = subprocess.run(["git", "-C", str(folder), "remote"], capture_output=True, text=True).stdout
        return "upstream" in remotes.split()

    def walk(folder: Path, depth: int) -> None:
        nonlocal skipped, forks
        git = folder / ".git"
        if git.is_dir() and folder not in paths and is_fork(folder):
            forks += 1
            print(f"Left out {folder}: a fork. Name it on the command line to scan it.", file=sys.stderr, flush=True)
        elif git.is_dir():
            repos[str(folder.relative_to(parent))] = folder
        elif git.is_file():
            skipped += 1
        elif depth < REPO_SEARCH_DEPTH:
            try:
                children = sorted(folder.iterdir())
            except OSError as error:
                print(f"Left out {folder}: {error.strerror}.", file=sys.stderr, flush=True)
                return
            for child in children:
                if child.is_dir() and not child.name.startswith("."):
                    walk(child, depth + 1)

    for path in paths:
        found = len(repos) + skipped + forks
        walk(path, 0)
        if len(repos) + skipped + forks == found:
            # Not a clone and none below it: still Markdown someone asked about. Not when a fork or
            # a worktree was found there: scanning the folder would count what was just left out.
            repos[str(path.relative_to(parent)) if path != parent else path.name] = path
    return repos, skipped


def hook_files(root: Path) -> list[str] | None:
    """The files below `root` that the hook would be given: tracked by git, and Markdown to pre-commit.

    None when `root` is in no git clone. A scan of the folder itself would also count untracked
    files, submodules and the other extensions rumdl reads, none of which the hook ever sees.
    """
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True)
    if listed.returncode:
        return None
    paths = (os.path.join(root, name) for name in listed.stdout.split("\0") if name.lower().endswith(HOOK_EXTENSIONS))
    # Not a symlink, which pre-commit does not count as Markdown, nor a file deleted but not yet
    # committed, which rumdl would stop on.
    return [path for path in paths if os.path.isfile(path) and not os.path.islink(path)]


def batches(targets: list[str]) -> list[list[str]]:
    """`targets` in order, split so that each part fits on one command line."""
    parts: list[list[str]] = [[]]
    size = 0
    for target in targets:
        if parts[-1] and size + len(target.encode()) + 1 > ARGUMENT_BYTES:
            parts.append([])
            size = 0
        parts[-1].append(target)
        size += len(target.encode()) + 1
    return parts


def scan(repos: dict[str, Path], codes: list[str], overrides: dict[str, dict]) -> dict[str, dict]:
    """For each rule, per repo: hits, files hit and fixable hits, with a few sample hits.

    Only the files the hook would be given are read (`hook_files`), or every Markdown file rumdl
    finds in a folder that is no git clone. Raises ScanFailed if rumdl did not finish, because the
    hits read until then look like a count.
    """
    if not repos:
        return {}
    by_length = sorted(repos.items(), key=lambda item: -len(str(item[1])))
    rules: dict[str, dict] = {code: {"repos": {}, "samples": []} for code in codes}
    files: dict[tuple[str, str], set[str]] = {}
    targets: list[str] = []
    for root in repos.values():
        tracked = hook_files(root)
        targets += [str(root)] if tracked is None else tracked
    # Without prlimit, which only Linux has, the scan still runs, with no cap.
    capped = ["prlimit", f"--data={SCAN_MEMORY}", "--"] if shutil.which("prlimit") else []
    with config_file(codes, overrides) as config:
        for batch in batches(targets) if targets else []:
            with tempfile.TemporaryFile("w+") as errors:
                process = subprocess.Popen(
                    # Full paths, because rumdl otherwise names a file below its working folder by a
                    # relative path, which would match no repo.
                    [*capped, RUMDL, "check", "--no-cache", "--show-full-path", "--config", config]
                    + ["--output-format", "json-lines", "--", *batch],
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    text=True,
                )
                assert process.stdout is not None
                for line in process.stdout:
                    hit = json.loads(line)
                    name, root = next(((name, root) for name, root in by_length if hit["file"].startswith(f"{root}/")), (None, None))
                    if name is None or hit["rule"] not in rules:
                        continue
                    rule = rules[hit["rule"]]
                    counts = rule["repos"].setdefault(name, {"hits": 0, "files": 0, "fixable": 0, "kept": 0})
                    counts["hits"] += 1
                    counts["fixable"] += bool(hit.get("fixable"))
                    files.setdefault((hit["rule"], name), set()).add(hit["file"])
                    if counts["kept"] < SAMPLES_PER_REPO:
                        counts["kept"] += 1
                        rule["samples"].append(
                            {
                                "repo": name,
                                "file": hit["file"][len(str(root)) + 1 :],
                                "line": hit["line"],
                                "message": hit["message"],
                                "fixable": bool(hit.get("fixable")),
                            }
                        )
                # 1 is "found something".
                if process.wait() not in (0, 1):
                    errors.seek(0)
                    raise ScanFailed(f"rumdl did not finish (exit code {process.returncode}): {errors.read().strip()[-400:]}")
    for (code, name), hit_files in files.items():
        rules[code]["repos"][name]["files"] = len(hit_files)
    for rule in rules.values():
        # rumdl reads files in parallel, so its hits arrive in a different order each run.
        rule["samples"].sort(key=lambda sample: (sample["repo"], sample["file"], sample["line"]))
        for sample in rule["samples"]:
            sample["text"] = source_line(repos[sample["repo"]] / sample["file"], sample["line"])
    return rules


def source_line(path: Path, number: int) -> str:
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return ""
    return lines[number - 1] if 0 < number <= len(lines) else ""


class ScanFailed(ValueError):
    """rumdl ended before it had read every file, so its hits are not the whole count."""
