#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["requests", "rich"]
# ///
"""Check, apply, and undo updates for everything updatable on this Mac.

  renovo [check] [--json] [--status STATUS|all ...] [--level major|minor|patch] [--ignore-missing] [FILTERS]
  renovo apply [--status STATUS|all ...] [--level major|minor|patch] [--os] [--opaque] [--yes] [--verbose] [--[no-]skip-running] [--ignore-missing] [FILTERS]
  renovo undo <snapshot> [--yes] [FILTERS]
  renovo snapshots

FILTERS: --only PATTERN ... / --except PATTERN ..., where PATTERN is PLUGIN or
PLUGIN:ITEM, case-insensitive globs (e.g. --only brew apps:google* --except brew:node).
Filters take several values and may go before or after the subcommand.

Run under sudo (`sudo renovo ...`) to include Iru/Kandji and skip password
prompts; user-level tools still run as the invoking user.

Every update source is a plugin in plugins/<name>.py, loaded at runtime:

  ORDER = 50              apply order (low first); also table sort order
  OPT_IN = False          True: only checked and applied by `apply --os`
  SLOW = False            True: check is started first so it isn't the tail of the pool
  APPS = ["zoom.us"]      app bundle names this plugin owns (generic `apps` plugin skips them)
  FALLBACK = False        True: rows only stand in for apps other plugins can't version: a row replaces another
                          plugin's `unknown` row for the same app (or name) and is dropped if another plugin versions it
  TOPGRADE_STEPS = []     topgrade steps this plugin covers (the topgrade plugin doesn't list them)
  HELPERS = {"mas": (["brew", "install", "mas"], "App Store app updates")}
  def check(ctx) -> list[Item]          the plugin's rows; may list only outdated items unless ctx.list_all
  def check_app(app, ctx) -> Item|None  instead of check(): called for each installed app in APPS
  def claims(ctx) -> set[str]           optional: more app names this plugin owns (e.g. every App Store app)
  def baseline(ctx) -> {app: (label, apply)}  optional: an update channel app_item uses when there's no download
  def undo(data): ...     optional, for Item.undo dicts other than {"argv"} / {"shell"}
  def snapshot(dir): ...  optional, write extra pre-apply inventory into the snapshot
claims() and baseline() run only when a check first asks for them (ctx.claimed(), ctx.baseline()).

Item builders: app_item / cask_item / fixed_item / follows for apps, version_item for everything else,
up_to_date for a plugin's full listing when ctx.list_all (ok rows are shown).
"""
import argparse
import atexit
import contextlib
import email.message
import functools
import hashlib
import importlib.util
import json
import os
import platform
import plistlib
import pwd
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import termios
import threading
import time
import tomllib
import tty
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path
from xml.parsers.expat import ExpatError

import requests
from rich.console import Console, Group
from rich.constrain import Constrain
from rich.live import Live
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

__version__ = "0.3.0"

# Plugins `import renovo`; make that resolve to this module even when run as __main__.
sys.modules.setdefault("renovo", sys.modules[__name__])
# A stale exported COLUMNS overrides rich's real terminal size and overflows the table.
os.environ.pop("COLUMNS", None)

# Under sudo, root runs only the privileged steps; everything else drops to the invoking user.
SUDO_USER = os.environ.get("SUDO_USER") if os.geteuid() == 0 else None
HOME = Path(pwd.getpwnam(SUDO_USER).pw_dir) if SUDO_USER else Path.home()
INVOKER_UID = pwd.getpwnam(SUDO_USER).pw_uid if SUDO_USER else os.getuid()
if SUDO_USER:
    os.environ["PATH"] = ":".join([f"{HOME}/.local/bin", f"{HOME}/bin", "/opt/homebrew/bin", "/usr/local/bin", os.environ["PATH"]])
ROOT = HOME / "renovo"
CONFIG = ROOT / "config.toml"
SNAPSHOTS = ROOT / "snapshots"
CACHE = ROOT / "cache"
DOWNLOADS = CACHE / "downloads"  # kept across runs until installed; see fetch
DOWNLOAD_MAX_AGE_DAYS = 30
PLUGINS = Path(__file__).resolve().parent / "plugins"
HTTP = requests.Session()
HTTP.headers["User-Agent"] = "Mozilla/5.0 (Macintosh) renovo"
HTTP.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=16))

DEFAULT_CONFIG = r"""
# Apps (bundle name without .app) never updated, whichever plugin reports them; listed as managed.
skip_apps = []

# Items hidden for good: never shown, counted or applied by check and apply (undo still sees them).
# PLUGIN or PLUGIN:ITEM globs, case-insensitive, as for --except. Unlike skip_apps (listed as managed), they vanish.
# An app can be reported by different plugins (apps, brew cask, mas, a vendor plugin); "*:zoom*" hides it from all.
# hide = ["apps:Microsoft*", "*:zoom*", "aws"]
hide = []

# Seconds to wait for a running app to quit before an update; past it, the app is skipped.
quit_timeout = 300

# Statuses shown by check and apply (`--status` overrides); empty = everything but ok and managed, ["all"] = every status.
status = []

# Largest update shown and applied by check and apply: "major" (everything), "minor" (minor + patch) or "patch"
# (`--level` overrides). Updates whose size can't be told from their versions count as major.
level = "major"

# true: apps whose Homebrew cask says they update themselves are reported, not downloaded and applied.
skip_auto_updating = false

# true: skip direct-download updates of running apps instead of asking them to quit (`apply --[no-]skip-running` overrides).
skip_running = false

# topgrade steps that are `opaque` (run only via --only or `apply --opaque`) instead of running on every apply.
# Default: containers and ollama (large pulls).
# topgrade_heavy = ["containers", "ollama"]

# Installed app name -> Iru/Kandji library item, for items whose name doesn't contain the app name.
[kandji_apps]
"zoom.us" = "Zoom Client for Meetings"

# CLI binaries not managed by any package manager.
# version_cmd output is matched with version_regex (group 1). Latest comes from
# `github` (owner/repo, latest release) or `latest_url` (plain-text body).
# `install` (shell, {version} and {path} substituted) enables apply and undo.
# Vendor binaries (kubectl, acli, vagrant, ...) have their own plugins; add one-offs here:
# [[binary]]
# name = "mytool"
# path = "~/bin/mytool"
# version_cmd = "~/bin/mytool --version"
# version_regex = '([\d.]+)'
# github = "owner/repo"
"""

console = Console(highlight=False)  # rich would color numbers and words like "row(s)"
err_console = Console(stderr=True, highlight=False)
LOG: Path | None = None
LOG_LOCK = threading.Lock()  # snapshot() hooks run in parallel
SKIP_RUNNING = False  # set by apply from --[no-]skip-running over config


def once(fn):
    """functools.cache that also stops concurrent first calls from each computing the value."""
    lock, cached = threading.Lock(), functools.cache(fn)

    @functools.wraps(fn)
    def wrapper(*a):
        with lock:
            return cached(*a)
    wrapper.cache_clear = cached.cache_clear
    return wrapper


def parallel(*fns):
    """Call independent functions (typically network lookups) at the same time; their results, in order."""
    with ThreadPoolExecutor(len(fns)) as ex:
        return [f.result() for f in [ex.submit(fn) for fn in fns]]


def arch(arm64="arm64", x86_64="amd64"):
    """This Mac's CPU architecture, spelled as a download URL wants it."""
    return arm64 if platform.machine() == "arm64" else x86_64


def atomic_write(path: Path, data):
    """Write str or bytes through a temp file and a rename, so a reader (or a killed run) never sees a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    if isinstance(data, bytes):
        tmp.write_bytes(data)
    else:
        tmp.write_text(data)
    tmp.replace(path)


@dataclass
class Item:
    name: str
    current: str | None = None
    latest: str | None = None
    status: str = "ok"  # ok | update | manual (an update with no apply; the note says how) | opaque (may update; applied only via --only or --opaque) | unknown | managed | pinned | eol | error
    note: str = ""
    undo: dict | None = None
    result: str | None = None
    plugin: str = ""
    app: str | None = None  # the app bundle (name without .app) this row updates, for skip_apps and hosting()
    restart: bool = False  # applying restarts the Mac: apply runs these last and clears it on all but the last
    apply: Callable | None = field(default=None, repr=False)

    @property
    def level(self):
        """An update's size: major | minor | patch, or "?" when the versions can't be sized (always for opaque rows);
        None unless the status is in SIZED."""
        return (bump(self.current, self.latest) or "?") if self.status in SIZED else None

    def to_json(self):
        d = asdict(self)
        d.pop("apply")
        d["level"] = self.level
        return d


@dataclass
class Ctx:
    cfg: dict
    mods: list = field(default_factory=list)  # loaded plugins, whose claims() and baseline() hooks are gathered on demand
    list_all: bool = False  # ok rows are shown: plugins that list only outdated items list everything installed
    wants: Callable = lambda plugin, name, *also: True  # --only/--except/hide: lets a plugin skip unselected items early
    _hooks: dict = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _gather(self, hook):
        """Every plugin's hook(ctx) result, computed once on first use; a failing hook counts as empty."""
        with self._lock:
            if hook not in self._hooks:
                self._hooks[hook] = []
                for m in self.mods:
                    if hasattr(m, hook):
                        with contextlib.suppress(Exception):
                            self._hooks[hook].append(getattr(m, hook)(self))
            return self._hooks[hook]

    def claimed(self):
        """App names some plugin owns (APPS or claims()), which the generic apps plugin leaves alone."""
        return {a for m in self.mods for a in getattr(m, "APPS", [])}.union(*self._gather("claims"))

    def baseline(self, app_name):
        """(label, apply) of an update channel for this app (e.g. MDM), or None."""
        return next((b[app_name] for b in self._gather("baseline") if app_name in b), None)


