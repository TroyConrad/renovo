"""Iru Self Service, updated by the Iru (Kandji) agent."""
from renovo import fixed_item

APPS = ["Iru Self Service"]


def check_app(app, ctx):
    return fixed_item(app, ctx, "managed", "updated by the Iru agent")
