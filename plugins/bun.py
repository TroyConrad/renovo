"""Bun, installed by its own installer into ~/.bun."""
from renovo import (
    HOME,
    cli_version,
    github_latest,
    github_token,
    parallel,
    run,
    version_item,
)

ORDER = 30
TOPGRADE_STEPS = ["bun"]
BUN = HOME / ".bun/bin/bun"


def upgrade():
    # bun upgrade queries the GitHub API itself; unauthenticated it shares the 60/hour limit and fails with HTTPForbidden.
    run([BUN, "upgrade"], check=True, env={"GITHUB_TOKEN": t} if (t := github_token()) else None)


def check(ctx):
    if not BUN.exists():
        return []
    cur, latest = parallel(lambda: cli_version(BUN), lambda: github_latest("oven-sh/bun"))
    return [version_item("bun", cur, latest, apply=upgrade,
                         undo={"shell": f"curl -fsSL https://bun.sh/install | bash -s bun-v{cur}"})]
