"""nvALT: abandoned (last release 2.2.8); successor is nvUltra."""
from renovo import fixed_item

APPS = ["nvALT"]


def check_app(app, ctx):
    return fixed_item(app, ctx, "eol", "no updates; successor nvUltra (brettterpstra.com/projects/nvultra)")
