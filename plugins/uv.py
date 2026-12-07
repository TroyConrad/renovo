"""uv-managed tools (`uv tool install`)."""
import re
import shutil

from renovo import Item, out, parallel, run, up_to_date

ORDER = 30
TOPGRADE_STEPS = ["uv"]


def check(ctx):
    if not shutil.which("uv"):
        return []
    outdated, listing = parallel(lambda: out(["uv", "tool", "list", "--outdated"]),
                                 lambda: out(["uv", "tool", "list"]) if ctx.list_all else "")
    items = [Item(name, cur, new, "update", undo={"argv": ["uv", "tool", "install", "--force", f"{name}=={cur}"]},
                  apply=lambda n=name: run(["uv", "tool", "upgrade", n], check=True))
             for name, cur, new in re.findall(r"^(\S+) v(\S+) \[latest: v?([^\]]+)\]", outdated, re.MULTILINE)]
    return items + up_to_date(items, re.findall(r"^(\S+) v(\S+)$", listing, re.MULTILINE))
