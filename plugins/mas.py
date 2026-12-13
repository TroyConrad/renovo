"""Mac App Store apps via mas."""
import json
import re
import shutil

from renovo import apps, fixed_item, out, parallel, run

ORDER = 70
SLOW = True
TOPGRADE_STEPS = ["mas"]
WHITESPACE = re.compile(r"\s*")
HELPERS = {"mas": (["brew", "install", "mas"], "App Store app updates")}


def claims(ctx):
    return {a.name for a in apps() if a.mas}


def check(ctx):
    mas_apps = [a for a in apps() if a.mas]
    if not shutil.which("mas"):
        return [fixed_item(a, ctx, "unknown", "install mas to check (see above)") for a in mas_apps]
    listing, ids = parallel(lambda: out(["mas", "outdated"]), store_ids)
    # App Store ID -> latest; the names mas prints are the store's, which often aren't the bundle's
    outdated = dict(re.findall(r"^\s*(\d+)\s+.+?\s+\(\S+ -> (\S+)\)", listing, re.MULTILINE))
    items = []
    for a in mas_apps:
        app_id = ids.get(a.bundle_id) or spotlight_id(a)
        if not app_id:
            items.append(fixed_item(a, ctx, "unknown", "App Store ID not found (Spotlight not indexed?)"))
            continue
        latest = outdated.get(app_id)
        it = fixed_item(a, ctx, "update" if latest else "ok", "", latest)
        if latest:
            it.apply = lambda app_id=app_id: run(["mas", "upgrade", app_id], check=True)
        items.append(it)
    return items


def store_ids():
    """{bundle ID: App Store ID} from `mas list --json` (concatenated objects), or {} when this mas has no --json."""
    text, dec, ids, i = out(["mas", "list", "--json"], env={"MAS_NO_AUTO_INDEX": "1"}), json.JSONDecoder(), {}, 0
    try:
        while (i := WHITESPACE.match(text, i).end()) < len(text):
            o, i = dec.raw_decode(text, i)
            if isinstance(o, dict) and o.get("bundleID") and o.get("adamID"):
                ids[o["bundleID"]] = str(o["adamID"])
    except ValueError:
        pass
    return ids


def spotlight_id(app):
    """The app's App Store ID from Spotlight, or None."""
    v = out(["mdls", "-raw", "-name", "kMDItemAppStoreAdamID", app.path])
    return v if v.isdigit() else None
