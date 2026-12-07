"""Apps updated by the `updater` CLI (github.com/lu-zhengda/updater), one row per app it reports outdated.

A FALLBACK source: its rows only fill in for apps the other plugins can't version (status unknown) or don't list.
Homebrew formulas are left to the brew plugin. Undo uses `updater rollback`, which needs updater's backups on
(`max_backups` > 0 in ~/.config/updater/config.yaml).
"""
import json
import re
import shutil

from renovo import HOME, Skip, out, run, version_item

ORDER = 65
SLOW = True
FALLBACK = True
CONFIG = HOME / ".config/updater/config.yaml"


def backups_on():
    m = re.search(r"^max_backups:\s*(\d+)", CONFIG.read_text(), re.MULTILINE) if CONFIG.exists() else None
    return bool(m and int(m.group(1)) > 0)


def update(bundle_id):
    stdout = run(["updater", "update", "--bundle-id", bundle_id], check=True).stdout or ""
    if m := re.search(r"Skipping .+? \((.+?)\)", stdout):
        raise Skip(f"updater: {m.group(1)}")
    if re.search(r" is up to date\.", stdout):
        raise Skip("updater: already up to date")


def check(ctx):
    if not shutil.which("updater"):
        return []
    rollback = backups_on()
    rows = []
    for r in json.loads(out(["updater", "outdated", "--json"]) or "[]"):
        if r.get("source") == "formula":
            continue
        it = version_item(r["name"], r["current_version"], r["latest_version"], note=f"via updater ({r['source']})",
                          apply=lambda bid=r["bundle_id"]: update(bid),
                          undo={"argv": ["updater", "rollback", r["name"]]} if rollback else None)
        if it.status == "update":  # an incomparable row would only shadow the owner's own
            it.app = r["name"]
            rows.append(it)
    return rows
