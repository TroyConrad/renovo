"""Beyond Compare 4 and 5, scraped from Scooter Software's download pages (separate licenses per major)."""
import re

from renovo import app_item, http_text

PAGES = {"Beyond Compare 4": "https://www.scootersoftware.com/download/v4",
         "Beyond Compare 5": "https://www.scootersoftware.com/download"}
APPS = list(PAGES)


def check_app(app, ctx):
    page = PAGES[app.name]
    m = re.search(r'href="(/files/BCompareOSX-([\d.]+)\.zip)"', http_text(page))
    if not m:
        raise RuntimeError(f"no macOS download link on {page}")
    return app_item(app, ctx, m.group(2), "https://www.scootersoftware.com" + m.group(1), note="scootersoftware.com")