# ---------- process helpers ----------

def as_invoker(argv, env):
    """argv starting with "sudo" runs as root; everything else as the invoking user."""
    if argv[0] == "sudo":
        return argv[1:] if os.geteuid() == 0 else argv
    if not SUDO_USER:
        return argv
    # env values reach the child through sudo's preserved environment, not argv: argv is logged and visible in ps.
    keep = [f"--preserve-env={','.join(env)}"] if env else []
    return ["sudo", *keep, "-u", SUDO_USER, "-H", "env", f"PATH={os.environ['PATH']}", *argv]


# Slack so a narrowed terminal can't re-wrap the last live frame past what rich erases.
LIVE_MARGIN = 20


class Activity:
    """Live `→ heading` plus a status line (spinner, elapsed time, latest status) for the item being applied."""

    def __init__(self, heading, verbose=False):
        self.heading, self.verbose = heading, verbose
        self.start, self.line, self.spinner = time.monotonic(), "", Spinner("dots")
        self.lock, self.skip = threading.RLock(), threading.Event()  # skip: S pressed, not yet acted on
        self.proc = self.killed = self.locked = None  # running command; command stopped by S; unskippable step
        self.honored = False
        self.tty = None  # (fd, cooked attrs, lock held while reading a key) while S is read
        self.live = self._live()

    def _live(self):
        return Live(self, console=console, transient=True, refresh_per_second=8)

    @contextlib.contextmanager
    def paused(self):
        """Hide the live lines (e.g. for a password prompt), then redraw them below whatever was printed meanwhile."""
        self.live.stop()
        with self.tty[2] if self.tty else contextlib.nullcontext():  # the S reader mustn't swallow a typed password
            if self.tty:
                termios.tcsetattr(self.tty[0], termios.TCSADRAIN, self.tty[1])
            try:
                yield
            finally:
                if self.tty:
                    tty.setcbreak(self.tty[0])
                self.live = self._live()  # a restarted Live would erase its old height above the cursor: the prompt
                self.live.start()

    @contextlib.contextmanager
    def keys(self):
        """Read S presses on a background thread (cbreak mode: single keys, no Enter, no echo); without a TTY, nothing."""
        if not sys.stdin.isatty():
            yield
            return
        fd, stop = sys.stdin.fileno(), threading.Event()
        self.tty = fd, termios.tcgetattr(fd), threading.Lock()

        def listen():
            while not stop.is_set():
                with self.tty[2]:
                    if select.select([fd], [], [], 0.1)[0] and os.read(fd, 1) in (b"s", b"S"):
                        self.request_skip()
                time.sleep(0.01)  # a gap for paused() to take the terminal
        tty.setcbreak(fd)
        t = threading.Thread(target=listen, daemon=True)
        t.start()
        try:
            yield
        finally:
            stop.set()
            t.join()
            termios.tcsetattr(fd, termios.TCSADRAIN, self.tty[1])
            self.tty = None

    def request_skip(self):
        """S pressed: stop the running command and what it started, unless an unskippable step is running."""
        with self.lock:
            if self.honored:
                return
            if self.locked:
                self.line = f"can't skip while {self.locked}: stopping midway could leave it broken"
                return
            self.skip.set()
            self.line = "skipping"
            if self.proc:
                self.stop_proc()

    def stop_proc(self):
        self.killed = self.proc
        terminate(self.proc)

    def honor(self):
        """Act on a pending S press."""
        with self.lock:
            self.skip.clear()
            self.honored = True  # later presses are ignored, so cleanup commands run
        raise Skip("S pressed")

    def elapsed(self):
        return clock(time.monotonic() - self.start)

    def __rich__(self):
        status = Text.assemble("  ", self.spinner.render(time.monotonic()), f" {self.elapsed()}  ", (self.line, "dim"),
                               no_wrap=True, overflow="ellipsis")
        rows = [status] if self.verbose else [Text(f"→ {self.heading}", no_wrap=True, overflow="ellipsis"), status]
        if sys.stdin.isatty() and not self.honored:  # the S reader only runs on a terminal
            rows.append(Text("  press S to skip", style="dim"))
        lines = Group(*rows)
        return Constrain(lines, console.width - LIVE_MARGIN)

    def result_line(self, result):
        """Final ✓/✗ line; in verbose mode activity() already printed the heading."""
        ok = result == "applied"
        color = RESULT_STYLE.get(result.split(":")[0], "red")
        mark = ("✓ " if ok else "✗ ", color)
        if self.verbose:
            return Text.assemble("  ", mark, (result, color), f" ({self.elapsed()})")
        line = fit(Text.assemble(mark, f"{self.heading} {f'({self.elapsed()})':>7}"))
        return line if ok else line.append(f"\n    {result}", color)  # the reason may wrap; it must not be cut


ACTIVITY: Activity | None = None


def fit(text):
    """Cut a scrollback line to the terminal width so it doesn't wrap."""
    text.truncate(console.width, overflow="ellipsis")
    return text


def clock(seconds):
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def step(msg):
    if ACTIVITY:
        ACTIVITY.line = msg


def skip_point():
    """Raise Skip if S was pressed for the item being applied: for loops that don't run commands (downloads)."""
    if ACTIVITY and ACTIVITY.skip.is_set():
        ACTIVITY.honor()


def pause(seconds):
    """time.sleep that ends with Skip as soon as S is pressed for the item being applied."""
    if not ACTIVITY:
        time.sleep(seconds)
    elif ACTIVITY.skip.wait(seconds):
        ACTIVITY.honor()


@contextlib.contextmanager
def unskippable(what):
    """A step S can't interrupt, because stopping it midway could leave the item broken; `what` names it for the user."""
    a = ACTIVITY
    if a:
        with a.lock:
            if a.skip.is_set():  # pressed just before: skip now, while nothing has changed
                a.honor()
            a.locked = what
    try:
        yield
    finally:
        if a:
            a.locked = None


def processes():
    """{pid: (parent pid, executable path)} for every process. ps runs directly, not through run(), which is busy
    with the command terminate() stops."""
    table = {}
    for line in subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True, check=False).stdout.splitlines():
        pid, ppid, *comm = line.split(None, 2)
        table[int(pid)] = (int(ppid), comm[0] if comm else "")
    return table


def terminate(proc):
    """SIGTERM a command and everything it started (shells and installers don't all pass it on); SIGKILL 5s later."""
    kids = {}
    for pid, (ppid, _) in processes().items():
        kids.setdefault(ppid, []).append(pid)
    tree, todo = [], [proc.pid]
    while todo:
        tree.append(pid := todo.pop())
        todo += kids.get(pid, [])

    def signal_all(sig):
        for pid in tree:
            with contextlib.suppress(ProcessLookupError, PermissionError):  # root-owned under sudo: sudo relays it
                os.kill(pid, sig)
    signal_all(signal.SIGTERM)
    t = threading.Timer(5, lambda: proc.poll() is None and signal_all(signal.SIGKILL))
    t.daemon = True
    t.start()


@contextlib.contextmanager
def activity(heading, verbose=False):
    global ACTIVITY
    ACTIVITY = Activity(heading, verbose)
    if verbose:
        console.print(Text(f"→ {heading}"))
    ACTIVITY.live.start()
    try:
        with ACTIVITY.keys():
            yield ACTIVITY
    finally:
        ACTIVITY.live.stop()  # the current Live: paused() replaces it
        ACTIVITY = None


def sudo_cached(prefix=()):
    """Whether sudo would run without asking for a password."""
    return subprocess.run([*prefix, "sudo", "-n", "true"], capture_output=True, check=False).returncode == 0


