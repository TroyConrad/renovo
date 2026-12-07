"""AWS Session Manager plugin (pkg install in /usr/local/bin), latest from its GitHub releases."""
from pathlib import Path

from renovo import cli_version, github_latest, parallel, version_item

ORDER = 40
PATH = Path("/usr/local/bin/session-manager-plugin")


def check(ctx):
    if not PATH.exists():
        return []
    cur, latest = parallel(lambda: cli_version(PATH), lambda: github_latest("aws/session-manager-plugin"))
    return [version_item("session-manager-plugin", cur, latest, note="install the pkg from AWS docs; no apply")]
