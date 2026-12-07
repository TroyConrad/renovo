"""Mac App Store apps via mas."""
import re
import shutil

from renovo import apps, fixed_item, out, run

ORDER = 70
SLOW = True
TOPGRADE_STEPS = ["mas"]
HELPERS = {"mas": (["brew", "install", "mas"], "App Store app updates")}


def claims(ctx):
    return {a.name for a in apps() if a.mas}


def check(ctx):
    mas_apps = [a for a in apps() if a.mas]
    if not shutil.which("mas"):
        return [fixed_item(a, ctx, "unknown", "install mas to check (see above)") for a in mas_apps]
    outdated = {}
    for line in out(["mas", "outdated"]).splitlines():
        if m := re.match(r"(\d+)\s+(.+?)\s+\((\S+) -> (\S+)\)", line.strip()):
            outdated[m.group(2)] = (m.group(1), m.group(4))
    items = []
    for a in mas_apps:
        app_id, latest = outdated.get(a.name, (None, None))
        it = fixed_item(a, ctx, "update" if app_id else "ok", "", latest)
        if app_id:
            it.apply = lambda app_id=app_id: run(["mas", "upgrade", app_id], check=True)
        items.append(it)
    return items
