"""Apps updated by the `updater` CLI (github.com/lu-zhengda/updater), one row per app it reports outdated.

A FALLBACK source: its rows only fill in for apps the other plugins can't version (status unknown) or don't list.
Homebrew formulas and casks are left to the brew plugin. Undo uses `updater rollback`, which needs updater's backups on
(`max_backups` > 0 in ~/.config/updater/config.yaml).
"""
import json
import re
import shutil

from renovo import HOME, Skip, apps, clean_name, out, run, version_item

ORDER = 65
SLOW = True
FALLBACK = True
CONFIG = HOME / ".config/updater/config.yaml"


def backups_on():
    m = re.search(r"^max_backups:\s*(\d+)", CONFIG.read_text(), re.MULTILINE) if CONFIG.exists() else None
    return bool(m and int(m.group(1)) > 0)


def update(bundle_id):
    p = run(["updater", "update", "--bundle-id", bundle_id], stream=True)
    stdout = p.stdout or ""
    if p.returncode:  # cobra appends usage text: report only updater's own Error line
        m = re.search(r"^Error: (.+)$", f"{p.stderr or ''}\n{stdout}", re.MULTILINE)
        msg = m.group(1) if m else (p.stderr or stdout).strip()[-300:]
        raise (Skip if "opened app for manual update" in msg else RuntimeError)(f"updater: {msg}")
    if m := re.search(r"Skipping .+? \((.+?)\)", stdout):
        raise Skip(f"updater: {m.group(1)}")
    if re.search(r" is up to date\.", stdout):
        raise Skip("updater: already up to date")


def check(ctx):
    if not shutil.which("updater"):
        return []
    rollback = backups_on()
    installed = {a.bundle_id: a for a in apps() if a.bundle_id}
    rows = []
    for r in json.loads(out(["updater", "outdated", "--json"]) or "[]"):
        if r.get("source") in ("formula", "brew"):  # the brew plugin lists every outdated formula and cask
            continue
        # The installed bundle, when there is one, so the row matches the other plugins' rows for the same app.
        app = installed.get(r["bundle_id"])
        # Unmatched (installed where apps() doesn't look): updater's name, which skip_apps can still match.
        title, bundle = (app.title, app.name) if app else (clean_name(r["name"]),) * 2
        it = version_item(title, r["current_version"], r["latest_version"],
                          note=f"via updater ({r['source']})", apply=lambda bid=r["bundle_id"]: update(bid),
                          undo={"argv": ["updater", "rollback", r["name"]]} if rollback else None)
        if it.status == "update":  # an incomparable row would only shadow the owner's own
            it.app = bundle
            rows.append(it)
    return rows
