"""Iru (formerly Kandji) MDM library items. Needs root: run as `sudo renovo`.

baseline() offers Kandji as an update channel for each installed app the library has, so app rows can update
through it when no newer direct download exists.
"""
import os
import re
import shutil

from rich.text import Text

from renovo import Item, apps, config, once, run

ORDER = 60


def parse(stdout, overrides, app_names):
    """(app name -> library item name, number of library items) from `kandji library --list` output."""
    lines = [Text.from_ansi(ln).plain.strip() for ln in stdout.splitlines()]
    lines = [ln for ln in lines if ln and ln != "Available Items"]
    matched = {a: i for a, i in overrides.items() if i in lines}
    # The item must be the app's name, ignoring case and a trailing "(Mac)" or version, optionally followed by
    # " for ..." ("Claude for Desktop"). Any word match would tie short names like "Code" or "Docker" to unrelated
    # items ("Visual Studio Code Insiders"), which apply would then install. Other names go in kandji_apps.
    cores = [(core(ln), ln) for ln in lines]
    for name in app_names:
        if name in matched:
            continue
        n = core(name)
        hit = next((ln for c, ln in cores if c == n or c.startswith(n + " for ")), None)
        if hit:
            matched[name] = hit
    return matched, len(lines)


def core(name):
    """name lowercased, without a trailing parenthesised note or version number."""
    name = re.sub(r"\s*\([^)]*\)$", "", name.strip())
    return re.sub(r"\s+v?\d+(?:\.\d+)*$", "", name).casefold()


@once
def library():
    """parse() of the library list (listed once per run), or None when kandji is missing or we aren't root."""
    if not shutil.which("kandji") or os.geteuid() != 0:
        return None
    stdout = run(["sudo", "kandji", "library", "--list"], check=True).stdout
    return parse(stdout, config().get("kandji_apps", {}), [a.name for a in apps()])


def baseline(ctx):
    matched, _ = library() or ({}, 0)
    return {app: ("Kandji", lambda item=item: run(["sudo", "kandji", "library", "--item", item, "-F"], check=True, stream=True))
            for app, item in matched.items()}


def check(ctx):
    if not shutil.which("kandji"):
        return []
    if os.geteuid() != 0:
        return [Item("library", status="unknown", note="run `sudo renovo` to include")]
    matched, total = library()
    return [Item("library", status="managed", note=f"{total} items, {len(matched)} match installed apps")]
