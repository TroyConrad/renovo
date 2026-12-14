"""topgrade steps, one row per step active on this Mac, each applied with `topgrade --only STEP`.

topgrade can't say what a step would change, so rows have no versions. Light steps are `update` rows, run on
every apply; heavy ones (config `topgrade_heavy`, default HEAVY: large pulls) are `opaque` and run only when
selected with --only or `apply --opaque`. Steps another plugin covers (its TOPGRADE_STEPS) are never listed.
Active steps are found by dry-running each step on its own (`--only STEP --dry-run`), in parallel, and cached
until topgrade, its config or the covered steps change, or for a day (installing a tool shows its step within a day).
"""
import json
import os
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor

from rich.text import Text

from renovo import CACHE, HOME, Item, atomic_write, load_plugins, out, run

ORDER = 80
SLOW = True
# Never even probed: it ignores --dry-run and runs Microsoft AutoUpdate for real (Office is the apps plugin's).
NEVER_PROBE = {"microsoft_office"}
HEAVY = ["containers", "ollama"]
QUIET = ["--no-ask-retry", "--notify-end", "never"]
# topgrade asks to confirm its post-upgrade breaking-changes notice on /dev/tty, even under --dry-run.
ENV = {"TOPGRADE_SKIP_BRKC_NOTIFY": "true"}
STEPS_CACHE = CACHE / "topgrade-steps.json"
STEPS_MAX_AGE = 24 * 3600
STEPS_FORMAT = 2  # part of the cache key: bump when title() changes, so steps found the old way are probed again


def covered():
    """Steps never run through topgrade: NEVER_PROBE plus every plugin's TOPGRADE_STEPS."""
    return NEVER_PROBE | {s for m in load_plugins()[0] for s in getattr(m, "TOPGRADE_STEPS", [])}


def title(step):
    """The step's section title if a dry run of it alone does anything, else None."""
    text = Text.from_ansi(out(["topgrade", "--dry-run", *QUIET, "--only", step], env=ENV)).plain
    # After a major upgrade topgrade heads every run with a "Topgrade vN Breaking Changes" section: not the step's.
    heads = (h for h in re.findall(r"^―― [\d:]+ - (.+?) ――$", text, re.MULTILINE) if not h.endswith("Breaking Changes"))
    head = next(heads, None)
    return head if head != "Summary" else None


def probe(skip):
    """[step, title] for every step not in skip that would do something, from topgrade's --only choices."""
    m = re.search(r"--only <STEP>.*?\[possible values: ([^\]]+)\]", out(["topgrade", "--help"]), re.DOTALL)
    todo = [s for s in (s.strip() for s in m.group(1).split(",")) if s not in skip] if m else []
    with ThreadPoolExecutor(os.cpu_count() or 8) as ex:
        return [[s, t] for s, t in zip(todo, ex.map(title, todo)) if t]


def active_steps(binary):
    """probe(), cached while topgrade's binary and config and the covered steps are unchanged, for up to a day."""
    conf, skip = HOME / ".config/topgrade.toml", sorted(covered())
    key = [STEPS_FORMAT, os.path.realpath(binary), os.stat(binary).st_mtime, conf.stat().st_mtime if conf.exists() else 0, skip]
    try:
        cached = json.loads(STEPS_CACHE.read_text())
        if cached["key"] == key and time.time() - cached["time"] < STEPS_MAX_AGE:
            return cached["steps"]
    except (OSError, ValueError, KeyError):
        pass
    steps = probe(set(skip))
    atomic_write(STEPS_CACHE, json.dumps({"key": key, "time": time.time(), "steps": steps}))
    return steps


def check(ctx):
    if not (binary := shutil.which("topgrade")):
        return []
    heavy = set(ctx.cfg.get("topgrade_heavy", HEAVY))
    return [Item(step, status="opaque" if step in heavy else "update", note=f"{name}; topgrade --only {step}",
                 apply=lambda step=step: run(["topgrade", *QUIET, "--only", step, "--yes"], check=True, env=ENV))
            for step, name in active_steps(binary)]
