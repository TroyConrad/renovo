"""Cisco Webex Meetings: legacy standalone app (2020 build), superseded by the unified Webex app; no update feed."""
from renovo import fixed_item

APPS = ["Cisco Webex Meetings"]


def check_app(app, ctx):
    return fixed_item(app, ctx, "eol", "discontinued legacy app, replaced by unified Webex; uninstall or migrate")
