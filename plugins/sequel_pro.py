"""Sequel Pro: abandoned (feed host gone); successor is Sequel Ace. Not auto-migrated."""
from renovo import fixed_item

APPS = ["Sequel Pro"]


def check_app(app, ctx):
    return fixed_item(app, ctx, "eol", "successor Sequel Ace (sequel-ace/Sequel-Ace); migrate manually")
