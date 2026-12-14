"""macOS system updates via softwareupdate. Opt-in (`apply --os`); may restart."""
import re

from renovo import Item, apps, out, run

ORDER = 90
OPT_IN = True
SLOW = True
TOPGRADE_STEPS = ["system"]
CLT_PKG = "com.apple.pkg.CLTools_Executables"


def apple_apps():
    return [a for a in apps() if a.bundle_id.startswith("com.apple.")]


def claims(ctx):
    """Apple's own apps update with macOS (or the App Store)."""
    return {a.name for a in apple_apps()}


def updates(text):
    """[(label, title, version, action)] from `softwareupdate -l` output. Each Title line is "Key: value, " pairs, the
    last with a trailing comma (e.g. "Action: restart, "); a title may itself hold a comma."""
    found = []
    for label, line in re.findall(r"^\* Label: (.+)\n\s+(Title: .+)$", text, re.MULTILINE):
        f = {k: v.strip() for k, v in re.findall(r"(?:^|, )(\w+): (.*?)(?=, \w+: |,?\s*$)", line)}
        found.append((label.strip(), *(f.get(k, "") for k in ("Title", "Version", "Action"))))
    return found


def installed(name):
    """The installed version of a non-OS update (Safari, Command Line Tools), or "" when not found."""
    if name.startswith("Command Line Tools"):
        m = re.search(r"^version: (\S+)", out(["pkgutil", "--pkg-info", CLT_PKG]), re.MULTILINE)
        return m.group(1) if m else ""
    app = next((a for a in apple_apps() if a.title == name), None)
    return app.short if app else ""


def major(version):
    return version.split(".")[0]


def check(ctx):
    cur = out(["sw_vers", "-productVersion"])
    p = run(["softwareupdate", "-l"])
    items = []
    for label, title, ver, action in updates(p.stdout + p.stderr):
        restart = action == "restart"
        # Only macOS itself compares with sw_vers; Safari and the like carry their own versions.
        is_os = title.startswith("macOS") or label.startswith("macOS")
        name = f"macOS {major(ver)}" if is_os else re.sub(r"\s+[\d.]+$", "", title)  # versions only in Current/Latest
        current = cur if is_os else installed(name)
        if is_os and major(ver) != major(cur):
            note = ("restart; " if restart else "") + "install from System Settings"
            items.append(Item(name, current, ver, "update", note))  # no apply: shown as manual
            continue
        it = Item(name, current, ver, "update", "restart" if restart else "", restart=restart)
        # apply clears restart on all but the last restarting update, so one -R restarts after every install
        it.apply = lambda it=it, label=label: run(["sudo", "softwareupdate", "-i", label, "--agree-to-license",
                                                   *(["-R"] if it.restart else [])], check=True, stream=True)
        items.append(it)
    if ctx.list_all and all(i.name != f"macOS {major(cur)}" for i in items):
        items.insert(0, Item(f"macOS {major(cur)}", cur, cur))
    return items
