"""Atlassian CLI (acli), a standalone binary in ~/bin."""
from renovo import (
    HOME,
    arch,
    cli_version,
    http_json,
    install_binary,
    parallel,
    version_item,
)

ORDER = 40
PATH = HOME / "bin/acli"
TARBALL = "https://acli.atlassian.com/darwin/{v}/acli_{v}_darwin_{arch}.tar.gz"


def install(version):
    """version as Atlassian spells it, with its "-stable" suffix."""
    install_binary(TARBALL.format(v=version, arch=arch()), PATH, member="*/acli")


def undo(data):
    install(data["version"])


def check(ctx):
    if not PATH.exists():
        return []
    cur, latest = parallel(lambda: cli_version(PATH, regex=r"acli version (\S+)") or "",
                           lambda: http_json("https://api.atlassian.com/acli/api/v1/version")["latestVersion"])
    return [version_item("acli", cur.removesuffix("-stable"), latest.removesuffix("-stable"),
                         apply=lambda: install(latest), undo={"version": cur})]
