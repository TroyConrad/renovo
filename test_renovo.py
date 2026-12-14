#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pytest", "requests", "rich"]
# ///
import contextlib
import io
import sys
import tarfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

import renovo as su

PLUGINS = {su.plugin_name(m): m for m in su.load_plugins()[0]}


@pytest.fixture(autouse=True)
def _scratch_cache(tmp_path, monkeypatch):
    """Keep install_app and fetch() out of the real ~/renovo/cache."""
    monkeypatch.setattr(su, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(su, "DOWNLOADS", tmp_path / "cache" / "downloads")
    monkeypatch.setattr(PLUGINS["topgrade"], "STEPS_CACHE", tmp_path / "cache" / "topgrade-steps.json")


# ---------- helpers ----------

def fake_app(name, short="1.0", bundle_id="", mas=False, title=""):
    return su.App(Path(f"/Applications/{name}.app"), name, bundle_id, short, "1", mas, None, title)


def fake_plugin(name, rows=(), **attrs):
    """A loaded-plugin stand-in whose check() returns rows (a list, or a function of ctx)."""
    m = mock.Mock(spec=["check", "__name__", *attrs], __name__=f"renovo_plugins.{name}", **attrs)
    m.check.side_effect = rows if callable(rows) else lambda ctx: list(rows)
    return m


def fake_download(name=None, data=b"xar!rest", calls=None):
    """Stand-in for download(): writes data as dest_dir/name (default: the fallback name) and records the url."""
    def download(url, dest_dir, sha256=None, fallback="download"):
        if calls is not None:
            calls.append(url)
        (f := dest_dir / (name or fallback)).parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        return f, {}
    return download


def fake_response(chunks, headers=None, url="https://x/f"):
    """A streamed requests response usable as a context manager."""
    r = mock.MagicMock(headers=headers or {}, url=url)
    r.__enter__.return_value = r
    r.iter_content.return_value = chunks
    return r


@contextlib.contextmanager
def applying(heading="apps: Zoom", verbose=False):
    """An apply activity with rich's Live display stubbed out, run as a non-sudo user."""
    with mock.patch.object(su, "SUDO_USER", None), mock.patch.object(su, "Live"), su.activity(heading, verbose) as a:
        yield a


def run_main(*argv, items=(), cfg=None):
    """main() with argv, check_all returning items and helper offers and show() mocked; returns the mocks."""
    with mock.patch.object(su, "offer_helpers") as offer, mock.patch.object(su, "show") as show, \
         mock.patch.object(su, "check_all", return_value=list(items)) as check_all, \
         mock.patch.object(su.sys, "argv", ["renovo", *argv]), \
         mock.patch.object(su, "config", return_value=cfg) if cfg is not None else contextlib.nullcontext():
        su.main()
    return SimpleNamespace(offer=offer, show=show, check_all=check_all)


def record_run(calls):
    """A run() stand-in recording each argv as strings."""
    return lambda argv, **kw: calls.append([str(a) for a in argv])


# ---------- plugins and checks ----------

def test_all_plugins_load():
    mods, errors = su.load_plugins()
    assert not errors, [e.note for e in errors]
    assert {"apps", "brew", "kandji", "macos", "mas", "node", "nvalt"} <= set(PLUGINS)
    for m in mods:
        assert callable(getattr(m, "check", None) or getattr(m, "check_app", None)), su.plugin_name(m)
        assert hasattr(m, "check") or getattr(m, "APPS", None), su.plugin_name(m)  # check_app needs APPS


@pytest.mark.parametrize(("latest", "current", "expected"), [
    ("156.0.8078.48", "155.0.8059.85", True),
    ("10.0.1,6570", "8.0.2 (build 6302)", True),
    ("4215", "Build 4200", True),
    ("7.2.2.88465", "7.2.2 (88465)", False),
    ("0.7.2", "0.7.3", False),
    ("1.0", "1.0", False),
    ("latest", "1.0", None),
    ("1.0", "", None),
])
def test_is_newer(latest, current, expected):
    assert su.is_newer(latest, current) is expected


def test_sparkle_latest_skips_beta_channel():
    feed = b"""<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel>
      <item><enclosure url="https://x/1.zip" sparkle:shortVersionString="1.2.0"/></item>
      <item><sparkle:channel>beta</sparkle:channel><enclosure url="https://x/9.zip" sparkle:shortVersionString="9.0"/></item>
      <item><sparkle:shortVersionString>1.10.0</sparkle:shortVersionString><enclosure url="https://x/110.zip"/></item>
    </channel></rss>"""
    with mock.patch.object(su, "http_get", return_value=mock.Mock(content=feed)):
        assert su.sparkle_latest("https://feed") == ("1.10.0", "https://x/110.zip")


def baseline_plugin(channels):
    """A plugin stand-in whose baseline() offers channels {app: (label, apply)}."""
    return mock.Mock(spec=["baseline"], baseline=lambda ctx: channels)


@pytest.mark.parametrize(("url", "expect_channel"), [("https://x/claude.dmg", False), (None, True)])
def test_newer_download_beats_baseline_channel(url, expect_channel):
    channel = mock.Mock()
    ctx = su.Ctx({}, [baseline_plugin({"Claude": ("Kandji", channel)})])
    with mock.patch.object(su, "install_app") as install:
        it = su.app_item(fake_app("Claude"), ctx, "3.0", url)
        assert it.status == "update" and it.app == "Claude"
        assert it.note == ("via Kandji" if expect_channel else " (newer than Kandji baseline)")
        it.apply()
    assert channel.called is expect_channel
    assert install.called is not expect_channel


def test_app_item_unknown_and_baseline_managed():
    assert su.app_item(fake_app("X"), su.Ctx({}), None).status == "unknown"
    ctx = su.Ctx({}, [baseline_plugin({"X": ("Kandji", mock.Mock())})])
    assert (su.app_item(fake_app("X"), ctx, None).status, su.app_item(fake_app("X"), ctx, None).note) == ("managed", "Kandji")


def test_ctx_gathers_hooks_once_and_ignores_failing_ones():
    calls = []
    good = mock.Mock(spec=["claims", "APPS"], APPS=["Zoom"], claims=lambda ctx: calls.append(1) or {"Xcode"})
    bad = mock.Mock(spec=["claims"], claims=mock.Mock(side_effect=RuntimeError("boom")))
    ctx = su.Ctx({}, [good, bad])
    assert ctx.claimed() == {"Zoom", "Xcode"} == ctx.claimed()
    assert calls == [1]  # computed on first use only
    assert ctx.baseline("Zoom") is None


def test_skip_apps_makes_any_plugins_app_row_managed():
    rows = [su.Item("Xcode", "26.0", "26.1", "update", app="Xcode", apply=mock.Mock()),
            su.Item("iterm2", "3.5", "3.6", "update", app="iTerm", apply=mock.Mock()),  # a cask row: named by token
            su.Item("jq", "1.7", "1.8", "update", apply=mock.Mock())]
    with mock.patch.object(su, "load_plugins", return_value=([fake_plugin("p", rows)], [])), \
         mock.patch.object(su, "config", return_value={"skip_apps": ["Xcode", "iTerm"]}):
        got = {i.name: (i.status, i.apply is not None) for i in su.check_all()}
    assert got == {"Xcode": ("managed", False), "iterm2": ("managed", False), "jq": ("update", True)}


def test_updates_without_apply_are_manual_and_listed_last():
    rows = [su.Item("Zoom", "6.0", "6.1", "update", "update in-app"),
            su.Item("macOS 27", "26.6", "27.2", "update", "restart; install from System Settings"),
            su.Item("jq", "1.7", "1.8", "update", apply=mock.Mock())]
    with mock.patch.object(su, "load_plugins", return_value=([fake_plugin("p", rows)], [])), \
         mock.patch.object(su, "config", return_value={}):
        items = su.check_all()
    assert {i.name: (i.status, i.level) for i in items} == {
        "Zoom": ("manual", "minor"), "macOS 27": ("manual", "major"), "jq": ("update", "minor")}
    with mock.patch.object(su, "console", su.Console(file=(out := io.StringIO()), width=200)):
        su.manual_steps(items, su.statuses(None), "minor")
    text = out.getvalue()
    assert "1 update(s) to install manually" in text and "p: Zoom 6.0 → 6.1 — update in-app" in text
    assert "macOS 27" not in text  # larger than --level minor
    with mock.patch.object(su, "console", su.Console(file=(out := io.StringIO()), width=200)):
        su.manual_steps(items, {"update"}, "major")
    assert out.getvalue() == ""


def test_brew_undo_removes_new_keg_and_pins(tmp_path):
    cellar = tmp_path / "foo"
    (cellar / "1.0").mkdir(parents=True)
    (cellar / "1.1").mkdir()
    brew = PLUGINS["brew"]
    calls = []
    with mock.patch.object(brew, "out", return_value=str(cellar)), \
         mock.patch.object(brew, "run", side_effect=lambda argv, **kw: calls.append(argv) or mock.Mock(returncode=0)):
        brew.undo({"name": "foo", "keep": ["1.0"]})
    assert [k.name for k in cellar.iterdir()] == ["1.0"]
    assert ["brew", "pin", "foo"] in calls


def test_brew_undo_refuses_without_old_keg(tmp_path):
    (tmp_path / "foo" / "1.1").mkdir(parents=True)
    brew = PLUGINS["brew"]
    with mock.patch.object(brew, "out", return_value=str(tmp_path / "foo")), pytest.raises(RuntimeError):
        brew.undo({"name": "foo", "keep": ["1.0"]})


def test_undo_dispatches_to_plugin():
    with mock.patch.object(PLUGINS["brew"], "undo") as undo:
        su.undo_one({"plugin": "brew", "undo": {"name": "foo", "keep": ["1.0"]}})
    undo.assert_called_once()


KANDJI_LIST = """\x1b[1m
Available Items\x1b[0;0m
00 Install Rosetta for M1
Mac Laptop Firewall
Claude for Desktop (Mac)
Zoom Client for Meetings
Google Chrome
"""


def test_kandji_parse_matches_apps_and_overrides():
    matched, _ = PLUGINS["kandji"].parse(KANDJI_LIST, {"zoom.us": "Zoom Client for Meetings"},
                                         ["Claude", "Claude Code URL Handler", "zoom.us", "Google Chrome", "Firefox"])
    assert matched == {"Claude": "Claude for Desktop (Mac)", "zoom.us": "Zoom Client for Meetings",
                       "Google Chrome": "Google Chrome"}


def test_kandji_skipped_without_root():
    k = PLUGINS["kandji"]
    k.library.cache_clear()
    try:
        with mock.patch.object(k.shutil, "which", return_value="/usr/local/bin/kandji"), \
             mock.patch.object(k.os, "geteuid", return_value=501), mock.patch.object(k, "run") as run:
            [row] = k.check(su.Ctx({}))
            assert k.baseline(su.Ctx({})) == {}
        assert row.status == "unknown" and not run.called
    finally:
        k.library.cache_clear()


def test_check_all_claims_and_only_filter():
    a = fake_plugin("a", [su.Item("one")], APPS=["zoom.us"])
    b = fake_plugin("b", lambda ctx: [su.Item("two", note=",".join(sorted(ctx.claimed())))])
    with mock.patch.object(su, "load_plugins", return_value=([a, b], [])), mock.patch.object(su, "config", return_value={}):
        assert [i.name for i in su.check_all()] == ["one", "two"]
        assert [(i.name, i.note, i.plugin) for i in su.check_all(["b"])] == [("two", "zoom.us", "b")]
        assert [i.name for i in su.check_all(exclude=["a"])] == ["two"]
        a.check.reset_mock()
        su.check_all(only=["b"])
        assert not a.check.called  # unselected plugins aren't checked at all


def test_check_all_leaves_out_opt_in_plugins_unless_asked():
    os_ = fake_plugin("os", [su.Item("macOS 27.3", status="update")], OPT_IN=True)
    with mock.patch.object(su, "load_plugins", return_value=([os_], [])), mock.patch.object(su, "config", return_value={}):
        assert su.check_all(opt_in=False) == []
        assert [i.name for i in su.check_all()] == ["macOS 27.3"]


def test_check_app_runs_for_each_installed_selected_app():
    mod = mock.Mock(spec=["check_app", "APPS", "__name__"], __name__="renovo_plugins.p", APPS=["A", "B", "Gone"],
                    check_app=lambda app, ctx: su.Item(app.name, app.short))
    found = {"A": fake_app("A"), "B": fake_app("B")}
    with mock.patch.object(su, "find_app", found.get):
        assert [i.name for i in su.check_plugin(mod, su.Ctx({}))] == ["A", "B"]
        assert [i.name for i in su.check_plugin(mod, su.Ctx({}, wants=lambda p, n, *_: n == "B"))] == ["B"]


@pytest.mark.parametrize(("hide", "expected", "a_checked"), [
    ([], ["Firefox", "Zoom", "jq"], True),
    (["a:zoom"], ["Firefox", "jq"], True),
    (["*:FIRE*", "b"], ["Zoom"], True),
    ("a", ["jq"], False),  # a bare string works too; a hidden plugin isn't run
])
def test_config_hide(hide, expected, a_checked):
    a = fake_plugin("a", [su.Item("Firefox"), su.Item("Zoom")])
    b = fake_plugin("b", [su.Item("jq")])
    with mock.patch.object(su, "load_plugins", return_value=([a, b], [])), \
         mock.patch.object(su, "config", return_value={"hide": hide}):
        assert sorted(i.name for i in su.check_all()) == expected
    assert a.check.called is a_checked


@pytest.mark.parametrize(("only", "exclude", "plugin", "name", "expected"), [
    ([], [], "brew", "node", True),
    (["brew"], [], "brew", "node", True),
    (["brew"], [], "apps", "Firefox", False),
    (["apps:firefox"], [], "apps", "Firefox", True),
    (["apps:firefox"], [], "apps", "Docker", False),
    (["APPS:Google*"], [], "apps", "Google Chrome", True),
    (["*:docker"], [], "apps", "Docker", True),
    ([], ["brew:node"], "brew", "node", False),
    ([], ["brew:node"], "brew", "uv", True),
    (["brew"], ["brew:py*"], "brew", "python@3.14", False),
])
def test_wants_item(only, exclude, plugin, name, expected):
    assert su.wants_item(plugin, name, su.patterns(only), su.patterns(exclude)) is expected


@pytest.mark.parametrize(("only", "exclude", "plugin", "expected"), [
    (["apps:firefox"], [], "apps", True),   # item-level only still runs the plugin
    (["apps:firefox"], [], "brew", False),
    ([], ["brew:node"], "brew", True),       # item-level except still runs the plugin
    ([], ["brew"], "brew", False),
    ([], ["b*"], "bun", False),
])
def test_wants_plugin(only, exclude, plugin, expected):
    assert su.wants_plugin(plugin, su.patterns(only), su.patterns(exclude)) is expected


def test_apps_plugin_checks_only_selected_unclaimed_apps():
    apps = PLUGINS["apps"]
    installed = [fake_app("Firefox"), fake_app("Zoom"), fake_app("Xcode")]
    ctx = su.Ctx({}, [mock.Mock(spec=["APPS"], APPS=["Xcode"])], wants=lambda p, n, *_: n != "Zoom")
    with mock.patch.object(apps, "apps", return_value=installed), mock.patch.object(apps, "cask_for", return_value=None):
        assert [i.name for i in apps.check(ctx)] == ["Firefox"]


@pytest.mark.parametrize(("argv", "shown"), [
    (["check", "--status", "EOL"], {"eol"}),
    (["--status", "eol", "update"], {"eol", "update"}),
    (["check"], set(su.STYLE) - {"ok", "managed"}),
    (["--status", "all"], set(su.STYLE)),
])
def test_status_filter(argv, shown):
    m = run_main(*argv, cfg={})
    assert m.show.call_args[0][2] == shown == m.check_all.call_args[0][2]


def test_status_rejects_unknown_value():
    with mock.patch.object(su.sys, "argv", ["renovo", "check", "--status", "bogus"]), pytest.raises(SystemExit):
        su.main()


@pytest.mark.parametrize("argv", [
    ["--only", "brew", "apps:x"], ["check", "--only", "brew", "--only", "apps:x"],
    ["apply", "--only", "brew", "apps:x"], ["--only", "brew", "apps:x", "apply"],
    ["--only", "brew", "--only", "apps:x", "check"], ["--only", "brew", "apps:x", "apply", "--yes"],
])
def test_only_parses_anywhere(argv):
    with mock.patch.object(su, "cmd_apply") as apply:
        m = run_main(*argv)
    assert (apply.call_args[0][0].only if apply.called else m.check_all.call_args[0][0]) == ["brew", "apps:x"]


def test_progress_tracks_running_and_done():
    seen = []
    with su.Progress(2) as prog:
        prog.status = mock.Mock(update=lambda line: seen.append(line.plain))
        assert prog.track("brew", lambda x: x * 2, 21) == 42
        with pytest.raises(ValueError):
            prog.track("apps", mock.Mock(side_effect=ValueError))
    assert seen == ["Checking (0/2) brew...", "Checking (1/2) ...", "Checking (1/2) apps...", "Checking (2/2) ..."]


@pytest.mark.parametrize(("flag", "cfg", "expected"), [
    (None, {}, set(su.STYLE) - {"ok", "managed"}),
    (["ok", "UPDATE"], {}, {"ok", "update"}),
    (["all"], {}, set(su.STYLE)),
    (None, {"status": ["all"]}, set(su.STYLE)),
    (None, {"status": ["eol"]}, {"eol"}),
    (["error"], {"status": ["all"]}, {"error"}),  # the flag wins over config
])
def test_statuses(flag, cfg, expected):
    with mock.patch.object(su, "config", return_value=cfg):
        assert su.statuses(flag) == expected


def test_statuses_rejects_bad_config():
    with mock.patch.object(su, "config", return_value={"status": ["bogus"]}), pytest.raises(SystemExit, match="bogus"):
        su.statuses(None)


def test_show_counts_everything_but_hides_unselected_rows():
    items = [su.Item("jq", "1.7", "1.8", "update", plugin="brew"), su.Item("Firefox", "145", "145", plugin="apps")]
    with mock.patch.object(su, "console", su.Console(file=(out := io.StringIO()), width=120)):
        su.show(items, "t", {"update"})
    text = out.getvalue()
    assert "ok 1" in text and "total 2" in text and "Firefox" not in text and "1 ok row(s) hidden" in text


@pytest.mark.parametrize(("current", "latest", "expected"), [
    ("1.7.1", "2.0.0", "major"),
    ("155.0.8059.85", "156.0.8078.48", "major"),
    ("1.7.1", "1.8.0", "minor"),
    ("3.14.0", "3.14.1", "patch"),
    ("7.2.2.88465", "7.2.2.88470", "patch"),
    ("8.0.2 (build 6302)", "10.0.1,6570", "major"),
    ("1.4", "1.17.2", "minor"),  # shared prefix only
    ("26.10.0", "26.10.0.1", "patch"),  # added component
    ("1.2", "1.2.0", None),  # a trailing zero is the same version
    ("1.17.0_1", "1.17.0_2", "patch"),  # Homebrew revision
    ("1.17.0_2", "1.17.0_1", None),
    ("Build 4200", "4215", None),  # a lone build number
    ("2024.10.1", "2024.11.0", None),  # date-like
    ("1.8.0", "1.7.1", None),
    ("1.0", "1.0", None),
    ("1.0", "latest", None),
])
def test_bump(current, latest, expected):
    assert su.bump(current, latest) == expected


def test_item_level_only_for_updates():
    assert su.Item("jq", "1.7", "1.8", "update").level == "minor"
    assert su.Item("x", "4200", "4215", "update").level == "?"
    assert su.Item("jq", "1.7", "1.8", "pinned").level is None
    assert su.Item("jq", "1.7", "1.8", "update").to_json()["level"] == "minor"


@pytest.mark.parametrize(("level", "expected"), [
    ("major", {"a", "b", "c", "d", "ok"}),
    ("minor", {"b", "c", "ok"}),
    ("patch", {"c", "ok"}),
])
def test_within(level, expected):
    items = [su.Item("a", "1.0", "2.0", "update"), su.Item("b", "1.0", "1.1", "update"),
             su.Item("c", "1.0.0", "1.0.1", "update"), su.Item("d", "4200", "4215", "update"), su.Item("ok", "1.0", "1.0")]
    assert {i.name for i in items if su.within(i, level)} == expected


@pytest.mark.parametrize(("flag", "cfg", "expected"), [
    (None, {}, "major"), ("patch", {}, "patch"), (None, {"level": "Minor"}, "minor"), ("major", {"level": "patch"}, "major"),
])
def test_limit(flag, cfg, expected):
    with mock.patch.object(su, "config", return_value=cfg):
        assert su.limit(flag) == expected


def test_limit_rejects_bad_config():
    with mock.patch.object(su, "config", return_value={"level": "huge"}), pytest.raises(SystemExit, match="huge"):
        su.limit(None)


@pytest.mark.parametrize(("argv", "level"), [
    (["check"], "major"), (["--level", "MINOR"], "minor"), (["check", "--level", "patch"], "patch"),
])
def test_level_flag(argv, level):
    assert run_main(*argv, cfg={}).show.call_args[0][3] == level


def test_show_level_column_and_hides_larger_updates():
    items = [su.Item("jq", "1.7.1", "1.8.0", "update", plugin="brew"), su.Item("node", "20.1", "22.0", "update", plugin="brew")]
    with mock.patch.object(su, "console", su.Console(file=(out := io.StringIO()), width=120)):
        su.show(items, "t", {"update"}, "minor")
    text = out.getvalue()
    assert "Level" in text and "minor" in text and "node" not in text and "1 update(s) larger than minor hidden" in text


def test_apply_skips_updates_above_level():
    big, small = su.Item("a", "1.0", "2.0", "update", apply=mock.Mock()), su.Item("b", "1.0.0", "1.0.1", "update", apply=mock.Mock())
    args = mock.Mock(yes=True, skip_running=None, status=None, level="patch", only=None, exclude=None, os=False)
    with mock.patch.object(su, "check_all", return_value=[big, small]), mock.patch.object(su, "config", return_value={}), \
         mock.patch.object(su, "show"), mock.patch.object(su, "hosting", return_value=[]), \
         mock.patch.object(su, "confirm", return_value=False), mock.patch.object(su, "console") as console:
        su.cmd_apply(args)
    assert "Will update 1 item(s):[/] b" in console.print.call_args[0][0]


def test_apply_runs_restarting_updates_last():
    rows = [su.Item("macOS 26", "26.6", "26.7", "update", restart=True, plugin="macos", apply=mock.Mock()),
            su.Item("Safari", "27.0", "27.2", "update", plugin="macos", apply=mock.Mock()),
            su.Item("Security Response", "1", "2", "update", restart=True, plugin="macos", apply=mock.Mock()),
            su.Item("jq", "1.7", "1.8", "update", plugin="brew", apply=mock.Mock())]
    args = mock.Mock(yes=True, skip_running=None, status=None, level=None, only=None, exclude=None, os=True)
    with mock.patch.object(su, "check_all", return_value=rows), mock.patch.object(su, "config", return_value={}), \
         mock.patch.object(su, "show"), mock.patch.object(su, "hosting", return_value=[]), \
         mock.patch.object(su, "confirm", return_value=False), mock.patch.object(su, "console") as console:
        su.cmd_apply(args)
    assert any("Will update 4 item(s):[/] Safari, jq, macOS 26, Security Response" in c[0][0] for c in console.print.call_args_list)
    assert [i.name for i in rows if i.restart] == ["Security Response"]  # one restart, after both install


def test_check_all_lists_everything_only_when_ok_shown():
    seen = []
    plugin = fake_plugin("p", lambda ctx: seen.append(ctx.list_all) or [])
    with mock.patch.object(su, "load_plugins", return_value=([plugin], [])), mock.patch.object(su, "config", return_value={}):
        su.check_all(shown={"update"})
        su.check_all(shown={"ok", "update"})
    assert seen == [False, True]


def test_brew_all_adds_up_to_date_installs():
    brew = PLUGINS["brew"]
    outputs = {"--json=v2": '{"formulae": [{"name": "jq", "installed_versions": ["1.7"], "current_version": "1.8", "pinned": false}]}',
               "--formula": "jq 1.7\nargocd 3.5.6 3.4.2", "--cask": "firefox 158.0.1"}
    fake_out = lambda argv: next(v for k, v in outputs.items() if k in argv)
    with mock.patch.object(brew.shutil, "which", return_value="/opt/homebrew/bin/brew"), mock.patch.object(brew, "run"), \
         mock.patch.object(brew, "out", side_effect=fake_out):
        rows = {i.name: (i.current, i.status, i.note) for i in brew.check(su.Ctx({}, list_all=True))}
        assert [i.name for i in brew.check(su.Ctx({}))] == ["jq"]
    assert rows == {"jq": ("1.7", "update", ""), "argocd": ("3.5.6", "ok", ""), "firefox": ("158.0.1", "ok", "cask")}


def test_brew_cask_rows_name_their_app_and_skip_auto_update():
    brew = PLUGINS["brew"]
    data = '{"casks": [{"name": "iterm2", "installed_versions": ["3.5"], "current_version": "3.6"}]}'
    with mock.patch.object(brew.shutil, "which", return_value="/opt/homebrew/bin/brew"), mock.patch.object(brew, "run") as run, \
         mock.patch.object(brew, "out", return_value=data), \
         mock.patch.object(brew, "installed_casks", return_value={"iterm2": ["iTerm"]}):
        [row] = brew.check(su.Ctx({}))
        row.apply()
    assert row.app == "iTerm" and run.call_args[1]["env"] == {"HOMEBREW_NO_AUTO_UPDATE": "1"}


def test_uv_all_lists_installed_tools():
    uv = PLUGINS["uv"]
    with mock.patch.object(uv.shutil, "which", return_value="/bin/uv"), \
         mock.patch.object(uv, "out", side_effect=lambda argv: "" if "--outdated" in argv else "ruff v0.6.9\n- ruff\n"):
        assert [(i.name, i.current, i.status) for i in uv.check(su.Ctx({}, list_all=True))] == [("ruff", "0.6.9", "ok")]


def test_summary_counts_statuses():
    items = [su.Item("1"), su.Item("2", status="update"), su.Item("3", status="update")]
    s = su.summary(items)
    assert "ok 1" in s and "update 2" in s and "total 3" in s and "error" not in s
    assert su.summary([]) == "total 0"


@pytest.mark.parametrize(("args", "output", "regex", "expected"), [
    ((), "bun 1.2.3\n", None, "1.2.3"),
    (("version",), "acli version 1.3.42-stable", r"acli version (\S+)", "1.3.42-stable"),
    ((), "no version here", None, None),
])
def test_cli_version(args, output, regex, expected):
    with mock.patch.object(su, "out", return_value=output) as out:
        assert su.cli_version("/bin/x", *args, **({"regex": regex} if regex else {})) == expected
    assert out.call_args[0][0] == ["/bin/x", *(args or ["--version"])]


def test_parallel_keeps_order():
    assert su.parallel(lambda: time.sleep(0.05) or 1, lambda: 2) == [1, 2]


# ---------- applying ----------

def test_as_invoker_under_sudo():
    with mock.patch.object(su, "SUDO_USER", "troy"), mock.patch.object(su.os, "geteuid", return_value=0), \
         mock.patch.dict(su.os.environ, {"PATH": "/p"}):
        assert su.as_invoker(["sudo", "kandji", "library"], {}) == ["kandji", "library"]
        assert su.as_invoker(["brew", "upgrade"], {"X": "1"}) == \
            ["sudo", "--preserve-env=X", "-u", "troy", "-H", "env", "PATH=/p", "brew", "upgrade"]
        assert su.as_invoker(["brew", "upgrade"], {}) == ["sudo", "-u", "troy", "-H", "env", "PATH=/p", "brew", "upgrade"]


def test_as_invoker_without_sudo():
    with mock.patch.object(su, "SUDO_USER", None), mock.patch.object(su.os, "geteuid", return_value=501):
        assert su.as_invoker(["sudo", "installer"], {}) == ["sudo", "installer"]
        assert su.as_invoker(["brew", "upgrade"], {}) == ["brew", "upgrade"]


@pytest.mark.parametrize(("check", "verbose", "line", "printed"), [
    (True, False, "two", []),          # install command: latest line on the activity line
    (False, False, "", []),            # quiet probe: nothing shown
    (True, True, "", ["one", "two"]),  # --verbose: full output printed above the line
])
def test_run_while_applying(check, verbose, line, printed):
    with mock.patch.object(su.console, "print") as cprint, applying("brew: jq", verbose) as a:
        cprint.reset_mock()  # drop verbose mode's heading
        p = su.run("echo err >&2; sleep 0.2; printf 'one\\ntwo\\n'", shell=True, check=check)
    assert (p.returncode, p.stdout, p.stderr) == (0, "one\ntwo\n", "err\n")
    assert a.line == line
    assert [c.args[0].plain for c in cprint.call_args_list] == (["err", *printed] if verbose else [])


@pytest.mark.parametrize(("result", "verbose", "expected"), [
    ("applied", False, "✓ brew: jq 1.7 → 1.8  (0:04)"),
    ("failed: boom", False, "✗ brew: jq 1.7 → 1.8  (0:04)\n    failed: boom"),
    ("applied", True, "  ✓ applied (0:04)"),
    ("failed: boom", True, "  ✗ failed: boom (0:04)"),
])
def test_result_line(result, verbose, expected):
    a = su.Activity("brew: jq 1.7 → 1.8", verbose)
    a.start -= 4
    assert a.result_line(result).plain == expected


def test_headings_align_columns():
    items = [su.Item("jq", "1.7.1", "1.8.0", plugin="brew"), su.Item("Visual Studio Code", "1.105.0", "1.106.2", plugin="apps")]
    assert su.headings(items) == ("  Item                      Current   Latest     Time",
                                  ["brew: jq                  1.7.1   → 1.8.0  ",
                                   "apps: Visual Studio Code  1.105.0 → 1.106.2"])
    # Header labels widen short version columns.
    assert su.headings([su.Item("jq", "1", "2", plugin="b")]) == ("  Item   Current   Latest    Time",
                                                                  ["b: jq  1       → 2     "])


def test_host_apps_walks_parent_bundles():
    ps = """\
1 0 /sbin/launchd
10 1 /Applications/Visual Studio Code.app/Contents/MacOS/Electron
20 10 /Applications/Visual Studio Code.app/Contents/Frameworks/Code Helper (Plugin).app/Contents/MacOS/Code Helper
30 20 /bin/zsh
40 30 python3
50 1 /Applications/Ghostty.app/Contents/MacOS/ghostty"""  # Ghostty: running, but not an ancestor
    with mock.patch.object(su.subprocess, "run", return_value=mock.Mock(stdout=ps)), \
         mock.patch.object(su.os, "getpid", return_value=40):
        assert su.host_apps() == {"Visual Studio Code"}


def test_hosting_matches_the_app_a_row_updates():
    app, cask, other = (su.Item("iTerm", plugin="apps", app="iTerm"), su.Item("iterm2", note="cask", plugin="brew", app="iTerm"),
                        su.Item("jq", plugin="brew"))
    with mock.patch.object(su, "host_apps", return_value={"iTerm"}):
        assert su.hosting([app, cask, other]) == [(app, "iTerm"), (cask, "iTerm")]


@pytest.mark.parametrize(("running", "expected"), [(["true", "false"], True), (["true"] * 9, su.Skip)])
def test_quit_app_waits_then_skips(running, expected):
    clock, zoom = iter(range(100)), fake_app("Zoom", bundle_id="us.zoom.xos")
    with mock.patch.object(su, "out", side_effect=running), mock.patch.object(su, "run") as run, \
         mock.patch.object(su, "processes", return_value={}), \
         mock.patch.object(su, "config", return_value={"quit_timeout": 3}), mock.patch.object(su.time, "sleep"), \
         mock.patch.object(su.time, "monotonic", side_effect=lambda: next(clock)):
        if expected is su.Skip:
            with pytest.raises(su.Skip, match="did not quit within 0:03"):
                su.quit_app(zoom)
        else:
            assert su.quit_app(zoom) is True
    assert "ignoring application responses" in run.call_args[0][0]


def test_quit_app_polls_the_apps_processes_without_osascript():
    zoom = fake_app("Zoom", bundle_id="us.zoom.xos")
    procs = {77: (1, "/Applications/Zoom.app/Contents/MacOS/zoom.us"), 78: (1, "/bin/zsh")}
    with mock.patch.object(su, "out", return_value="true") as out, mock.patch.object(su, "run"), \
         mock.patch.object(su, "processes", return_value=procs), mock.patch.object(su, "alive", side_effect=[True, False]) as alive, \
         mock.patch.object(su, "config", return_value={}), mock.patch.object(su.time, "sleep"):
        assert su.quit_app(zoom) is True
    out.assert_not_called()  # the process table already says it's running
    assert [c.args for c in alive.call_args_list] == [(77,), (77,)]


def test_quit_app_skip_running_never_asks_to_quit():
    with mock.patch.object(su, "out", return_value="true"), mock.patch.object(su, "run") as run, \
         mock.patch.object(su, "SKIP_RUNNING", True), pytest.raises(su.Skip, match="running"):
        su.quit_app(fake_app("Zoom", bundle_id="us.zoom.xos"))
    run.assert_not_called()


@pytest.mark.parametrize(("flag", "expected"), [([], None), (["--skip-running"], True), (["--no-skip-running"], False)])
def test_skip_running_flag(flag, expected):
    with mock.patch.object(su, "cmd_apply") as apply:
        run_main("apply", *flag)
    assert apply.call_args[0][0].skip_running is expected


@pytest.mark.parametrize(("flag", "cfg", "expected"), [(None, {"skip_running": True}, True), (False, {"skip_running": True}, False)])
def test_apply_resolves_skip_running_without_touching_config(flag, cfg, expected, monkeypatch):
    monkeypatch.setattr(su, "SKIP_RUNNING", None)  # restored after the test
    args = mock.Mock(yes=True, skip_running=flag, status=None, level=None, only=None, exclude=None, os=False)
    with mock.patch.object(su, "check_all", return_value=[]), mock.patch.object(su, "config", return_value=cfg), \
         mock.patch.object(su, "show"):
        su.cmd_apply(args)
    assert su.SKIP_RUNNING is expected and cfg == {"skip_running": True}


def test_quit_app_skips_on_s_key():
    with mock.patch.object(su, "out", return_value="true"), mock.patch.object(su, "run"), \
         mock.patch.object(su, "processes", return_value={}), \
         mock.patch.object(su, "config", return_value={}), applying() as a, pytest.raises(su.Skip, match="S pressed"):
        threading.Timer(0.2, a.request_skip).start()
        su.quit_app(fake_app("Zoom", bundle_id="us.zoom.xos"))


def test_s_stops_the_running_command_and_its_children():
    with applying("brew: jq") as a:
        threading.Timer(0.3, a.request_skip).start()
        t0 = time.monotonic()
        with pytest.raises(su.Skip, match="S pressed"):
            su.run("sleep 30; echo late", shell=True, check=True)  # bash -c: sleep is a child bash won't signal
        assert time.monotonic() - t0 < 5
        assert su.run(["echo", "cleanup"]).stdout == "cleanup\n"  # commands after the skip (finally blocks) still run


def test_s_between_commands_stops_the_next_one():
    with applying("brew: jq") as a:
        a.request_skip()
        with pytest.raises(su.Skip):
            su.run(["sleep", "30"])


def test_unskippable_step_ignores_s():
    with applying() as a, su.unskippable("replacing Zoom.app"):
        threading.Timer(0.1, a.request_skip).start()
        assert su.run("sleep 0.4; echo done", shell=True).stdout == "done\n"
        assert "can't skip while replacing Zoom.app" in a.line


def test_s_just_before_unskippable_step_skips_it():
    body = mock.Mock()
    with applying() as a, pytest.raises(su.Skip):
        a.request_skip()
        with su.unskippable("installing the package"):
            body()
    body.assert_not_called()


def test_download_stops_on_s(tmp_path):
    with mock.patch.object(su, "http_get", return_value=fake_response([b"x"] * 3, url="https://x/y.zip")), \
         applying() as a, pytest.raises(su.Skip):
        a.request_skip()
        su.download("https://x/y.zip", tmp_path / "d")


def test_paused_redraws_with_a_fresh_live():
    with mock.patch.object(su, "Live", side_effect=lambda *a, **k: mock.Mock()) as live, su.activity("apps: Firefox") as a:
        first = a.live
        with a.paused():
            first.stop.assert_called_once()
        assert live.call_count == 2 and a.live is not first  # restarting `first` would erase the prompt above it
        a.live.start.assert_called_once()


def test_result_line_fits_width_but_keeps_reason():
    a = su.Activity("apps: " + "x" * 100)
    with mock.patch.object(su, "console", su.Console(width=40)):
        first, reason = a.result_line("failed: " + "y" * 60).plain.split("\n")
    assert len(first) == 40 and first.endswith("…")
    assert reason == "    failed: " + "y" * 60


def test_activity_shows_heading_unless_verbose():
    def render(a):
        c = su.Console(width=80, record=True, file=io.StringIO())
        c.print(a)
        return c.export_text().splitlines()
    assert render(su.Activity("brew: jq"))[0] == "→ brew: jq"
    assert len(render(su.Activity("brew: jq", verbose=True))) == 1


def test_download_reports_progress(tmp_path):
    lines = []
    with mock.patch.object(su, "http_get", return_value=fake_response([b"ab", b"cd"], {"Content-Length": "4"})), \
         mock.patch.object(su, "step", lines.append):
        su.download("https://x", tmp_path / "f")
    assert lines[-1].startswith("downloading " + "━" * 20 + " 0.0/0.0 MB")


@pytest.mark.parametrize(("answer", "installs"), [("y", True), ("n", False)])
def test_offer_helpers_prompts_for_missing(answer, installs):
    with mock.patch.object(su.shutil, "which", side_effect=lambda n: None if n == "mas" else f"/bin/{n}"), \
         mock.patch.object(su.sys.stdin, "isatty", return_value=True), \
         mock.patch.object(su.Console, "input", return_value=answer), mock.patch.object(su, "run") as run:
        su.offer_helpers()
    assert run.called is installs


@pytest.mark.parametrize(("argv", "offered"), [
    (["--ignore-missing", "check"], False), (["check", "--ignore-missing"], False), (["apply", "--ignore-missing"], False),
    (["check"], True),
])
def test_ignore_missing_flag_parses_before_and_after_subcommand(argv, offered):
    with mock.patch.object(su, "cmd_apply"):
        assert run_main(*argv).offer.called is offered


@pytest.mark.parametrize(("cached", "validated"), [(True, True), (False, True), (False, False)])
def test_sudo_never_prompts_under_the_live_line(cached, validated):
    """sudo -n true says whether sudo would prompt; only then is the password asked, with the live line paused."""
    seen, asked, real = [], [], su.subprocess.Popen

    def fake_run(cmd, **kw):
        if cmd[:2] == ["sudo", "-v"]:
            asked.append(cmd)
            return mock.Mock(returncode=0 if validated else 1)
        return mock.Mock(returncode=0 if cached else 1)  # sudo -n true
    with mock.patch.object(su.os, "geteuid", return_value=501), applying(), \
         mock.patch.object(su.subprocess, "run", side_effect=fake_run), \
         mock.patch.object(su.subprocess, "Popen", side_effect=lambda cmd, **kw: seen.append(cmd) or real(["true"], **kw)):
        if validated:
            su.run(["sudo", "rm", "-rf", "/x"], check=True)
        else:
            with pytest.raises(RuntimeError, match="sudo authentication failed"):
                su.run(["sudo", "rm", "-rf", "/x"], check=True)
    assert seen == ([["sudo", "-n", "rm", "-rf", "/x"]] if validated else [])
    assert bool(asked) is not cached


def replace_into(tmp_path, name, src, owner_uid=None):
    """replace_app for an installed tmp_path/name.app from src, with every command recorded; returns (app, calls)."""
    (tmp_path / f"{name}.app").mkdir(exist_ok=True)
    app, calls = fake_app(name), []
    app.path = tmp_path / f"{name}.app"
    with mock.patch.object(su, "INVOKER_UID", app.path.stat().st_uid if owner_uid is None else owner_uid), \
         mock.patch.object(su, "team_id", return_value="T"), mock.patch.object(su, "quit_app", return_value=False), \
         mock.patch.object(su, "run", side_effect=record_run(calls)):
        su.replace_app(app, src)
    return app, calls


@pytest.mark.parametrize("root_owned", [True, False])
def test_replace_app_keeps_owner_and_uses_sudo_only_when_needed(tmp_path, root_owned):
    (src := tmp_path / "src" / "Zoom.app").mkdir(parents=True)
    (tmp_path / "Zoom.app").mkdir()
    st = (tmp_path / "Zoom.app").stat()
    app, calls = replace_into(tmp_path, "Zoom", src.parent, owner_uid=st.st_uid + 1 if root_owned else None)
    swaps = [c for c in calls if c[0] not in ("codesign", "xattr")]
    sudo = ["sudo"] if root_owned else []
    assert [c[len(sudo):len(sudo) + 1] for c in swaps] == [["mv"], ["mv"], *([["chown"]] if root_owned else []), ["rm"]]
    assert all(c[:len(sudo)] == sudo for c in swaps)
    if root_owned:
        assert swaps[2][-2:] == [f"{st.st_uid}:{st.st_gid}", str(app.path)]


def test_replace_app_strips_finder_info_before_verifying_and_moves_app(tmp_path):
    (new := tmp_path / "work" / "x" / "Zen.app").mkdir(parents=True)
    app, calls = replace_into(tmp_path, "Zen", new.parent)
    assert calls[:2] == [["xattr", "-dr", "com.apple.FinderInfo", str(new)],
                         ["codesign", "--verify", "--deep", "--strict", str(new)]]
    assert ["mv", str(new), str(app.path)] in calls


# ---------- downloads and installs ----------

def test_install_app_copies_dmg_contents_to_work_dir(tmp_path):
    work, calls, mnt = su.CACHE / "work" / "Zen", [], tmp_path / "mnt"
    for d in ("Zen.app", ".Trashes", ".fseventsd"):
        (mnt / d).mkdir(parents=True)
    (mnt / "Applications").symlink_to("/Applications")
    with mock.patch.object(su, "download", side_effect=fake_download("Zen.dmg", b"img")), mock.patch.object(su, "sniff", return_value="dmg"), \
         mock.patch.object(su, "mounted", return_value=contextlib.nullcontext(mnt)), \
         mock.patch.object(su, "run", side_effect=record_run(calls)), mock.patch.object(su, "replace_app") as replace:
        su.install_app(fake_app("Zen"), "https://x", None)
    assert [c for c in calls if c[0] == "ditto"] == [["ditto", str(mnt / "Zen.app"), str(work / "x" / "Zen.app")]]
    replace.assert_called_once_with(mock.ANY, work / "x")


def test_install_app_gives_the_work_dir_to_the_invoking_user_under_sudo(monkeypatch):
    monkeypatch.setattr(su, "SUDO_USER", "someone")
    work, owned = su.CACHE / "work" / "Zen", []
    with mock.patch.object(su, "download", side_effect=fake_download("Zen.zip", b"zip")), mock.patch.object(su, "sniff", return_value="zip"), \
         mock.patch.object(su, "run"), mock.patch.object(su, "replace_app"), \
         mock.patch.object(su.os, "chown", side_effect=lambda d, uid, gid: owned.append((d, uid))):
        su.install_app(fake_app("Zen"), "https://x", None)
    assert owned == [(work, su.INVOKER_UID), (work / "x", su.INVOKER_UID)]

def test_casks_index_installed_name_and_flags(tmp_path):
    data = [
        {"token": "backblaze-restore", "version": "10.0.3", "artifacts": [
            {"app": ["BackblazeRestore.app", {"target": "Backblaze Restore.app"}]}]},
        {"token": "backblaze", "version": "10.0.4", "auto_updates": True, "artifacts": [
            {"installer": [{"manual": "Backblaze Installer.app"}]}]},
        {"token": "jq-app", "version": "1.0", "artifacts": [{"app": ["Jq.app"]}]},
    ]
    (tmp_path / "cask.json").write_text(su.json.dumps(data))
    with mock.patch.object(su, "CACHE", tmp_path):
        idx = su.casks.__wrapped__()
    assert "app:BackblazeRestore" not in idx and idx["app:Backblaze Restore"]["token"] == "backblaze-restore"
    assert idx["token:backblaze-restore"]["apps"] == ["Backblaze Restore"]
    assert idx["token:backblaze"]["manual"] and idx["token:backblaze"]["auto_updates"]
    assert not idx["app:Jq"]["manual"]


@pytest.mark.parametrize(("status", "rewritten"), [(304, False), (200, True)])
def test_casks_refetches_only_when_changed(tmp_path, status, rewritten):
    (f := tmp_path / "cask.json").write_text("[]")
    (tmp_path / "cask.etag").write_text('"v1"')
    old = time.time() - 7 * 3600
    su.os.utime(f, (old, old))
    r = mock.Mock(status_code=status, content=b'[{"token": "x", "version": "1"}]', headers={"ETag": '"v2"'})
    with mock.patch.object(su, "CACHE", tmp_path), mock.patch.object(su, "http_get", return_value=r) as get:
        idx = su.casks.__wrapped__()
    assert get.call_args[1]["headers"] == {"If-None-Match": '"v1"'}
    assert ("token:x" in idx) is rewritten and f.stat().st_mtime > old
    assert (tmp_path / "cask.etag").read_text() == ('"v2"' if rewritten else '"v1"')


@pytest.mark.parametrize(("cask", "cfg", "applies", "note"), [
    ({"manual": True}, {}, False, "cask:x (vendor installer); update in-app"),
    ({"auto_updates": True}, {}, True, "cask:x"),
    ({"auto_updates": True}, {"skip_auto_updating": True}, False, "cask:x; updates itself (skip_auto_updating)"),
])
def test_cask_item_report_only_cases(cask, cfg, applies, note):
    it = su.cask_item(fake_app("X", "1.0"), su.Ctx(cfg), {"token": "x", "version": "2.0", "url": "https://x", **cask})
    assert (it.status, bool(it.apply), it.note) == ("update", applies, note)


@pytest.mark.parametrize(("restore_v", "status", "note"), [
    ("9.2.2", "managed", "updated with Backblaze 9.2.2"),
    ("10.0.4", "update", "differs from Backblaze 9.2.2; rerun Backblaze's installer"),
])
def test_backblaze_reports_client_and_manages_restore(restore_v, status, note):
    bb = PLUGINS["backblaze"]
    found = {"Backblaze": fake_app("Backblaze", "9.2.2"), "BackblazeRestore": fake_app("BackblazeRestore", restore_v)}
    cask = {"token": "backblaze", "version": "10.0.4", "url": "https://x", "manual": True}
    with mock.patch.object(bb, "find_app", found.get), mock.patch.object(bb, "casks", return_value={"token:backblaze": cask}):
        client, restore = bb.check(su.Ctx({}))
    assert (client.status, client.apply, client.latest) == ("update", None, "10.0.4")
    assert (restore.status, restore.note, restore.apply) == (status, note, None)
    assert {"Backblaze", "BackblazeRestore"} <= set(bb.APPS)


def test_follows_without_parent():
    it = su.follows(fake_app("Google Docs"), su.Ctx({}), None, "Google Drive")
    assert (it.status, it.note) == ("unknown", "Google Drive not installed")


def test_install_app_adds_the_missing_pkg_extension():
    seen = []
    with mock.patch.object(su, "download", side_effect=fake_download()), \
         mock.patch.object(su, "install_pkg", side_effect=lambda p: seen.append((p, p.exists()))):
        su.install_app(fake_app("Outlook"), "https://x", None)
    assert seen == [(su.DOWNLOADS / "Outlook" / "Outlook.pkg", True)]


@pytest.mark.parametrize(("disposition", "final_url", "name"), [
    ('attachment; filename="TG Pro 2.105.dmg"', "https://cdn/x?sig=1", "TG Pro 2.105.dmg"),
    ("attachment; filename*=UTF-8''Zen%20Browser.dmg", "https://cdn/x", "Zen Browser.dmg"),
    ("", "https://www.tunabellysoftware.com/resources/TG%20Pro%202.105.dmg", "TG Pro 2.105.dmg"),
    ('attachment; filename="../../evil.pkg"', "https://cdn/x", "evil.pkg"),
    ("", "https://go.microsoft.com/fwlink/", "Outlook"),
    ('attachment; filename=".hidden"', "https://cdn/", "Outlook"),
])
def test_download_name(disposition, final_url, name):
    r = mock.Mock(headers={"Content-Disposition": disposition} if disposition else {}, url=final_url)
    assert su.download_name(r, "Outlook") == name


def test_download_names_file_from_response(tmp_path):
    with mock.patch.object(su, "http_get", return_value=fake_response([b"PK"], url="https://x/files/App%201.2.zip")), \
         mock.patch.object(su, "step"):
        f, _ = su.download("https://x/latest", tmp_path / "work", fallback="App")
    assert f == tmp_path / "work" / "App 1.2.zip" and f.read_bytes() == b"PK"


def test_failed_install_keeps_download_for_the_next_run():
    calls = []
    work = su.CACHE / "work" / "Outlook"
    install = mock.Mock(side_effect=[RuntimeError("installer failed"), None])
    with mock.patch.object(su, "download", side_effect=fake_download("Outlook_Installer.pkg", calls=calls)), \
         mock.patch.object(su, "install_pkg", install), mock.patch.object(su, "step"):
        with pytest.raises(RuntimeError):
            su.install_app(fake_app("Outlook"), "https://x/o.pkg", "abc")
        assert (su.DOWNLOADS / "Outlook" / "Outlook_Installer.pkg").exists() and not work.exists()
        su.install_app(fake_app("Outlook"), "https://x/o.pkg", "abc")  # retry reuses the kept file
    assert calls == ["https://x/o.pkg"] and install.call_count == 2
    assert not (su.DOWNLOADS / "Outlook").exists()  # installed: the kept download is gone


def kept(key, file, meta):
    """A finished download of `file` kept in DOWNLOADS/key from an earlier run, recorded with meta (None: unrecorded)."""
    (d := su.DOWNLOADS / key).mkdir(parents=True)
    (d / file).write_bytes(b"xar!old")
    if meta:
        (d / ".fetched.json").write_text(su.json.dumps({**meta, "file": file}))


@pytest.mark.parametrize(("meta", "redownloads"), [
    ({"url": "https://x/o.pkg", "sha256": "abc"}, False),
    ({"url": "https://x/old.pkg", "sha256": "abc"}, True),  # a newer version
    ({"url": "https://x/o.pkg", "sha256": "def"}, True),
    (None, True),  # no record: the earlier download never finished
])
def test_fetch_reuses_only_a_finished_download_of_the_same_url(meta, redownloads):
    kept("Outlook", "o.pkg", meta and {**meta, "kind": "pkg"})
    with mock.patch.object(su, "download", side_effect=fake_download("o.pkg", b"xar!new")) as dl, mock.patch.object(su, "step"):
        f, kind = su.fetch("https://x/o.pkg", "Outlook", "abc")
    assert (dl.called, f.read_bytes(), kind) == (redownloads, b"xar!new" if redownloads else b"xar!old", "pkg")


def test_prune_downloads_drops_only_old_entries():
    old, new = su.DOWNLOADS / "Old", su.DOWNLOADS / "New"
    old.mkdir(parents=True), new.mkdir()
    t = su.time.time() - (su.DOWNLOAD_MAX_AGE_DAYS + 1) * 86400
    su.os.utime(old, (t, t))
    su.prune_downloads()
    assert not old.exists() and new.exists()


def tarball(member, data):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        info = tarfile.TarInfo(member)
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.mark.parametrize(("payload", "member"), [(b"\xcf\xfa\xed\xfenew", None), (tarball("acli_1.3/acli", b"new"), "*/acli")])
def test_install_binary_swaps_in_the_new_executable(tmp_path, payload, member):
    (path := tmp_path / "bin" / "tool").parent.mkdir()
    path.write_bytes(b"old")
    with mock.patch.object(su, "download", side_effect=fake_download("dl", payload)), mock.patch.object(su, "SUDO_USER", None):
        su.install_binary("https://x/tool", path, member=member)
    assert path.read_bytes().endswith(b"new") and path.stat().st_mode & 0o111
    assert not path.with_name("tool.new").exists() and not (su.DOWNLOADS / "tool").exists()


def test_install_binary_failure_keeps_the_old_one(tmp_path):
    (path := tmp_path / "tool").write_bytes(b"old")
    with mock.patch.object(su, "download", side_effect=fake_download("dl", tarball("x/other", b"new"))), \
         pytest.raises(RuntimeError, match="no \\*/tool"):
        su.install_binary("https://x/tool", path, member="*/tool")
    assert path.read_bytes() == b"old"


@pytest.mark.parametrize(("short", "build", "latest", "current", "status"), [
    ("2.30.1", "2.30.24050200", "2.30.24050112", "2.30.24050200", "ok"),  # cask publishes build numbers
    ("2.30.1", "2.30.24040000", "2.30.24050112", "2.30.24040000", "update"),
    ("133.0", "13325.1.2", "134.0.1", "133.0", "update"),  # build doesn't match latest's shape: short wins
    ("2.105", "2.105", "2.105", "2.105", "ok"),  # both match: short wins
    ("", "702", "702", "702", "ok"),  # no short version
])
def test_app_item_compares_the_version_shaped_like_latest(short, build, latest, current, status):
    app = su.App(Path("/Applications/X.app"), "X", "", short, build, False, None)
    it = su.app_item(app, su.Ctx({}), latest, "https://x")
    assert (it.current, it.status) == (current, status)


@pytest.mark.parametrize(("data", "kind"), [
    (b"PK\x03\x04" + b"\0" * 600, "zip"),
    (b"xar!" + b"\0" * 600, "pkg"),
    (b"\0" * 1000 + b"koly" + b"\0" * 508, "dmg"),
    (b"\x1f\x8b\x08" + b"\0" * 600, "tar"),
    (b"\xfd7zXZ\x00" + b"\0" * 600, "tar"),
    (b"\0" * 257 + b"ustar" + b"\0" * 400, "tar"),
])
def test_sniff_uses_magic_bytes_without_subprocesses(tmp_path, data, kind):
    (f := tmp_path / "download").write_bytes(data)
    with mock.patch.object(su, "run", side_effect=AssertionError("no subprocess expected")):
        assert su.sniff(f) == kind


def test_atomic_write_and_manifest(tmp_path):
    su.write_manifest(tmp_path, [su.Item("jq", "1.7", "1.8", "update", plugin="brew")])
    assert su.json.loads((tmp_path / "manifest.json").read_text())["items"][0]["name"] == "jq"
    assert not list(tmp_path.glob("*.tmp"))


# ---------- fallback, updater and topgrade ----------

def test_merge_fallbacks_fills_in_only_where_no_other_plugin_knows_the_version():
    rows = [su.Item("VNC Viewer", "6.21", status="unknown", plugin="apps"),
            su.Item("GraphicConverter 12", "12.5.4", "12.6", "update", plugin="apps"),
            su.Item("Slack", "4.4", status="managed", plugin="apps"),
            su.Item("VNC Viewer", "6.21", "8.6.2", "update", plugin="updater"),
            su.Item("graphicconverter 12", "12.5.4", "12.6", "update", plugin="updater"),
            su.Item("Slack", "4.4", "4.5", "update", plugin="updater"),
            su.Item("Only Updater Knows", "1.0", "1.1", "update", plugin="updater")]
    kept = [(i.plugin, i.name) for i in su.merge_fallbacks(rows, {"updater"})]
    assert kept == [("apps", "GraphicConverter 12"), ("apps", "Slack"),
                    ("updater", "VNC Viewer"), ("updater", "Only Updater Knows")]



@pytest.mark.parametrize(("signer", "ok"), [("Hashicorp, Inc. (D38WU7D763)", True), ("Someone Else (ABCDE12345)", False)])
def test_install_pkg_checks_the_signing_team_id(signer, ok):
    sig = f"   Status: signed by a developer certificate issued by Apple for distribution\n    1. Developer ID Installer: {signer}\n"
    with mock.patch.object(su, "run", return_value=SimpleNamespace(stdout=sig)) as run, mock.patch.object(su, "step"):
        if ok:
            su.install_pkg("v.pkg", team="D38WU7D763")
            assert run.call_args[0][0][:3] == ["sudo", "installer", "-pkg"]
        else:
            with pytest.raises(RuntimeError, match="not signed by team D38WU7D763"):
                su.install_pkg("v.pkg", team="D38WU7D763")


def test_results_color_failures_red():
    items = [su.Item("a", "1", "2", "update", plugin="p", result="failed: boom"),
             su.Item("b", "1", "2", "update", plugin="p", result="applied")]
    with mock.patch.object(su, "console", su.Console(file=(out := io.StringIO()), width=120, force_terminal=True, color_system="standard")):
        su.show(items, "t")
    text = out.getvalue()
    assert "\x1b[31mfailed: boom" in text and "\x1b[32mapplied" in text


def test_updater_rows_skip_brew_formulas_and_casks_and_set_undo_from_backups(tmp_path):
    up = PLUGINS["updater"]
    outdated = su.json.dumps([
        {"name": "VNC Viewer", "bundle_id": "com.realvnc.vncviewer", "current_version": "6.21.1109 (r45988)",
         "latest_version": "8.6.2", "source": "brew-info"},
        {"name": "omp", "bundle_id": "homebrew.formula.omp", "current_version": "19.4.4", "latest_version": "19.4.7",
         "source": "formula"},
        {"name": "1password-cli", "bundle_id": "homebrew.cask.1password-cli", "current_version": "2.41.1",
         "latest_version": "2.43.0", "source": "brew"}])
    cfg = tmp_path / "config.yaml"
    for backups, undo in (("pinned_apps: []\nmax_backups: 2\n", {"argv": ["updater", "rollback", "VNC Viewer"]}),
                          ("max_backups: 0\n", None)):
        cfg.write_text(backups)
        with mock.patch.object(up.shutil, "which", return_value="/bin/updater"), mock.patch.object(up, "out", return_value=outdated), \
             mock.patch.object(up, "CONFIG", cfg):
            assert [(i.name, i.status, i.app, i.undo) for i in up.check(su.Ctx({}))] == [("VNC Viewer", "update", "VNC Viewer", undo)]


@pytest.mark.parametrize(("stdout", "skip"), [
    ("Updating VNC Viewer...\nDone.\n", None),
    ("Skipping VNC Viewer (pinned; --auto).\n", "updater: pinned; --auto"),
    ("VNC Viewer is up to date.\n", "updater: already up to date"),
])
def test_updater_apply_reports_skips(stdout, skip):
    up = PLUGINS["updater"]
    with mock.patch.object(up, "run", return_value=mock.Mock(stdout=stdout, returncode=0)) as run:
        if skip:
            with pytest.raises(su.Skip, match=skip.replace("(", r"\(")):
                up.update("com.realvnc.vncviewer")
        else:
            up.update("com.realvnc.vncviewer")
    assert run.call_args[0][0] == ["updater", "update", "--bundle-id", "com.realvnc.vncviewer"]


USAGE = "Usage:\n  updater update [app-name] [flags]\n\nFlags:\n  -h, --help   help for update\n\n"


@pytest.mark.parametrize(("error", "exc"), [
    ('automatic update failed: candidate bundle identifier "a" does not match; opened app for manual update', su.Skip),
    ("download failed: 404", RuntimeError),
])
def test_updater_apply_reports_only_its_error_line(error, exc):
    up = PLUGINS["updater"]
    out = f"Updating X (1 -> 2) via brew-info...\nError: {error}\n{USAGE}\n{error}\n"
    with mock.patch.object(up, "run", return_value=mock.Mock(stdout=out, stderr="", returncode=1)), pytest.raises(exc) as e:
        up.update("com.x")
    assert str(e.value) == f"updater: {error}"


def test_topgrade_lists_active_uncovered_steps_and_marks_heavy_opaque():
    tg = PLUGINS["topgrade"]
    probed = []
    def fake_out(argv, **kw):
        if argv[1] == "--help":
            return "  --only <STEP>...\n    [possible values: brew_cask, containers, microsoft_office, node, zed]\n"
        assert kw["env"] == {"TOPGRADE_SKIP_BRKC_NOTIFY": "true"}
        step = argv[-1]
        probed.append(step)
        title = {"brew_cask": "Brew - Cask", "containers": "Containers", "node": "Node Package Manager", "zed": "Zed"}.get(step)
        return (f"―― 12:00:00 - {title} ――\nDry running: x\n" if title else "") + "―― 12:00:01 - Summary ――\n"
    with mock.patch.object(tg.shutil, "which", return_value=sys.executable), mock.patch.object(tg, "out", side_effect=fake_out):
        rows = tg.check(su.Ctx({}))
        # microsoft_office is never probed; brew_cask and node are covered by the brew and node plugins
        assert sorted(probed) == ["containers", "zed"]
        probed.clear()
        assert [i.name for i in tg.check(su.Ctx({}))] == ["containers", "zed"] and not probed  # cached
    assert [(i.name, i.status) for i in rows] == [("containers", "opaque"), ("zed", "update")]
    assert rows[1].note == "Zed; topgrade --only zed"
    with mock.patch.object(tg, "run") as run:
        rows[1].apply()
    assert run.call_args[0][0] == ["topgrade", "--no-ask-retry", "--notify-end", "never", "--only", "zed", "--yes"]
    assert run.call_args.kwargs["env"] == {"TOPGRADE_SKIP_BRKC_NOTIFY": "true"}


def test_topgrade_covered_steps_come_from_plugin_declarations():
    assert {"system", "mas", "brew_formula", "brew_cask", "claude_code", "node", "uv", "bun", "microsoft_office"} \
        <= PLUGINS["topgrade"].covered()


@pytest.mark.parametrize(("flags", "applied"), [
    ([], ["node"]), (["--opaque"], ["containers", "node"]), (["--only", "topgrade:containers"], ["containers"]),
])
def test_apply_runs_opaque_rows_only_when_asked(flags, applied):
    rows = [su.Item("containers", status="opaque", plugin="topgrade", apply=mock.Mock()),
            su.Item("node", status="update", plugin="topgrade", apply=mock.Mock())]
    picked = [r for r in rows if flags[:1] != ["--only"] or r.name == "containers"]  # what check_all's filter keeps
    with mock.patch.object(su, "hosting", return_value=[]), mock.patch.object(su, "confirm", return_value=False), \
         mock.patch.object(su, "console") as console:
        run_main("apply", "--yes", *flags, items=picked, cfg={})
    asked = next(c.args[0] for c in console.print.call_args_list if "Will update" in str(c.args[0]))
    assert asked.endswith(", ".join(applied))


def test_topgrade_step_cache_expires_and_follows_the_binary(tmp_path):
    tg = PLUGINS["topgrade"]
    (binary := tmp_path / "topgrade").write_text("")
    with mock.patch.object(tg, "probe", side_effect=[[["node", "npm"]], [["node", "npm"]], [["uv", "uv"]]]) as probe:
        assert tg.active_steps(str(binary)) == [["node", "npm"]]
        assert tg.active_steps(str(binary)) == [["node", "npm"]] and probe.call_count == 1
        su.os.utime(binary, (1, 1))  # topgrade upgraded
        tg.active_steps(str(binary))
        assert probe.call_count == 2
        data = su.json.loads(tg.STEPS_CACHE.read_text())
        data["time"] -= tg.STEPS_MAX_AGE + 1
        tg.STEPS_CACHE.write_text(su.json.dumps(data))
        assert tg.active_steps(str(binary)) == [["uv", "uv"]] and probe.call_count == 3


def test_opaque_rows_count_as_unsized_for_level():
    opaque = su.Item("containers", status="opaque", plugin="topgrade")
    assert opaque.level == "?" and su.within(opaque, "major") and not su.within(opaque, "minor")



def test_version_flag(capsys):
    with mock.patch.object(su.sys, "argv", ["renovo", "--version"]), pytest.raises(SystemExit):
        su.main()
    assert capsys.readouterr().out.strip() == f"renovo {su.__version__}"

# ---------- review fixes ----------

def test_topgrade_title_skips_the_breaking_changes_notice():
    tg = PLUGINS["topgrade"]
    notice = "―― 12:00:00 - Topgrade v18 Breaking Changes ――\nSomething changed.\n"
    with mock.patch.object(tg, "out", return_value=notice + "―― 12:00:01 - Zed ――\nDry running: x\n"):
        assert tg.title("zed") == "Zed"
    with mock.patch.object(tg, "out", return_value=notice + "―― 12:00:01 - Summary ――\n"):
        assert tg.title("zed") is None


SOFTWAREUPDATE = """Software Update Tool

Finding available software
Software Update found the following new or updated software:
* Label: macOS Sonoma 14.6-23G80
\tTitle: macOS Sonoma 14.6, Version: 14.6, Size: 2964012KiB, Recommended: YES, Action: restart, 
* Label: macOS Sequoia 15.2-24C101
\tTitle: macOS Sequoia 15.2, Version: 15.2, Size: 6000000KiB, Recommended: YES, Action: restart, 
* Label: Safari18.1SonomaAuto-18.1
\tTitle: Safari, Version: 18.1, Size: 160000KiB, Recommended: YES, 
* Label: Command Line Tools for Xcode-16.0
\tTitle: Command Line Tools for Xcode, Version: 16.0, Size: 900000KiB, Recommended: YES, 
"""


def test_macos_restart_and_non_os_updates():
    mac = PLUGINS["macos"]
    safari = su.App(Path("/Applications/Safari.app"), "Safari", "com.apple.Safari", "17.6", "19618", False, None)
    outs = {"sw_vers": "14.5", "pkgutil": "package-id: x\nversion: 15.3.0.0.1.1708646388\n"}
    with mock.patch.object(mac, "out", side_effect=lambda argv: outs[argv[0]]), \
         mock.patch.object(mac, "apps", return_value=[safari]), \
         mock.patch.object(mac, "run", return_value=SimpleNamespace(stdout=SOFTWAREUPDATE, stderr="")):
        rows = {r.name: r for r in mac.check(SimpleNamespace(list_all=False))}
    assert {n: (r.current, r.latest, r.note, bool(r.apply)) for n, r in rows.items()} == {
        "macOS 14": ("14.5", "14.6", "restart", True),
        "macOS 15": ("14.5", "15.2", "restart; install from System Settings", False),
        "Safari": ("17.6", "18.1", "", True),
        "Command Line Tools for Xcode": ("15.3.0.0.1.1708646388", "16.0", "", True)}
    assert rows["Safari"].level == "major" and [n for n, r in rows.items() if r.restart] == ["macOS 14"]
    with mock.patch.object(mac, "run") as run:
        rows["macOS 14"].apply()
    assert run.call_args[0][0][-3:] == ["macOS Sonoma 14.6-23G80", "--agree-to-license", "-R"]
    with mock.patch.object(mac, "run") as run:
        rows["Safari"].apply()
    assert run.call_args[0][0][-2:] == ["Safari18.1SonomaAuto-18.1", "--agree-to-license"]
    rows["macOS 14"].restart = False  # apply clears it when a later update restarts
    with mock.patch.object(mac, "run") as run:
        rows["macOS 14"].apply()
    assert run.call_args[0][0][-1] == "--agree-to-license"


def test_macos_lists_the_installed_os_only_without_an_update_for_it():
    mac = PLUGINS["macos"]
    for stdout, names in ((SOFTWAREUPDATE, ["macOS 14", "macOS 15"]), ("No new software available.\n", ["macOS 14"])):
        with mock.patch.object(mac, "out", return_value="14.5"), mock.patch.object(mac, "installed", return_value=""), \
             mock.patch.object(mac, "run", return_value=SimpleNamespace(stdout=stdout, stderr="")):
            rows = mac.check(SimpleNamespace(list_all=True))
        assert [r.name for r in rows if r.name.startswith("macOS")] == names


def test_replace_app_ignores_the_applications_link_in_a_disk_image(tmp_path):
    installed = tmp_path / "Applications"
    (installed / "Foo Bar.app").mkdir(parents=True)
    (src := tmp_path / "src").mkdir()
    (new := src / "Foo.app").mkdir()
    (src / "Applications").symlink_to(installed)
    assert list(su.app_bundles(src)) == [new]


def test_app_bundles_does_not_look_inside_bundles(tmp_path):
    (tmp_path / "A.app" / "Contents" / "Helpers" / "H.app").mkdir(parents=True)
    (tmp_path / "dir" / "B.app").mkdir(parents=True)
    assert list(su.app_bundles(tmp_path)) == [tmp_path / "A.app", tmp_path / "dir" / "B.app"]


def test_quit_app_without_bundle_id_uses_the_process_table():
    app = fake_app("NoId")
    procs = {77: (1, "/Applications/NoId.app/Contents/MacOS/noid")}
    with mock.patch.object(su, "out") as out, mock.patch.object(su, "run") as run, \
         mock.patch.object(su, "processes", return_value=procs), mock.patch.object(su, "alive", side_effect=[True, False]), \
         mock.patch.object(su, "config", return_value={}), mock.patch.object(su.time, "sleep"):
        assert su.quit_app(app) is True
    out.assert_not_called()
    assert 'tell application "/Applications/NoId.app" to quit' in run.call_args[0][0]
    with mock.patch.object(su, "out") as out, mock.patch.object(su, "processes", return_value={}):
        assert su.quit_app(app) is False
    out.assert_not_called()


def test_mas_matches_outdated_apps_by_store_id():
    mas = PLUGINS["mas"]
    wa = fake_app("WhatsApp", "24.1", bundle_id="net.whatsapp.WhatsApp", mas=True)
    listing = '{"adamID": 310633997, "bundleID": "net.whatsapp.WhatsApp",\n "name": "WhatsApp"}\n{"adamID": 1, "bundleID": "x"}'
    outputs = {"outdated": "310633997 WhatsApp Messenger (24.1 -> 24.2)", "list": listing}
    with mock.patch.object(mas.shutil, "which", return_value="/bin/mas"), mock.patch.object(mas, "apps", return_value=[wa]), \
         mock.patch.object(mas, "out", side_effect=lambda argv, **kw: outputs[argv[1]]), mock.patch.object(mas, "run") as run:
        [row] = mas.check(su.Ctx({}))
        assert (row.status, row.latest) == ("update", "24.2")
        row.apply()
    assert run.call_args[0][0] == ["mas", "upgrade", "310633997"]


def test_kandji_parse_needs_the_whole_name():
    lines = "Available Items\nVisual Studio Code Insiders\nDocker Compose Helper\nDocker\nNotes Sync 2.0\nSlack (Universal)\n"
    matched, _ = PLUGINS["kandji"].parse(lines, {}, ["Code", "Docker", "Notes", "Slack"])
    assert matched == {"Docker": "Docker", "Slack": "Slack (Universal)"}


def test_vagrant_names_the_missing_checksum():
    vg = PLUGINS["vagrant"]
    with mock.patch.object(vg, "http_text", return_value="abc  vagrant_2.4.0_darwin_amd64.dmg"), \
         mock.patch.object(vg, "arch", return_value="arm64"), \
         pytest.raises(RuntimeError, match="no vagrant_2.4.0_darwin_arm64.dmg in vagrant_2.4.0_SHA256SUMS"):
        vg.install("2.4.0")


@pytest.mark.parametrize(("head", "redownloads"), [
    ({"ETag": '"v1"'}, False),
    ({"ETag": '"v2"'}, True),  # the fixed URL now serves a newer release
    ({}, True),  # nothing to compare
])
def test_fetch_checks_an_unpinned_kept_download_is_still_current(head, redownloads):
    kept("Dynalist", "D.dmg", {"url": "https://x/latest", "sha256": None, "kind": "dmg",
                               "validators": {"final_url": "https://cdn/D.dmg", "ETag": '"v1"'}})
    r = mock.Mock(url="https://cdn/D.dmg", headers=head)
    with mock.patch.object(su, "http_head", return_value=r), mock.patch.object(su, "step"), \
         mock.patch.object(su, "download", side_effect=fake_download("D.dmg", b"new")) as dl:
        f, _ = su.fetch("https://x/latest", "Dynalist", None, kind="dmg")
    assert (dl.called, f.read_bytes()) == (redownloads, b"new" if redownloads else b"xar!old")


@pytest.mark.parametrize(("sha256", "error", "kept"), [
    (None, RuntimeError("bad image"), False),
    (None, su.Skip("app is running"), True),
    ("abc", RuntimeError("bad image"), True),
])
def test_kept_download_drops_an_unverified_file_after_a_failure(sha256, error, kept):
    with mock.patch.object(su, "download", side_effect=fake_download("f.dmg", b"x")), mock.patch.object(su, "step"), \
         pytest.raises(type(error)), su.kept_download("https://x", "K", sha256, kind="dmg"):
        raise error
    assert (su.DOWNLOADS / "K").exists() is kept


def test_undo_without_tty_or_yes_exits_cleanly():
    with mock.patch.object(su.sys.stdin, "isatty", return_value=False), pytest.raises(SystemExit, match="TTY or --yes"):
        su.cmd_undo(SimpleNamespace(yes=False, snapshot="x", only=None, exclude=None))


def test_sudo_session_asks_once_then_keeps_credentials_fresh():
    calls = []
    def fake_run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(returncode=1 if argv[-1] == "true" else 0)
    with mock.patch.object(su.sys.stdin, "isatty", return_value=True), mock.patch.object(su.os, "geteuid", return_value=501), \
         mock.patch.object(su.subprocess, "run", side_effect=fake_run), mock.patch.object(su, "console"), su.sudo_session():
        pass
    assert calls[0] == ["sudo", "-n", "true"] and calls[1][:2] == ["sudo", "-v"]


def test_read_app_names_rows_like_the_app_names_itself(tmp_path):
    for bundle, info, title in (("Beeper Desktop", {"CFBundleDisplayName": "Beeper", "CFBundleName": "Beeper"}, "Beeper"),
                                ("Notes-Legacy Edition", {"CFBundleName": "Notes Legacy"}, "Notes Legacy"),
                                ("WhatsApp", {"CFBundleDisplayName": "\u200eWhatsApp"}, "WhatsApp"),
                                ("Plain", {}, "Plain")):
        (c := tmp_path / f"{bundle}.app" / "Contents").mkdir(parents=True)
        (c / "Info.plist").write_bytes(su.plistlib.dumps(info))
        app = su.read_app(tmp_path / f"{bundle}.app")
        assert (app.name, app.title) == (bundle, title)
        row = su.fixed_item(app, su.Ctx({}), "ok", "")
        assert (row.name, row.app) == (title, bundle)


def test_only_and_except_match_the_bundle_name_too():
    only, none = su.patterns(["apps:beeper desktop"]), []
    assert su.wants_item("apps", "Beeper", only, none, "Beeper Desktop")
    assert not su.wants_item("apps", "Beeper", none, su.patterns(["*:Beeper Desktop"]), "Beeper Desktop")


def test_merge_matches_rows_by_the_bundle_they_update():
    rows = [su.Item("Beeper", "4.3", "4.4", "update", plugin="apps", app="Beeper Desktop"),
            su.Item("Beeper", "4.3", "4.4", "update", plugin="updater", app="Beeper Desktop"),
            su.Item("Updater", "0.26", status="unknown", plugin="apps", app="Updater"),
            su.Item("updater", "0.26", "0.27", "update", plugin="brew", app="Updater"),
            su.Item("VNC Viewer", "6.21", status="unknown", plugin="apps", app="RealVNC Viewer"),
            su.Item("VNC Viewer", "6.21", "8.6", "update", plugin="updater", app="RealVNC Viewer")]
    kept = [(i.plugin, i.name) for i in su.merge_fallbacks(rows, {"updater"})]
    assert kept == [("apps", "Beeper"), ("brew", "updater"), ("updater", "VNC Viewer")]


def test_updater_names_rows_after_the_installed_bundle():
    up = PLUGINS["updater"]
    beeper = fake_app("Beeper Desktop", bundle_id="com.automattic.beeper.desktop", title="Beeper")
    outdated = su.json.dumps([
        {"name": "Beeper", "bundle_id": "com.automattic.beeper.desktop", "current_version": "4.3.386",
         "latest_version": "4.3.418", "source": "brew-info"},
        {"name": "\u200eGone", "bundle_id": "x.gone", "current_version": "1.0", "latest_version": "1.1", "source": "sparkle"}])
    with mock.patch.object(up.shutil, "which", return_value="/bin/updater"), mock.patch.object(up, "apps", return_value=[beeper]), \
         mock.patch.object(up, "out", return_value=outdated), mock.patch.object(up, "backups_on", return_value=False):
        rows = up.check(su.Ctx({}))
    assert [(r.name, r.app) for r in rows] == [("Beeper", "Beeper Desktop"), ("Gone", "Gone")]


def test_brew_reads_installed_cask_apps_from_receipts_including_taps(tmp_path):
    brew = PLUGINS["brew"]
    (bin_ := tmp_path / "bin").mkdir()
    receipts = {"updater": {"source": {"tap": "someone/tap"}, "uninstall_artifacts": [{"app": ["Updater.app"]}, {"binary": ["x"]}]},
                "foo": {"uninstall_artifacts": [{"app": ["Foo.app", {"target": "Foo Bar.app"}]}]}}
    for token, receipt in receipts.items():
        (m := tmp_path / "Caskroom" / token / ".metadata").mkdir(parents=True)
        (m / "INSTALL_RECEIPT.json").write_text(su.json.dumps(receipt))
    (tmp_path / "Caskroom" / "old").mkdir()  # no receipt: the cask index answers
    brew.installed_casks.cache_clear()
    try:
        with mock.patch.object(brew.shutil, "which", return_value=str(bin_ / "brew")), \
             mock.patch.object(brew, "casks", return_value={"token:old": {"apps": ["Old"]}}):
            assert brew.claims(None) == {"Updater", "Foo Bar", "Old"}
            assert (brew.cask_app("updater"), brew.cask_app("foo")) == ("Updater", "Foo Bar")
    finally:
        brew.installed_casks.cache_clear()


@pytest.mark.parametrize(("token", "env"), [("gho_x", {"GITHUB_TOKEN": "gho_x"}), ("", None)])
def test_bun_upgrade_passes_the_gh_token(token, env):
    bun = PLUGINS["bun"]
    with mock.patch.object(bun, "github_token", return_value=token), mock.patch.object(bun, "run") as run:
        bun.upgrade()
    assert run.call_args.kwargs["env"] == env


def test_wipe_clears_immutable_flags(tmp_path):
    (d := tmp_path / "work" / "x" / ".fseventsd").mkdir(parents=True)
    su.run(["chflags", "uchg", d])
    su.wipe(tmp_path / "work")
    assert not (tmp_path / "work").exists()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
