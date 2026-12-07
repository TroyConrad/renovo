"""Bun, installed by its own installer into ~/.bun."""
from renovo import HOME, cli_version, github_latest, parallel, run, version_item

ORDER = 30
TOPGRADE_STEPS = ["bun"]
BUN = HOME / ".bun/bin/bun"


def check(ctx):
    if not BUN.exists():
        return []
    cur, latest = parallel(lambda: cli_version(BUN), lambda: github_latest("oven-sh/bun"))
    return [version_item("bun", cur, latest, apply=lambda: run([BUN, "upgrade"], check=True),
                         undo={"shell": f"curl -fsSL https://bun.sh/install | bash -s bun-v{cur}"})]
