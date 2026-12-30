"""How a repo gets these rules without a copy of them.

pre-commit runs a hook from inside the repo being checked, where the rules file does not exist.
Each command here points a formatter at the copy installed beside this module.
"""

import subprocess
import sys
from pathlib import Path


def markdown() -> None:
    """Fix the files named on the command line, and exit nonzero if any problem is left."""
    config = Path(__file__).with_name("markdown.toml")
    # `check --fix`, not `fmt`: `fmt` exits 0 with problems left, so a dead link would pass.
    # No cache, because it is a folder left in the repo being checked.
    command = ["rumdl", "check", "--fix", "--no-cache", "--config", str(config)]
    sys.exit(subprocess.call([*command, *sys.argv[1:]]))
