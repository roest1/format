# format

My formatting rules, in one place, as [pre-commit](https://pre-commit.com) hooks any repo can
use. The formatting itself is done by existing tools; this repo only holds the opinions.

| Hook | Tool | Rules |
| --- | --- | --- |
| `markdown` | [rumdl](https://github.com/rvben/rumdl) | [`markdown.toml`](roest_format/markdown.toml) |

## Use it in a repo

Add `.pre-commit-config.yaml`, with the newest tag as `rev`:

```yaml
repos:
  - repo: https://github.com/roest1/format
    rev: v0.1.0
    hooks:
      - id: markdown
```

Then run `uvx pre-commit install` once in each clone. In CI, run
`uvx pre-commit run --all-files`, because a local hook can be skipped.

`uvx pre-commit autoupdate` moves a repo to the newest tag. Until then its rules do not change.

## Turn on a rule

1. Read what it does, with examples and its settings:

   ```bash
   uv run rumdl rule MD022 --explain
   ```

2. Uncomment its line in [`markdown.toml`](roest_format/markdown.toml), and check its settings
   further down the file. Record the decision in [`decisions.toml`](decisions.toml), with why.
   [Going through the rules in Neovim](#decide-on-every-rule) does both.
3. See what it would change, without changing anything:

   ```bash
   uv run rumdl check --diff --no-cache --config roest_format/markdown.toml ~/path/to/a/repo
   ```

4. Merge it, then tag the commit. A repo gets the rule when it moves to that tag.

Every rule and setting rumdl has is written in that file, and
[`check_rules.py`](tests/check_rules.py) fails if one is missing, or if a rule is on or off there and
`decisions.toml` says otherwise.

## Decide on every rule

[`review/nvim.py`](review/nvim.py) writes one Markdown file per rule and opens them in Neovim.
A rule's file shows what the hook does to a sample with only that rule on, what the rule reports
in the repos you name, and what Prettier, mdformat, markdownlint and remark-lint make of the same
sample.

```bash
(cd review && bun install)
uv run --group review python review/nvim.py ~/path/to/repos
```

It needs Neovim, Node and Python 3.11 or later.

Each file has an `on` box and an `off` box. Enter on a box ticks it and saves, and a save applies
the file: a rule ticked on is uncommented in [`markdown.toml`](roest_format/markdown.toml), a
setting changed in the file is written there, and the decision goes to
[`decisions.toml`](decisions.toml) with the reason typed after `Why:`. The first file lists every
rule, how far along you are, and the keys.

A rule's count covers what the hook would be given in those repos: the `.md` and `.markdown` files
git tracks. Untracked files, submodules and the other extensions rumdl reads, such as `.mdx`, are
left out. So is a fork, meaning a clone with an `upstream` remote, because its Markdown is other
people's. To include one, name its own path as well: `~/path/to/repos ~/path/to/repos/fork`.

The files quote lines from the repos scanned, so they are written to
`~/.cache/roest-format/review`, not into this repo. Afterwards, run
`uv run python tests/check_rules.py`.
