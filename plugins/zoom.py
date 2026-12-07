"""Zoom desktop client: version parsed from the redirect of zoom.us's official latest-installer URL."""
import re

from renovo import app_item, arch, http_head

APPS = ["zoom.us"]


def check_app(app, ctx):
    r = http_head(f"https://zoom.us/client/latest/zoomusInstallerFull.pkg?archType={arch(x86_64='x64')}", allow_redirects=False)
    url = r.headers.get("Location", "")
    m = re.match(r"https://cdn\.zoom\.us/prod/(\d+(?:\.\d+)+)/", url)
    if r.status_code != 302 or not m:
        raise RuntimeError(f"unexpected Zoom latest redirect: {r.status_code} {url}")
    return app_item(app, ctx, m.group(1), url, note="zoom.us/client/latest")
