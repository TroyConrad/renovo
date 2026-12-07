"""Dynalist desktop shell (Electron); the web content self-updates, only the shell version is checked."""
from renovo import app_item, http_json

APPS = ["Dynalist"]


def check_app(app, ctx):
    latest = http_json("https://dynalist.io/standalone/check")["packages"]["mac-shell"]["version"]
    return app_item(app, ctx, latest, "https://dynalist.io/standalone/download?file=Dynalist.dmg", note="dynalist.io shell")
