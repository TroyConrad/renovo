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


def updates(text):
    """[(label, title, version, action)] from `softwareupdate -l` output. Each Title line is "Key: value, " pairs, the
    last with a trailing comma (e.g. "Action: restart, "); a title may itself hold a comma."""
    found = []
    for label, line in re.findall(r"^\* Label: (.+)\n\s+(Title: .+)$", text, re.MULTILINE):
        f = {k: v.strip() for k, v in re.findall(r"(?:^|, )(\w+): (.*?)(?=, \w+: |,?\s*$)", line)}
        found.append((label.strip(), *(f.get(k, "") for k in ("Title", "Version", "Action"))))
    return found


def check(ctx):
    cur = out(["sw_vers", "-productVersion"])
    p = run(["softwareupdate", "-l"])
    items = [Item("macOS", cur, cur)] if ctx.list_all else []
    for label, title, ver, action in updates(p.stdout + p.stderr):
        restart = action == "restart"
        # Safari, Command Line Tools and the like carry their own versions: only macOS itself compares with sw_vers.
        is_os = title.startswith("macOS") or label.startswith("macOS")
        installed = cur if is_os else ""
        if is_os and ver.split(".")[0] != cur.split(".")[0]:
            items.append(Item(label, installed, ver, "update", f"{title}: major upgrade, install from System Settings"))
            continue
        argv = ["sudo", "softwareupdate", "-i", label, "--agree-to-license", *(["-R"] if restart else [])]
        items.append(Item(label, installed, ver, "update", f"{title}{' (restart)' if restart else ''}",
                          apply=lambda argv=argv: run(argv, check=True, stream=True)))
    return items
