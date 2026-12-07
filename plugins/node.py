"""nvm default Node (same major) and its global npm packages."""
import json
import shlex
from concurrent.futures import ThreadPoolExecutor

from renovo import HOME, Item, out, run, up_to_date, version_item

ORDER = 20
SLOW = True
TOPGRADE_STEPS = ["node"]
NVM = 'export NVM_DIR="$HOME/.nvm"; . "$NVM_DIR/nvm.sh" >/dev/null; '


def nvm(cmd):
    return out(NVM + cmd, shell=True)


def check(ctx):
    if not (HOME / ".nvm/nvm.sh").exists():
        return []
    with ThreadPoolExecutor(2) as ex:
        npm = ex.submit(nvm, "npm outdated -g --json")  # registry lookup overlaps the nodejs.org one
        ls = ex.submit(nvm, "npm ls -g --depth=0 --json") if ctx.list_all else None
        # One nvm.sh load for both: sourcing it is the slow part.
        cur, latest = (nvm('cur=$(nvm version default); echo "$cur"; nvm version-remote "${cur%%.*}"').splitlines() + ["", ""])[:2]
        outdated = json.loads(npm.result() or "{}")
    major = cur.lstrip("v").split(".")[0]
    items = [version_item(f"node {major}.x (nvm default)", cur, latest,
                          apply=lambda: run(NVM + f"nvm install {latest} --reinstall-packages-from={cur} && nvm alias default {latest}",
                                            shell=True, check=True),
                          undo={"shell": NVM + f"nvm alias default {cur}"})]
    for name, d in outdated.items():
        q, current = shlex.quote(name), d.get("current", "")
        items.append(Item(f"npm {name}", current, d.get("latest"), "update",
                          undo={"shell": NVM + f"npm install -g {q}@{shlex.quote(current)}"},
                          apply=lambda q=q: run(NVM + f"npm install -g {q}@latest", shell=True, check=True)))
    if ls:
        installed = json.loads(ls.result() or "{}").get("dependencies", {})
        items += up_to_date(items, ((f"npm {n}", d.get("version")) for n, d in installed.items()))
    return items


def snapshot(d):
    if (HOME / ".nvm/nvm.sh").exists():
        (d / "npm-globals.json").write_text(nvm("npm ls -g --depth=0 --json"))
