"""FileZilla client: version from the official news feed; downloads are behind a dynamic link, so update in-app."""
import re

from renovo import app_item, http_text

APPS = ["FileZilla"]


def check_app(app, ctx):
    m = re.search(r"<title>FileZilla Client ([\d.]+) released</title>", http_text("https://filezilla-project.org/newsfeed.php"))
    if not m:
        raise RuntimeError("no FileZilla Client release in newsfeed")
    return app_item(app, ctx, m.group(1))
