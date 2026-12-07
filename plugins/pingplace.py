"""PingPlace: GitHub releases. Builds are ad-hoc signed, so the team-ID check can't verify them; update manually."""
from renovo import app_item, github_latest

APPS = ["PingPlace"]
REPO = "NotWadeGrimridge/PingPlace"


def check_app(app, ctx):
    return app_item(app, ctx, github_latest(REPO), note=f"ad-hoc signed; download manually from github.com/{REPO}/releases")