def sudo_ask(prompt, prefix=()):
    """Ask for the sudo password (on the terminal; prompt takes sudo's % escapes) so later sudo commands needn't;
    whether it was accepted."""
    return subprocess.run([*prefix, "sudo", "-v", "-p", prompt], check=False).returncode == 0


@contextlib.contextmanager
def sudo_session():
    """Have the invoking user's sudo credentials cached for the whole apply, refreshed every minute. Commands that
    call sudo themselves (brew installing a pkg cask, topgrade steps, updater) would otherwise prompt under the live
    line, where the S reader takes what's typed: the item would hang until sudo gave up. Without a TTY, nothing."""
    # Raw subprocess, not run(): as_invoker would drop a leading "sudo" under root. Under sudo it's the user's own
    # sudo that commands like brew call, so that is the one to keep fresh.
    prefix = ["sudo", "-u", SUDO_USER] if os.geteuid() == 0 else []
    ok = sys.stdin.isatty() and (os.geteuid() != 0 or bool(SUDO_USER))
    if ok and not sudo_cached(prefix):
        console.print("[dim]Some updates (package installers, topgrade steps) run sudo; it asks once, now.[/]")
        if not (ok := sudo_ask("sudo password for %u: ", prefix)):
            console.print("[yellow]No sudo credentials: an update that needs sudo may fail.[/]")
    stop = threading.Event()
    if ok:
        def refresh():
            while not stop.wait(60):
                subprocess.run([*prefix, "sudo", "-n", "-v"], capture_output=True, check=False)
        threading.Thread(target=refresh, daemon=True).start()
    try:
        yield
    finally:
        stop.set()


