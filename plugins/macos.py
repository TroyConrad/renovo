"""macOS system updates via softwareupdate. Opt-in (`apply --os`); may restart."""
import re

from renovo import Item, apps, out, run

ORDER = 90
OPT_IN = True
SLOW = True
TOPGRADE_STEPS = ["system"]


def claims(ctx):
    """Apple's own apps update with macOS (or the App Store)."""
    return {a.name for a in apps() if a.bundle_id.startswith("com.apple.")}


def check(ctx):
    cur = out(["sw_vers", "-productVersion"])
    p = run(["softwareupdate", "-l"])
    items = [Item("macOS", cur, cur)] if ctx.list_all else []
    for label, title, ver, action in re.findall(
            r"\* Label: (.+)\n\s+Title: ([^,]+), Version: ([^,]+),.*?(?:Action: (\w+))?\n", p.stdout + p.stderr):
        label, ver, restart = label.strip(), ver.strip(), action == "restart"
        if ver.split(".")[0] != cur.split(".")[0]:
            items.append(Item(label, cur, ver, "update", f"{title}: major upgrade, install from System Settings"))
            continue
        argv = ["sudo", "softwareupdate", "-i", label, "--agree-to-license", *(["-R"] if restart else [])]
        items.append(Item(label, cur, ver, "update", f"{title}{' (restart)' if restart else ''}",
                          apply=lambda argv=argv: run(argv, check=True, stream=True)))
    return items
