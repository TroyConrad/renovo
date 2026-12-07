"""Teleport tsh/tctl, pinned to the installed major (client must match the cluster).

The GitHub repo lags enterprise builds, so versions are discovered by probing the CDN
for the combined teleport-<ver>.pkg, which installs tsh.app, tctl.app and the /usr/local/bin CLIs.
"""
from renovo import app_item, find_app, http_head, install_app, once, parallel, vtuple

APPS = ["tsh", "tctl"]
SLOW = True
CDN = "https://cdn.teleport.dev/teleport-{}.pkg"


def exists(ver):
    r = http_head(CDN.format(ver))
    if r.status_code in (403, 404):
        return False
    r.raise_for_status()
    return True


def newest_in_major(cur):
    major, minor, patch = (vtuple(cur) + (0, 0))[:3]
    while True:
        patch_up, minor_up = f"{major}.{minor}.{patch + 1}", f"{major}.{minor + 1}.0"
        next_patch, next_minor = parallel(lambda v=patch_up: exists(v), lambda v=minor_up: exists(v))
        if next_patch:
            patch += 1
        elif next_minor:
            minor, patch = minor + 1, 0
        else:
            return f"{major}.{minor}.{patch}"


def newest_major(cur):
    start = major = vtuple(cur)[0]
    while exists(f"{major + 1}.0.0"):
        major += 1
    return major if major > start else None


def check(ctx):
    found = [a for a in map(find_app, APPS) if a]
    if not found:
        return []
    cur = found[0].short
    latest, major = parallel(lambda: newest_in_major(cur), lambda: newest_major(cur))
    note = f"{vtuple(cur)[0]}.x only"
    if major:
        note += f"; Teleport {major} exists, upgrade with the cluster"
    # One pkg updates both apps: share a single cached install between their items.
    install = once(lambda: install_app(found[0], CDN.format(latest), None, key="teleport"))
    return [app_item(app, ctx, latest, CDN.format(latest), note=note, apply=install) for app in found]
