"""Generic /Applications checker: Homebrew cask API as version oracle, Sparkle feed as fallback.

Skips apps another plugin owns (ctx.claimed(): APPS, brew-installed casks, App Store and Apple apps).
"""
import json
from concurrent.futures import ThreadPoolExecutor

from renovo import app_item, apps, cask_for, cask_item, casks, sparkle_latest, versioned

ORDER = 50
# Apps cask_for can't match by name or bundle id -> their cask token.
CASK_TOKENS = {
    "Malwarebytes": "malwarebytes",  # pkg-only cask: no app artifact to match
    "Camera Settings": "logitech-camera-settings",  # Logitech's own Sparkle feed is retired (403)
}


def one(app, ctx):
    cask = casks().get(f"token:{CASK_TOKENS[app.name]}") if app.name in CASK_TOKENS else cask_for(app)
    if versioned(cask):
        return cask_item(app, ctx, cask)
    if app.feed:
        try:
            latest, url = sparkle_latest(app.feed) or (None, None)
            return app_item(app, ctx, latest, url, note="sparkle")
        except Exception as e:
            return app_item(app, ctx, None, note=f"sparkle feed error: {e}"[:120])
    return app_item(app, ctx, None)


def check(ctx):
    claimed = ctx.claimed()
    targets = [a for a in apps() if a.name not in claimed and ctx.wants("apps", a.title, a.name)]
    with ThreadPoolExecutor(8) as ex:
        return list(ex.map(lambda a: one(a, ctx), targets))


def snapshot(d):
    (d / "apps.json").write_text(json.dumps([{"name": a.name, "bundle_id": a.bundle_id, "version": a.short, "build": a.build}
                                             for a in apps()], indent=2))