def follow(cmd, env, show):
    """subprocess.run with captured output, echoing each line to the activity line when `show`."""
    if cmd[0] == "sudo" and os.geteuid():
        # A sudo password prompt would be overdrawn by the live line: when sudo would ask, prompt with it paused.
        if not sudo_cached():
            with ACTIVITY.paused():
                ok = sudo_ask(f"  sudo password for {ACTIVITY.heading.replace('%', '%%')}: ")
            if not ok:
                raise RuntimeError("sudo authentication failed")
        # -n: never prompt again. A prompt now would be invisible under the live line, and the S reader would
        # take what's typed: the command would hang. Fail instead.
        cmd = ["sudo", "-n", *cmd[1:]]
    proc = subprocess.Popen(cmd, text=True, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with ACTIVITY.lock:
        ACTIVITY.proc = proc
        if ACTIVITY.skip.is_set():  # S pressed between commands
            ACTIVITY.stop_proc()
    bufs = [], []

    def drain(pipe, buf):
        for line in pipe:  # text mode turns progress-bar \r into line breaks
            buf.append(line)
            if not show:
                continue
            text = Text.from_ansi(line.rstrip("\n"))
            if ACTIVITY.verbose:
                console.print(text)
            elif s := text.plain.strip():
                step(s)
    threads = [threading.Thread(target=drain, args=a) for a in zip((proc.stdout, proc.stderr), bufs, strict=True)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    code = proc.wait()
    with ACTIVITY.lock:
        ACTIVITY.proc = None
    if ACTIVITY.killed is proc:
        ACTIVITY.honor()
    return subprocess.CompletedProcess(cmd, code, *("".join(b) for b in bufs))


def run(argv, *, check=False, stream=False, env=None, shell=False):
    env = env or {}
    cmd = as_invoker(["bash", "-c", argv] if shell else [str(a) for a in argv], env)
    full_env = {**os.environ, **env}
    if ACTIVITY:  # applying: checked/streamed commands are the work, the rest are quiet probes
        p = follow(cmd, full_env, show=check or stream)
    else:
        p = subprocess.run(cmd, check=False, text=True, env=full_env,
                           capture_output=not stream, stdin=subprocess.DEVNULL if not stream else None)
    if LOG:
        with LOG_LOCK, LOG.open("a") as f:
            f.write(f"$ {shlex.join(cmd)}  -> {p.returncode}\n{p.stdout or ''}{p.stderr or ''}\n")
    if check and p.returncode:
        raise RuntimeError(f"{shlex.join(cmd)} failed ({p.returncode}): {(p.stderr or p.stdout or '').strip()[-400:]}")
    return p


def out(argv, **kw):
    return run(argv, **kw).stdout.strip()


@once
def config():
    if not CONFIG.exists():
        ROOT.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(DEFAULT_CONFIG.lstrip())
    return tomllib.loads(CONFIG.read_text())


# ---------- version helpers ----------

def vparts(s):
    """The first dotted number in s as its parts, e.g. "7.2.5 (90525)" -> ["7", "2", "5"]; None if there is none."""
    m = re.search(r"\d+(?:\.\d+)*", s or "")
    return m.group().split(".") if m else None


def vtuple(s):
    p = vparts(s)
    return tuple(map(int, p)) if p else None


def bare(version):
    """A version without its leading non-digits ("v1.2", "bun-v1.2" -> "1.2")."""
    return re.sub(r"^[^\d]*", "", version or "")


def vpair(latest, current):
    """(latest, current) as int tuples, or None when either has no version number. A cask's ",build" suffix is
    ignored: vparts stops at the comma."""
    lt, c = vtuple(latest), vtuple(current)
    return (lt, c) if lt and c else None


def is_newer(latest, current):
    """True/False, or None when incomparable. Compares only the shared prefix so
    '7.2.2' vs '7.2.2.88465' counts as equal."""
    if not (pair := vpair(latest, current)):
        return None
    lt, c = pair
    n = min(len(lt), len(c))
    return lt[:n] > c[:n]


LEVELS = ["major", "minor", "patch"]  # valid --level / config `level` values, largest first


def revision(version):
    """A Homebrew rebuild's _N suffix ("1.17.0_2" -> 2), else 0."""
    return int(m.group(1)) if (m := re.search(r"_(\d+)$", version or "")) else 0


def bump(current, latest):
    """major | minor | patch from the first component that differs (a 4th component, one added to the shared prefix,
    or a Homebrew _N revision counts as patch), or None when latest isn't newer or the versions don't look semantic: a single number
    (build numbers) or a first component >= 1000 (dates such as 2024.10)."""
    pair = vpair(latest, current)
    if not pair or min(map(len, pair)) < 2 or max(pair[0][0], pair[1][0]) >= 1000:
        return None
    lt, c = pair
    k = next((k for k, (a, b) in enumerate(zip(lt, c)) if a != b), None)
    if k is None:
        return "patch" if any(lt[len(c):]) or revision(latest) > revision(current) else None
    return LEVELS[min(k, 2)] if lt[k] > c[k] else None


def up_to_date(items, installed, note=""):
    """`ok` rows for (name, version) pairs not already among `items`: an outdated-only plugin's full inventory
    when ctx.list_all."""
    listed = {i.name for i in items}
    return [Item(n, v, v, note=note) for n, v in installed if n not in listed]


def version_item(name, current, latest, apply=None, undo=None, note="", install=None):
    """Item for a non-app component: "update" (with apply/undo) when latest is newer, "unknown" when incomparable.
    install(version) -> shell command reinstalls in place; it supplies both apply and undo."""
    if install:
        apply, undo = (lambda: run(install(latest), shell=True, check=True)), {"shell": install(current)}
    it = Item(name, current, latest, note=note)
    newer = is_newer(latest, current)
    if newer is None:
        it.status = "unknown"
    elif newer:
        it.status, it.apply, it.undo = "update", apply, undo
    return it


# ---------- http ----------

def http_get(url, **kw):
    kw.setdefault("timeout", 30)
    r = HTTP.get(url, **kw)
    r.raise_for_status()
    return r


def http_head(url, **kw):
    """HEAD request with the shared session and timeout; the caller judges the status (probes expect 404s)."""
    kw.setdefault("timeout", 30)
    return HTTP.head(url, **kw)


def http_json(url, **kw):
    return http_get(url, **kw).json()


def http_text(url, **kw):
    return http_get(url, **kw).text.strip()


@once
def github_token():
    """The gh CLI's token, or "": the unauthenticated API allows 60 requests/hour per IP, shared by every tool."""
    return (shutil.which("gh") and out(["gh", "auth", "token"])) or ""


def github_headers():
    return {"Authorization": f"Bearer {token}"} if (token := github_token()) else {}


def github_latest(repo):
    return bare(http_json(f"https://api.github.com/repos/{repo}/releases/latest", headers=github_headers())["tag_name"])


def cli_version(path, *args, regex=r"\d+(?:\.\d+)+"):
    """The version a command-line tool reports (`path --version` unless args are given): regex's group 1 if it has
    one, else the whole match; None when the output has no match."""
    m = re.search(regex, out([path, *(args or ["--version"])]))
    return m and (m[1] if m.re.groups else m[0])


def sparkle_latest(feed):
    """(version, url) of the newest non-beta item in a Sparkle appcast, or None."""
    root = ET.fromstring(http_get(feed).content)

    # Match on local name only: some feeds declare a non-standard sparkle namespace URI.
    def child(el, key):
        return next((c.text for c in el if c.tag.endswith("}" + key)), None)

    def attr(el, key):
        return next((v for k, v in el.attrib.items() if k.endswith("}" + key)), None)

    best = None
    for it in root.iter("item"):
        if any(c.tag.endswith("}channel") for c in it):
            continue
        enc = it.find("enclosure")
        if enc is None:
            continue
        v = child(it, "shortVersionString") or attr(enc, "shortVersionString") or child(it, "version") or attr(enc, "version")
        if v and (best is None or (vtuple(v) or ()) > (vtuple(best[0]) or ())):
            best = (v, enc.get("url"))
    return best


# ---------- apps ----------

@dataclass
class App:
    path: Path
    name: str  # the bundle's file name without .app: what skip_apps, APPS and claims() use
    bundle_id: str
    short: str
    build: str
    mas: bool
    feed: str | None
    title: str = ""  # the name the app gives itself (Info.plist), shown in rows: "Beeper" for Beeper Desktop.app

    def __post_init__(self):
        self.title = self.title or self.name


def clean_name(s):
    """s without invisible format characters (WhatsApp's name starts with a left-to-right mark), trimmed."""
    return "".join(c for c in s if unicodedata.category(c) != "Cf").strip()


def read_app(p):
    data = (p / "Contents/Info.plist").read_bytes()
    try:
        info = plistlib.loads(data)
    except ExpatError:  # Apple's parser tolerates control characters XML forbids (e.g. Logitech's Camera Settings)
        info = plistlib.loads(re.sub(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", b"", data))
    title = clean_name(str(info.get("CFBundleDisplayName") or info.get("CFBundleName") or ""))
    return App(p, p.stem, info.get("CFBundleIdentifier", ""), str(info.get("CFBundleShortVersionString", "")),
               str(info.get("CFBundleVersion", "")), (p / "Contents/_MASReceipt").is_dir(), info.get("SUFeedURL"), title)


@once
def apps():
    found = []
    for d in (Path("/Applications"), HOME / "Applications"):
        for p in sorted(d.glob("*.app")):
            with contextlib.suppress(OSError, ValueError, ExpatError):  # one unreadable bundle mustn't hide the rest
                found.append(read_app(p))
    return found


def find_app(name):
    return next((a for a in apps() if a.name == name), None)


@once
def casks():
    """Slim cask records {token, version, url, sha256, manual, auto_updates, apps} from the Homebrew API, used as a
    version oracle, keyed by "token:", "app:<installed bundle name>", "id:<bundle id>" (from uninstall quit) and
    "name:<display name>". manual: the cask only provides a vendor installer app, so there is no bundle to swap in.
    apps: the bundle names it installs. The 20 MB catalog is refetched after 6 hours, only if it changed (ETag)."""
    f, etag = CACHE / "cask.json", CACHE / "cask.etag"
    if not f.exists() or time.time() - f.stat().st_mtime > 6 * 3600:
        known = {"If-None-Match": etag.read_text()} if f.exists() and etag.exists() else {}
        r = http_get("https://formulae.brew.sh/api/cask.json", timeout=120, headers=known)
        if r.status_code == 304:
            f.touch()
        else:
            atomic_write(f, r.content)
            atomic_write(etag, r.headers.get("ETag", ""))
    idx = {}
    for c in sorted(json.loads(f.read_bytes()), key=lambda c: ("@" in c["token"], c.get("deprecated", False), len(c["token"]))):
        slim = {k: c.get(k) for k in ("token", "version", "url", "sha256", "auto_updates")}
        slim["manual"], slim["apps"] = False, []
        keys = [f"token:{c['token']}", *(f"name:{n.lower()}" for n in c.get("name", []))]
        for a in c.get("artifacts", []):
            if not isinstance(a, dict):
                continue
            apps_ = artifact_apps(a)
            keys += [f"app:{n}" for n in apps_]
            slim["apps"] += apps_
            slim["manual"] |= any(isinstance(i, dict) and "manual" in i for i in a.get("installer", []))
            for u in a.get("uninstall", []):
                quit_ids = u.get("quit", []) if isinstance(u, dict) else []
                keys += [f"id:{b}" for b in ([quit_ids] if isinstance(quit_ids, str) else quit_ids)]
        for k in keys:
            idx.setdefault(k, slim)
    return idx


def artifact_apps(artifact):
    """Installed app names (no .app) in a cask artifact: ["Foo.app", {"target": "Foo Bar.app"}] installs Foo.app as
    "Foo Bar", so the target wins."""
    found = []
    for n in artifact.get("app", []):
        if isinstance(n, str):
            found.append(Path(n).stem)
        elif isinstance(n, dict) and n.get("target") and found:
            found[-1] = Path(n["target"]).stem
    return found


def cask_for(app):
    idx = casks()
    return idx.get(f"app:{app.name}") or idx.get(f"id:{app.bundle_id}") or idx.get(f"name:{app.name.lower()}")


def versioned(cask):
    """True when a cask record names a real version (not "latest"), so it can serve as a version oracle."""
    return bool(cask) and cask.get("version") not in (None, "latest")


def cask_item(app: App, ctx: Ctx, cask):
    """app_item from a cask record; report-only (no download) for a vendor-installer cask, and for a self-updating
    app when config `skip_auto_updating` is on."""
    token = cask["token"]
    if not versioned(cask):
        return app_item(app, ctx, None, note=f"cask:{token} (unversioned)")
    latest = cask["version"].split(",")[0]
    if cask.get("manual"):
        return app_item(app, ctx, latest, note=f"cask:{token} (vendor installer); update in-app")
    if cask.get("auto_updates") and ctx.cfg.get("skip_auto_updating"):
        return app_item(app, ctx, latest, note=f"cask:{token}; updates itself (skip_auto_updating)")
    return app_item(app, ctx, latest, cask.get("url"), cask.get("sha256"), f"cask:{token}")


def fixed_item(app: App, ctx: Ctx, status, note, latest=None):
    """Item for an app whose status is known without a version check (eol, managed elsewhere)."""
    return Item(app.title, app.short or app.build, latest, status, note, app=app.name)


def follows(app: App, ctx: Ctx, parent: App | None, label, fix=None):
    """fixed_item for an app that another app's installer (parent, called label) installs and versions: managed while
    their versions match; an update to make through the parent (`fix` says how) when they differ."""
    if not parent:
        return fixed_item(app, ctx, "unknown", f"{label} not installed")
    if app.short != parent.short:
        return fixed_item(app, ctx, "update", f"differs from {label} {parent.short}; {fix or f'update {label}'}", parent.short)
    return fixed_item(app, ctx, "managed", f"updated with {label} {parent.short}", parent.short)


def comparable_version(app: App, latest):
    """The installed version to compare with latest: the short version, unless only the build number has latest's
    shape (same parts, same digit count each). Some vendors publish a build number such as 2.30.24050112 while
    the short version is 2.30.1, which would always look older."""
    def shape(v):
        return [len(x) for x in vparts(v) or []]
    want = shape(latest)
    if want and shape(app.build) == want != shape(app.short):
        return app.build
    return app.short or app.build


def app_item(app: App, ctx: Ctx, latest, url=None, sha256=None, note="", apply=None):
    """Item for an installed app given its latest version and download URL. A plugin's baseline() channel (e.g. MDM)
    is the fallback: a newer direct download wins; the channel only when there's no download."""
    it = Item(app.title, comparable_version(app, latest), latest, note=note, app=app.name)
    label, channel = ctx.baseline(app.name) or (None, None)
    newer = is_newer(latest, it.current)
    if newer is None:
        it.status, it.note = ("managed", label) if channel else ("unknown", note or "no version source")
    elif not newer:
        if channel:
            it.note = f"{note} ({label})".strip()
    elif url:
        it.status, it.apply = "update", apply or (lambda: install_app(app, url, sha256))
        if channel:
            it.note += f" (newer than {label} baseline)"
    elif channel:
        it.status, it.note, it.apply = "update", f"via {label}", channel
    else:
        it.status, it.note = "update", note or "no download URL; update in-app"
    return it


def team_id(path):
    m = re.search(r"TeamIdentifier=(\S+)", run(["codesign", "-dv", "--verbose=2", path]).stderr)
    return None if not m or m.group(1) == "not" else m.group(1)


TAR_MAGIC = (b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00", b"\x28\xb5\x2f\xfd")  # gzip, bzip2, xz, zstd


def sniff(f):
    """Archive type from magic bytes, so a tarball isn't decompressed just to identify it; the slower hdiutil and
    tar probes are only a fallback for formats without a recognizable header."""
    with f.open("rb") as h:
        head = h.read(512)
        h.seek(max(f.stat().st_size - 512, 0))
        tail = h.read(512)
    if head.startswith(b"PK"):
        return "zip"
    if head.startswith(b"xar!"):
        return "pkg"
    if tail.startswith(b"koly"):  # UDIF disk image trailer
        return "dmg"
    if head.startswith(TAR_MAGIC) or head[257:262] == b"ustar":
        return "tar"
    if run(["hdiutil", "imageinfo", f]).returncode == 0:
        return "dmg"
    if run(["tar", "-tf", f]).returncode == 0:
        return "tar"
    raise RuntimeError(f"unknown archive type: {f.name}")


def download_name(r, fallback):
    """File name for a download: the server's Content-Disposition name, else the final URL's last path segment
    (after redirects), else fallback. Only the base name is kept, so a hostile name can't escape the work dir."""
    msg = email.message.Message()
    msg["Content-Disposition"] = r.headers.get("Content-Disposition", "")
    for name in (msg.get_filename(), urllib.parse.unquote(urllib.parse.urlsplit(r.url).path.rsplit("/", 1)[-1])):
        name = Path((name or "").replace("\\", "/")).name.strip()
        if name and not name.startswith("."):
            return name
    return fallback


def download(url, dest_dir: Path, sha256=None, fallback="download"):
    """Stream url into dest_dir under download_name's name, verifying sha256 when pinned. Returns (path, the
    response's validators())."""
    h, done, t0 = hashlib.sha256(), 0, time.monotonic()
    with http_get(url, stream=True, timeout=120) as r:
        seen = validators(r)
        dest = dest_dir / download_name(r, fallback)
        dest_dir.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as w:
            total = int(r.headers.get("Content-Length") or 0)
            for chunk in r.iter_content(1 << 20):
                skip_point()
                h.update(chunk)
                w.write(chunk)
                done += len(chunk)
                if total:
                    filled = 20 * done // total
                    size = f"{'━' * filled}{'─' * (20 - filled)} {done / 1e6:.1f}/{total / 1e6:.1f}"
                else:
                    size = f"{done / 1e6:.1f}"
                step(f"downloading {size} MB ·{done / 1e6 / max(time.monotonic() - t0, 1e-3):.1f} MB/s")
    if pinned(sha256) and h.hexdigest() != sha256:
        raise RuntimeError(f"sha256 mismatch: {h.hexdigest()} != {sha256}")
    return dest, seen


@contextlib.contextmanager
def mounted(dmg: Path):
    mnt = dmg.with_name(dmg.name + ".mnt")
    p = subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", mnt, dmg],
                       input="Y\n", text=True, capture_output=True, check=False)  # "Y" accepts a license prompt
    if p.returncode:
        raise RuntimeError(f"hdiutil attach failed: {p.stderr.strip()}")
    try:
        yield mnt
    finally:
        run(["hdiutil", "detach", "-force", mnt])


def pinned(sha256):
    """Whether sha256 fixes a download's content (Homebrew's "no_check" and None don't)."""
    return bool(sha256) and sha256 != "no_check"


def validators(r):
    """What identifies the file a response serves: its final URL plus whichever of ETag, Last-Modified and
    Content-Length the server sent."""
    return {"final_url": r.url, **{h: r.headers[h] for h in ("ETag", "Last-Modified", "Content-Length") if r.headers.get(h)}}


def unchanged(url, kept):
    """Whether url still serves the file whose validators were kept. Needs an ETag or Last-Modified to compare: a
    fixed "latest" URL with neither can't say, so it is downloaded again."""
    if not kept.keys() & {"ETag", "Last-Modified"}:
        return False
    try:
        now = validators(http_head(url, allow_redirects=True))
    except Exception:  # offline or refused: don't trust the kept file
        return False
    common = now.keys() & kept.keys()
    return bool(common & {"ETag", "Last-Modified"}) and all(now[h] == kept[h] for h in common)


def fetch(url, key, sha256=None, kind=None):
    """Download url into DOWNLOADS/key and return (file, kind), reusing the file from an earlier run if it came from
    the same url and sha256 and, when no sha256 pins its content, the url still serves the same file (a fixed
    "latest" URL may have moved on to a newer release). kind (zip/dmg/pkg/tar, or "bin" for a bare executable) is
    sniffed unless given. The file keeps its server name (download_name), with kind's extension added if missing.
    Install through kept_download, which deletes it once installed, so only failed installs leave one behind."""
    d = DOWNLOADS / key
    meta, want = d / ".fetched.json", {"url": url, "sha256": sha256}  # a dot name: download_name never produces one
    try:
        m = json.loads(meta.read_text())
        if {k: m.get(k) for k in want} == want and (d / m["file"]).is_file() and \
                (pinned(sha256) or unchanged(url, m.get("validators", {}))):
            step("using the download kept from an earlier run")
            return d / m["file"], m["kind"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    shutil.rmtree(d, ignore_errors=True)  # a stale version or an interrupted download
    f, seen = download(url, d, sha256, fallback=key)
    kind = kind or sniff(f)
    if kind in ("zip", "dmg", "pkg") and f.suffix.lower() != f".{kind}":  # installer rejects a package path without .pkg
        f = f.rename(f.with_name(f"{f.name}.{kind}"))
    # Written last: marks the download complete.
    atomic_write(meta, json.dumps({**want, "file": f.name, "kind": kind, "validators": seen}))
    return f, kind


@contextlib.contextmanager
def kept_download(url, key, sha256=None, kind=None):
    """fetch() for a with-block that installs the file: the download is deleted if the block succeeds, so a failed
    (or skipped) install keeps it for the next run. A download no sha256 verified is kept only after a skip: a
    failure may come from the file itself, which a retry would otherwise install again."""
    try:
        yield fetch(url, key, sha256, kind)
    except Exception as e:
        if not isinstance(e, Skip) and not pinned(sha256):
            shutil.rmtree(DOWNLOADS / key, ignore_errors=True)
        raise
    shutil.rmtree(DOWNLOADS / key, ignore_errors=True)


def install_binary(url, path: Path, sha256=None, member=None):
    """Install a standalone command-line binary from url: the executable itself, or a tarball holding it at `member`
    (a glob such as "*/acli"). It is swapped in with a rename, so a failed or skipped download leaves the old one
    working, and keeps the invoking user as owner under sudo."""
    new = path.with_name(path.name + ".new")
    with kept_download(url, path.name, sha256, kind="tar" if member else "bin") as (f, _):
        if member:
            with tarfile.open(f) as t:
                found = next((m for m in t.getmembers() if m.isfile() and fnmatch(m.name, member)), None)
                if not found:
                    raise RuntimeError(f"no {member} in {f.name}")
                new.write_bytes(t.extractfile(found).read())
        else:
            shutil.copyfile(f, new)
        new.chmod(0o755)
        if SUDO_USER:
            os.chown(new, INVOKER_UID, -1)
        new.replace(path)


def prune_downloads():
    """Drop kept downloads untouched for DOWNLOAD_MAX_AGE_DAYS (an app updated some other way never clears its own)."""
    cutoff = time.time() - DOWNLOAD_MAX_AGE_DAYS * 86400
    for d in DOWNLOADS.glob("*/"):
        if d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)


def wipe(d: Path):
    """rmtree, clearing immutable (uchg) flags only if something survives, e.g. a disk image's .fseventsd."""
    shutil.rmtree(d, ignore_errors=True)
    if d.exists():
        run(["chflags", "-R", "nouchg", d])
        shutil.rmtree(d, ignore_errors=True)


def install_app(app: App, url, sha256, key=None):
    """Download url (zip/dmg/tar/pkg), verify checksum and code-signing team, swap the app in place. key (default:
    the app's name) names both the scratch dir and the kept download (kept_download), so a retry reuses it."""
    key = key or app.name
    work = CACHE / "work" / key
    wipe(work)  # a stale one from a run that couldn't clean up
    try:
        with kept_download(url, key, sha256) as (f, kind):
            if kind == "pkg":
                install_pkg(f)
            else:
                src = work / "x"
                src.mkdir(parents=True)
                if SUDO_USER:  # extraction runs as the invoking user, who must be able to write here
                    for d in (work, src):
                        os.chown(d, INVOKER_UID, -1)
                if kind == "dmg":  # copy out of the read-only image so replace_app can strip Finder info and move it
                    with mounted(f) as mnt:  # skip volume metadata (.Trashes, .fseventsd): often unreadable
                        for p in Path(mnt).iterdir():
                            if not p.name.startswith(".") and not p.is_symlink():
                                run(["ditto", p, src / p.name], check=True)
                else:
                    run(["ditto", "-xk", f, src] if kind == "zip" else ["tar", "-xf", f, "-C", src], check=True)
                replace_app(app, src)
    finally:
        wipe(work)


def app_bundles(d: Path, depth=3):
    """.app bundles up to depth levels under d, not looking inside bundles and never following a symlink: nearly every
    disk image links Applications -> /Applications, which would offer the installed apps themselves."""
    for p in sorted(d.iterdir()):
        if p.is_symlink() or not p.is_dir():
            continue
        if p.suffix == ".app":
            yield p
        elif depth > 1:
            yield from app_bundles(p, depth - 1)


def replace_app(app: App, src: Path):
    """Swap app for the matching .app (or install the lone .pkg) found under src, a writable scratch dir whose app is
    modified and then moved into place."""
    cands = list(app_bundles(src))
    new = next((p for p in cands if p.name == app.path.name), cands[0] if len(cands) == 1 else None)
    if not new:
        pkgs = list(src.glob("*.pkg"))
        if pkgs:
            return install_pkg(pkgs[0])
        raise RuntimeError(f"no {app.path.name} in download")
    # Some vendors' disk images leave Finder info (e.g. icon positions) on files inside the bundle, which `--strict`
    # rejects as detritus. Extended attributes aren't covered by the signature, so dropping them changes nothing signed.
    run(["xattr", "-dr", "com.apple.FinderInfo", new])
    step("verifying code signature")
    run(["codesign", "--verify", "--deep", "--strict", new], check=True)
    old_team, new_team = team_id(app.path), team_id(new)
    if not new_team or (old_team and old_team != new_team):
        raise RuntimeError(f"code signature team mismatch: installed={old_team} download={new_team}")
    # A bundle the invoking user doesn't own (root: MDM or vendor installers) is swapped entirely under sudo and keeps
    # its owner. Trying as the user first would half-succeed: mv works in /Applications, rm of root files doesn't.
    st = app.path.stat()
    sudo = ["sudo"] if st.st_uid != INVOKER_UID else []
    swap = lambda *argv: run([*sudo, *argv], check=True)
    was_running = quit_app(app)
    try:
        with unskippable(f"replacing {app.path.name}"):
            step(f"installing {app.path.name}")
            backup = app.path.with_name(app.path.name + ".renovo-old")
            swap("mv", app.path, backup)
            try:
                swap("mv", new, app.path)
                if sudo:  # files moved from the work dir would otherwise be the user's
                    swap("chown", "-R", f"{st.st_uid}:{st.st_gid}", app.path)
            except Exception:
                swap("rm", "-rf", app.path)
                swap("mv", backup, app.path)
                raise
            swap("rm", "-rf", backup)
    finally:
        if was_running:  # the new app, or the old one after a skip or a failed copy
            run(["open", app.path])


def install_pkg(pkg, team=None):
    """Install a pkg signed with an Apple-issued certificate (and by Developer ID team `team`, when given)."""
    step("verifying package signature")
    sig = run(["pkgutil", "--check-signature", pkg]).stdout
    if "signed by a developer certificate issued by Apple" not in sig and "Apple Root" not in sig:
        raise RuntimeError(f"pkg not Apple-trusted signed:\n{sig}")
    if team and f"({team})" not in sig:  # the team ID, not the name: HashiCorp signs as "Hashicorp, Inc."
        raise RuntimeError(f"pkg not signed by team {team}:\n{sig}")
    with unskippable("installing the package"):
        run(["sudo", "installer", "-pkg", pkg, "-target", "/"], check=True)


class Skip(Exception):
    """Raised by an apply action to skip its item (recorded as skipped, not failed)."""


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # someone else's process: it exists
        pass
    return True


def quit_app(app: App):
    exe = f"{app.path}/Contents/MacOS/"
    pids = [pid for pid, (_, comm) in processes().items() if comm.startswith(exe)]
    if pids:
        running = lambda: any(map(alive, pids))  # polled every second: no AppleScript process per poll
    elif app.bundle_id:  # e.g. a helper-launched executable outside Contents/MacOS
        running = lambda: out(["osascript", "-e", f'application id "{app.bundle_id}" is running']) == "true"
        if not running():
            return False
    else:
        return False
    if SKIP_RUNNING:
        raise Skip("app is running (skip_running)")
    timeout = config().get("quit_timeout", 300)
    # Don't wait on the reply: an app showing a save dialog would block osascript, not just delay the quit.
    target = f'application id "{app.bundle_id}"' if app.bundle_id else f'application "{app.path}"'
    run(["osascript", "-e", "ignoring application responses", "-e", f"tell {target} to quit", "-e", "end ignoring"])
    deadline = time.monotonic() + timeout
    step(f"waiting up to {clock(timeout)} for {app.name} to quit" + (" · press S to skip it" if sys.stdin.isatty() else ""))
    while time.monotonic() < deadline:
        if not running():
            return True
        pause(1)
    raise Skip(f"did not quit within {clock(timeout)}")


# ---------- plugins ----------

@once
def load_plugins():
    """(modules, error items) from plugins/*.py; files starting with _ are skipped."""
    mods, errors = [], []
    for f in sorted(PLUGINS.glob("[!_]*.py")):
        try:
            spec = importlib.util.spec_from_file_location(f"renovo_plugins.{f.stem}", f)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mods.append(mod)
        except Exception as e:
            errors.append(Item(f.stem, status="error", note=f"load failed: {e}"[:200], plugin=f.stem))
    return mods, errors


def plugin_name(mod):
    return mod.__name__.rsplit(".", 1)[-1]


def safe(fn, name, *a):
    try:
        return fn(*a)
    except Exception as e:
        return [Item(name, status="error", note=str(e)[:200])]


class Progress:
    """One-line stderr spinner naming the plugins currently running."""

    def __init__(self, total):
        self.total, self.done, self.running = total, 0, []
        self.lock = threading.Lock()
        self.status = err_console.status("Checking…")

    def __enter__(self):
        self.status.start()
        return self

    def __exit__(self, *exc):
        self.status.stop()

    def track(self, label, fn, *a):
        with self.lock:
            self.running.append(label)
            self._refresh()
        try:
            return fn(*a)
        finally:
            with self.lock:
                self.running.remove(label)
                self.done += 1
                self._refresh()

    def _refresh(self):
        line = f"Checking ({self.done}/{self.total}) {', '.join(self.running)}"
        width = err_console.width - 7 - LIVE_MARGIN
        self.status.update(Text(line[:width] + "...", no_wrap=True))


def patterns(specs):
    """'plugin' or 'plugin:item' -> (plugin glob, item glob or None), lowercased."""
    return [(p, i or None) for p, _, i in (s.lower().partition(":") for s in specs or [])]


def wants_plugin(plugin, only, exclude):
    return ((not only or any(fnmatch(plugin, p) for p, _ in only))
            and not any(fnmatch(plugin, p) and i is None for p, i in exclude))


def wants_item(plugin, name, only, exclude, *also):
    """Whether --only/--except select the item, by its name or any of `also` (an app's bundle file name)."""
    names = [n.lower() for n in (name, *also) if n]
    hit = lambda pats: any(fnmatch(plugin, p) and (i is None or any(fnmatch(n, i) for n in names)) for p, i in pats)
    return (not only or hit(only)) and not hit(exclude)


def check_plugin(mod, ctx):
    """A plugin's rows: check(ctx), or check_app(app, ctx) for each of its installed, selected APPS (in parallel)."""
    if hasattr(mod, "check"):
        return mod.check(ctx)
    found = [a for a in map(find_app, mod.APPS) if a and ctx.wants(plugin_name(mod), a.title, a.name)]
    if not found:
        return []
    with ThreadPoolExecutor(len(found)) as ex:
        return [i for i in ex.map(lambda a: mod.check_app(a, ctx), found) if i]


def check_all(only=None, exclude=None, shown=(), opt_in=True):
    """Run check() for the plugins and items selected by --only/--except and config `hide`; opt_in=False leaves out
    OPT_IN plugins. Rows for apps in config `skip_apps` become managed, with nothing to apply."""
    cfg = config()
    hide = cfg.get("hide", [])
    only, exclude = patterns(only), patterns(exclude) + patterns([hide] if isinstance(hide, str) else hide)
    mods, errors = load_plugins()
    names = {m: plugin_name(m) for m in mods}
    for p, _ in only + exclude:
        if not any(fnmatch(n, p) for n in names.values()):
            err_console.print(f"[yellow]no plugin matches {p!r}[/] (plugins: {', '.join(names.values())})")
    wants = lambda plugin, name, *also: wants_item(plugin, name, only, exclude, *also)
    ctx = Ctx(cfg, mods, list_all="ok" in shown, wants=wants)
    # SLOW plugins go first so they aren't the tail of the pool.
    checks = sorted((m for m in mods if wants_plugin(names[m], only, exclude) and (opt_in or not getattr(m, "OPT_IN", False))),
                    key=lambda m: not getattr(m, "SLOW", False))
    items = list(errors)
    with Progress(len(checks)) as prog, ThreadPoolExecutor(8) as ex:
        futs = [(m, ex.submit(prog.track, names[m], safe, check_plugin, names[m], m, ctx)) for m in checks]
        for m, f in futs:
            for i in f.result() or []:
                i.plugin = names[m]
                items.append(i)
    items = merge_fallbacks(items, {names[m] for m in mods if getattr(m, "FALLBACK", False)})
    items = [i for i in items if wants_item(i.plugin, i.name, only, exclude, i.app)]
    skip = set(cfg.get("skip_apps", []))
    for i in items:
        if i.app in skip:
            i.status, i.latest, i.note, i.apply, i.undo = "managed", None, "skipped (config)", None, None
        elif i.status == "update" and not i.apply:
            i.status = "manual"
    rank = {names[m]: getattr(m, "ORDER", 50) for m in mods}
    return sorted(items, key=lambda i: (rank.get(i.plugin, 50), i.plugin, i.name.lower()))


def merge_fallbacks(items, fallback_plugins):
    """One row per app. Rows are the same app when they update the same bundle (Item.app), or, without one, share a
    name (ignoring case). A FALLBACK plugin's row is kept only where no other plugin knows the app's version, and then
    replaces their `unknown` rows; an `unknown` row also gives way to another plugin's row that versions the same
    app (a brew cask's, say)."""
    key = {id(i): ("app", i.app.lower()) if i.app else ("name", i.name.lower()) for i in items}
    known = {key[id(i)] for i in items if i.plugin not in fallback_plugins and i.status != "unknown"}
    filled = {key[id(i)] for i in items if i.plugin in fallback_plugins} - known
    keep = lambda i: (key[id(i)] not in known if i.plugin in fallback_plugins
                      else i.status != "unknown" or key[id(i)] not in known | filled)
    return [i for i in items if keep(i)]


def offer_helpers():
    """Offer to install helper CLIs that unlock update sources; asked every run until installed."""
    helpers = {k: v for m in load_plugins()[0] for k, v in getattr(m, "HELPERS", {}).items()}
    for name, (argv, why) in helpers.items():
        if shutil.which(name):
            continue
        err_console.print(f"[yellow]{name} not installed[/] — needed for {why} (`{shlex.join(argv)}`).")
        if not shutil.which(argv[0]) or not sys.stdin.isatty():
            continue
        if err_console.input(f"Install {name} now? [y/N] ").strip().lower() == "y":
            run(argv, check=True, stream=True)
        else:
            err_console.print("[dim]Skipped. --ignore-missing silences this prompt.[/]")


# ---------- output ----------

ACTIONABLE = {"update", "opaque"}  # statuses apply can act on (opaque only when asked for)
SIZED = ACTIONABLE | {"manual"}  # statuses with an update size (Level column, --level)
STYLE = {"ok": "green", "update": "bold yellow", "manual": "yellow", "opaque": "blue", "unknown": "dim", "managed": "cyan", "pinned": "magenta",
         "eol": "dark_orange", "error": "red"}
STATUSES = [*STYLE, "all"]  # valid --status / config `status` values
RESULT_STYLE = {"applied": "green", "skipped": "yellow", "failed": "red"}
LEVEL_STYLE = {"major": "dark_orange", "minor": "yellow", "patch": "green", "?": "dim"}


def summary(items):
    counts = {s: sum(i.status == s for i in items) for s in STYLE}
    return " · ".join([*(f"[{STYLE[s]}]{s} {n}[/]" for s, n in counts.items() if n), f"total {len(items)}"])


def statuses(selected):
    """--status values, else config `status`, -> statuses to show: everything but ok and managed by default; `all` = every status."""
    selected = [s.lower() for s in selected or config().get("status", [])]
    if bad := set(selected) - set(STATUSES):
        sys.exit(f"config.toml status: invalid {', '.join(sorted(bad))} (choose from {', '.join(STATUSES)})")
    if not selected:
        return set(STYLE) - {"ok", "managed"}  # neither is ever acted on
    return set(STYLE) if "all" in selected else set(selected)


def limit(selected):
    """--level, else config `level`, -> the largest update shown and applied; default major (everything)."""
    level = (selected or config().get("level") or "major").lower()
    if level not in LEVELS:
        sys.exit(f"config.toml level: invalid {level} (choose from {', '.join(LEVELS)})")
    return level


def within(item, level):
    """False for an update larger than `level`; an unsized update ("?") counts as major."""
    return item.status not in SIZED or LEVELS.index(level) <= (LEVELS.index(item.level) if item.level in LEVELS else 0)


def show(items, title, shown=None, level="major"):
    """Summary of every item, then a table of those whose status is in `shown` (default: all) and within `level`."""
    console.print(summary(items))
    rows = [i for i in items if shown is None or i.status in shown]
    over = sum(not within(i, level) for i in rows)
    rows = [i for i in rows if within(i, level)]
    t = Table(title=title)
    for c in ("Plugin", "Item", "Current", "Latest", "Level", "Status", "Undo"):
        t.add_column(c, overflow="fold")
    t.add_column("Note", overflow="fold", max_width=48)
    for i in rows:
        t.add_row(i.plugin, i.name, i.current or "", i.latest or "", f"[{LEVEL_STYLE[i.level]}]{i.level}[/]" if i.level else "",
                  f"[{RESULT_STYLE.get((i.result or '').split(':')[0], STYLE.get(i.status, ''))}]{i.result or i.status}[/]",
                  "yes" if i.undo else ("no" if i.status in ACTIONABLE else ""), i.note)
    console.print(t)
    if shown and (hidden := sorted({i.status for i in items} - shown)):
        console.print(f"[dim]{sum(i.status not in shown for i in items)} {'/'.join(hidden)} row(s) hidden — `--status all` to show[/]")
    if over:
        console.print(f"[dim]{over} update(s) larger than {level} hidden — `--level major` to show[/]")


def manual_steps(items, shown, level):
    """How to install the shown updates renovo can't apply itself; printed last in check and apply."""
    if todo := [i for i in items if i.status == "manual" and "manual" in shown and within(i, level)]:
        console.print(f"\n[bold]{len(todo)} update(s) to install manually:[/]")
        for i in todo:
            console.print(f"  {i.plugin}: {i.name} {i.current or '?'} → {i.latest} — {i.note}")


# ---------- apply / undo ----------

def host_apps():
    """Names of the .app bundles this process runs inside (its terminal, or e.g. VS Code), from the process tree."""
    procs = processes()
    apps_, pid = set(), os.getpid()
    while pid > 1 and pid in procs:
        pid, comm = procs[pid]
        if m := re.match(r"(/.+?\.app)/", comm):  # outermost bundle: helper apps nest inside their parent's
            apps_.add(Path(m[1]).stem)
    return apps_


def hosting(items):
    """(item, app) for items that would update an app this process runs inside; updating it would kill the run."""
    hosts = host_apps()
    return [(i, i.app or i.name) for i in items if (i.app or i.name) in hosts]


def headings(items):
    """(column header, `plugin: name  current → latest` per item), padded so every column lines up."""
    rows = [("Item", "Current", "Latest"), *((f"{i.plugin}: {i.name}", i.current or "", i.latest or "") for i in items)]
    w = [max(map(len, col)) for col in zip(*rows)]
    header, *lines = (f"{n:<{w[0]}}  {c:<{w[1]}} {'→' if k else ' '} {lt:<{w[2]}}" for k, (n, c, lt) in enumerate(rows))
    return f"  {header} {'Time':>7}", lines  # "  " sits over the ✓/✗/→ mark


def need_tty(args, cmd):
    """Exit when confirm() would have no terminal to ask on."""
    if not args.yes and not sys.stdin.isatty():
        sys.exit(f"{cmd} needs a TTY or --yes")


def confirm(yes):
    return yes or input("Proceed? [y/N] ").strip().lower() == "y"


def save_manifest(d: Path, manifest):
    """Write a snapshot's manifest atomically: undo depends on it, so a killed run mustn't leave half a file."""
    atomic_write(d / "manifest.json", json.dumps(manifest, indent=2))


def write_manifest(d: Path, items):
    save_manifest(d, {"created": d.name, "items": [i.to_json() for i in items]})


def cmd_apply(args):
    global SKIP_RUNNING
    need_tty(args, "apply")
    SKIP_RUNNING = config().get("skip_running", False) if args.skip_running is None else args.skip_running
    shown, level = statuses(args.status), limit(args.level)
    items = check_all(args.only, args.exclude, shown, opt_in=args.os)  # OPT_IN sources aren't even checked without --os
    runs = ACTIONABLE if args.opaque or args.only else {"update"}  # opaque rows only when asked for
    todo = sorted((i for i in items if i.status in runs and i.apply and within(i, level)), key=lambda i: i.restart)
    for i in [i for i in todo if i.restart][:-1]:
        i.restart = False  # only the last restarting update restarts; the earlier ones finish with it
    show(items, "Current state", shown, level)
    apply_todo(args, items, todo)
    manual_steps(items, shown, level)


def apply_todo(args, items, todo):
    """Confirm and apply todo, snapshotting first so the run can be undone."""
    global LOG
    for i, app in hosting(todo):
        i.result = f"skipped: renovo is running inside {app}; update it from another terminal"
        console.print(fit(Text.assemble(("✗ ", "red"), f"{i.plugin}: {i.name} {i.current} → {i.latest}  ", (i.result, "red"))))
    todo = [i for i in todo if not i.result]
    if not todo:
        return
    console.print(f"\n[bold]Will update {len(todo)} item(s):[/] " + ", ".join(i.name for i in todo))
    if not confirm(args.yes):
        return
    prune_downloads()
    d = SNAPSHOTS / datetime.now().strftime("%Y-%m-%dT%H%M%S")
    d.mkdir(parents=True)
    LOG = d / "apply.log"
    write_manifest(d, items)
    with ThreadPoolExecutor() as ex:
        list(ex.map(lambda m: safe(m.snapshot, plugin_name(m), d), [m for m in load_plugins()[0] if hasattr(m, "snapshot")]))
    console.print(f"Snapshot: {d}")
    header, lines = headings(todo)
    with sudo_session():  # its password prompt, if any, comes before the table heading
        console.print()
        console.print(fit(Text(header, style="bold")))
        for i, heading in zip(todo, lines, strict=True):
            with activity(heading, args.verbose) as a:
                try:
                    i.apply()
                    i.result = "applied"
                except Skip as e:
                    i.result = f"skipped: {e}"
                except Exception as e:
                    i.result = f"failed: {str(e)[:300]}"
            console.print(a.result_line(i.result))
            write_manifest(d, items)
    show([i for i in items if i.result], f"Results — snapshot {d.name}")
    console.print(f"Undo: renovo undo {d.name} [--only PLUGIN[:ITEM] ...]")


def undo_one(i):
    u = i["undo"]
    if "shell" in u:
        run(u["shell"], shell=True, check=True)
    elif "argv" in u:
        run(u["argv"], check=True)
    else:
        mod = next((m for m in load_plugins()[0] if plugin_name(m) == i["plugin"]), None)
        if not mod or not hasattr(mod, "undo"):
            raise RuntimeError(f"plugin {i['plugin']} missing or has no undo()")
        mod.undo(u)


def cmd_undo(args):
    global LOG
    need_tty(args, "undo")
    d = SNAPSHOTS / args.snapshot
    manifest = json.loads((d / "manifest.json").read_text())
    only, exclude = patterns(args.only), patterns(args.exclude)
    targets = [i for i in manifest["items"] if i.get("result") == "applied" and not i.get("undone")
               and wants_item(i["plugin"], i["name"], only, exclude, i.get("app"))]
    undoable = []
    for i in targets:
        if i.get("undo"):
            undoable.append(i)
        else:
            console.print(f"[dim]not undoable: {i['plugin']} {i['name']} (now {i['latest']})[/]")
    if not undoable:
        return console.print("Nothing to undo.")
    console.print("Will revert: " + ", ".join(f"{i['name']} → {i['current']}" for i in undoable))
    if not confirm(args.yes):
        return
    LOG = d / "undo.log"
    for i in reversed(undoable):
        try:
            undo_one(i)
            i["undone"] = datetime.now().isoformat(timespec="seconds")
            console.print(f"[green]reverted[/] {i['name']} → {i['current']}")
        except Exception as e:
            console.print(f"[red]undo failed[/] {i['name']}: {e}")
        save_manifest(d, manifest)


def cmd_snapshots(_):
    t = Table("Snapshot", "Applied", "Undoable", "Undone")
    for d in sorted(SNAPSHOTS.glob("*/manifest.json")):
        applied = [i for i in json.loads(d.read_text())["items"] if i.get("result") == "applied"]
        t.add_row(d.parent.name, str(len(applied)), str(sum(bool(i.get("undo")) for i in applied)),
                  str(sum(bool(i.get("undone")) for i in applied)))
    console.print(t)


def main():
    # Shared flags default to SUPPRESS so a subparser doesn't clobber a value given before the subcommand;
    # defaults are filled in after parsing.
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("--only", nargs="+", action="extend", metavar="PATTERN", help="only these PLUGIN or PLUGIN:ITEM (globs)")
    common.add_argument("--except", dest="exclude", nargs="+", action="extend", metavar="PATTERN",
                        help="skip these PLUGIN or PLUGIN:ITEM (globs)")
    common.add_argument("--ignore-missing", action="store_true", help="don't offer to install missing helper tools (e.g. mas)")
    report = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    report.add_argument("--json", action="store_true")
    filt = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    filt.add_argument("--status", nargs="+", action="extend", type=str.lower, choices=STATUSES,
                      help="show only these statuses (default: config `status`, else all but ok and managed; `all` for every status)")
    filt.add_argument("--level", type=str.lower, choices=LEVELS,
                      help="largest update to show and apply: minor = minor + patch (default: config `level`, else major)")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 parents=[common, report, filt])
    ap.add_argument("--version", action="version", version=f"renovo {__version__}")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("check", parents=[common, report, filt])
    a = sub.add_parser("apply", parents=[common, filt])
    a.add_argument("--os", action="store_true", help="include opt-in sources (macOS system updates; may restart)")
    a.add_argument("--opaque", action="store_true", help="include opaque rows (e.g. heavy topgrade steps), which can't tell what they'd change")
    a.add_argument("--yes", action="store_true")
    a.add_argument("-v", "--verbose", action="store_true", help="show each update's full output, not just its latest line")
    a.add_argument("--skip-running", action=argparse.BooleanOptionalAction,
                   help="skip direct-download updates of running apps instead of quitting them (default: skip_running in config)")
    u = sub.add_parser("undo", parents=[common])
    u.add_argument("snapshot")
    u.add_argument("--yes", action="store_true")
    sub.add_parser("snapshots")
    # Multi-value filters would swallow a later subcommand (`--except x apply` -> pattern "apply"), so rotate the
    # subcommand and everything after it to the front. No plugin or --status/--level value shares these names.
    argv = sys.argv[1:]
    i = next((i for i, arg in enumerate(argv) if arg in sub.choices), 0)
    args = ap.parse_args(argv[i:] + argv[:i])
    for k, v in {"only": None, "exclude": None, "ignore_missing": False, "json": False, "status": None, "level": None}.items():
        vars(args).setdefault(k, v)  # not ap.set_defaults: it would rewrite the actions shared with subparsers
    if platform.system() != "Darwin":
        sys.exit("macOS only")
    if os.geteuid() == 0 and not SUDO_USER:
        sys.exit("run as `sudo renovo` from your own account, not as root")
    if SUDO_USER:
        atexit.register(lambda: subprocess.run(["chown", "-R", SUDO_USER, ROOT], check=False))
    if args.cmd in (None, "check", "apply") and not args.ignore_missing:
        offer_helpers()
    if args.cmd in (None, "check"):
        shown, level = statuses(args.status), limit(args.level)
        items = check_all(args.only, args.exclude, shown)
        if args.json:
            print(json.dumps([i.to_json() for i in items if i.status in shown and within(i, level)], indent=2))
        else:
            show(items, "renovo check", shown, level)
            manual_steps(items, shown, level)
    else:
        {"apply": cmd_apply, "undo": cmd_undo, "snapshots": cmd_snapshots}[args.cmd](args)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:  # the manifest is rewritten after every item, so it already records what ran
        print("\ninterrupted", file=sys.stderr)
        sys.exit(130)
