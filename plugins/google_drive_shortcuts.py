"""Google Docs/Sheets/Slides shortcut apps, installed and versioned by Google Drive for desktop."""
from renovo import find_app, follows

APPS = ["Google Docs", "Google Sheets", "Google Slides"]


def check_app(app, ctx):
    return follows(app, ctx, find_app("Google Drive"), "Google Drive")
