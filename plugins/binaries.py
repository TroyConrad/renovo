"""Standalone CLI binaries described by [[binary]] entries in config.toml."""
import os
import re
import shlex

from renovo import HOME, bare, github_latest, http_text, run, version_item

ORDER = 40


def check(ctx):
    items = []
    for b in ctx.cfg.get("binary", []):
        path = b["path"].replace("~", str(HOME), 1)
        if not os.path.exists(path):
            continue
        p = run(b["version_cmd"], shell=True)
        m = re.search(b["version_regex"], p.stdout + p.stderr)
        cur, latest, note = m and m.group(1), None, ""
        try:
            if b.get("github"):
                latest = github_latest(b["github"])
            elif b.get("latest_url"):
                latest = bare(http_text(b["latest_url"]))
        except Exception as e:
            note = f"latest lookup failed: {e}"
        tmpl, qpath = b.get("install"), shlex.quote(path)
        install = tmpl and (lambda v, t=tmpl, p=qpath: t.format(version=v, path=p))
        it = version_item(b["name"], cur, latest, note=note, install=install)
        if it.status == "unknown":
            it.note = note or ("no version from version_cmd" if not cur else "version only; no upstream source")
        elif it.status == "update" and not tmpl:
            it.note = "no install command in config; update manually"
        items.append(it)
    return items
