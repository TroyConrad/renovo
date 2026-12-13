"""Homebrew formulae and casks. Formula upgrades keep the old keg so undo can relink it."""
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from renovo import Item, artifact_apps, casks, once, out, run, up_to_date, vtuple

ORDER = 10
SLOW = True
TOPGRADE_STEPS = ["brew_formula", "brew_cask"]
# `brew update` just ran in check(): each upgrade needn't update again.
UPGRADE_ENV = {"HOMEBREW_NO_AUTO_UPDATE": "1"}


def claims(ctx):
    """Apps installed by a brew cask: brew updates them, so the generic apps plugin leaves them alone."""
    return {a for names in installed_casks().values() for a in names}


@once
def installed_casks():
    """{token: app names (no .app)} for every installed cask, from each one's install receipt: it covers casks from
    taps too, which Homebrew's cask index (casks()) doesn't list. Reading the Caskroom avoids a ~0.7 s `brew list`."""
    brew = shutil.which("brew")
    if not brew or not (caskroom := Path(brew).parent.parent / "Caskroom").is_dir():
        return {}
    found = {}
    for d in caskroom.iterdir():
        try:
            receipt = json.loads((d / ".metadata/INSTALL_RECEIPT.json").read_text())
            found[d.name] = [n for a in receipt.get("uninstall_artifacts") or [] if isinstance(a, dict) for n in artifact_apps(a)]
        except (OSError, ValueError, AttributeError):  # an old install without a receipt: the cask index knows it
            found[d.name] = casks().get(f"token:{d.name}", {}).get("apps") or []
    return found


def cask_app(token):
    """The app bundle an installed cask put in place, so skip_apps, the running-terminal guard and row merging
    recognize its row."""
    return next(iter(installed_casks().get(token, [])), None)


def check(ctx):
    if not shutil.which("brew"):
        return []
    with ThreadPoolExecutor(2) as ex:
        # Installed versions don't depend on `brew update`: list them meanwhile.
        lists = {k: ex.submit(out, ["brew", "list", k, "--versions"]) for k in ("--formula", "--cask")} if ctx.list_all else {}
        run(["brew", "update", "--quiet"])
        data = json.loads(out(["brew", "outdated", "--json=v2", "--greedy"]) or "{}")
    items = []
    for f in data.get("formulae", []):
        name, pinned = f["name"], f["pinned"]
        items.append(Item(name, f["installed_versions"][-1], f["current_version"], "pinned" if pinned else "update",
                          undo=None if pinned else {"name": name, "keep": f["installed_versions"]},
                          apply=None if pinned else lambda n=name: run(
                              ["brew", "upgrade", "--formula", n], check=True, env={**UPGRADE_ENV, "HOMEBREW_NO_INSTALL_CLEANUP": "1"})))
    for c in data.get("casks", []):
        items.append(Item(c["name"], c["installed_versions"][-1], c["current_version"], "update", note="cask", app=cask_app(c["name"]),
                          apply=lambda n=c["name"]: run(["brew", "upgrade", "--cask", n], check=True, env=UPGRADE_ENV)))
    for kind, note in (("--formula", ""), ("--cask", "cask")):
        if kind in lists:
            rows = [line.split() for line in lists[kind].result().splitlines()]
            # several kegs can be installed: report the newest
            items += up_to_date(items, ((n, max(vs, key=lambda v: vtuple(v) or ())) for n, *vs in rows if vs), note)
    return items


def undo(data):
    """Drop kegs newer than the snapshot's, relink the old one, and pin it."""
    name, keep = data["name"], data["keep"]
    cellar = Path(out(["brew", "--cellar", name]))
    kegs = [k for k in cellar.iterdir() if k.is_dir()]
    if not any(k.name in keep for k in kegs):
        raise RuntimeError(f"previous keg {keep} gone from {cellar}; reinstall manually")
    run(["brew", "unlink", name])
    for k in kegs:
        if k.name not in keep:
            shutil.rmtree(k)
    run(["brew", "link", "--overwrite", name], check=True)
    run(["brew", "pin", name], check=True)


def snapshot(d):
    if shutil.which("brew"):
        with ThreadPoolExecutor(3) as ex:
            ex.submit(run, ["brew", "bundle", "dump", "--force", "--file", d / "Brewfile"])
            formulae, casks_ = (ex.submit(out, ["brew", "list", *kind, "--versions"]) for kind in ([], ["--cask"]))
            (d / "brew-versions.txt").write_text(formulae.result() + "\n" + casks_.result())
