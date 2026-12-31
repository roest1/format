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
   further down the file.
3. See what it would change, without changing anything:

   ```bash
   uv run rumdl check --diff --no-cache --config roest_format/markdown.toml ~/path/to/a/repo
   ```

4. Merge it, then tag the commit. A repo gets the rule when it moves to that tag.

Every rule and setting rumdl has is written in that file, and
[`check_rules.py`](tests/check_rules.py) fails if one is missing.
