"""Backblaze backup client and its restore app, both installed root-owned by Backblaze's own installer.

The client updates itself, restore app included, so neither is downloaded here: a newer client is reported
(update in-app or rerun Backblaze's installer). The `backblaze-restore` cask is the separate standalone
restore app ("Backblaze Restore.app"), not the copy that ships with the client.
"""
from renovo import cask_item, casks, find_app, follows

APPS = ["Backblaze", "BackblazeRestore"]


def check(ctx):
    client, restore = map(find_app, APPS)
    rows = [cask_item(client, ctx, casks()["token:backblaze"])] if client else []
    if restore:
        rows.append(follows(restore, ctx, client, "Backblaze", fix="rerun Backblaze's installer"))
    return rows
