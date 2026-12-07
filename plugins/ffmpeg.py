"""ffmpeg static snapshot from evermeet.cx (x86_64 only; no arm64 builds exist)."""
import re

from renovo import HOME, http_json, out, parallel, version_item

ORDER = 40
INFO = "https://evermeet.cx/ffmpeg/info/ffmpeg/{}"


def check(ctx):
    ffmpeg = HOME / "bin/ffmpeg"
    if not ffmpeg.exists():
        return []
    ver = out([ffmpeg, "-version"]).split("\n")[0]
    m = re.search(r"version N-(\d+)-g\w+", ver)
    if not m:
        return [version_item("ffmpeg", None, None, note=f"not an evermeet snapshot: {ver[:60]}")]
    snap, release = parallel(*(lambda kind=kind: http_json(INFO.format(kind))["version"] for kind in ("snapshot", "release")))
    it = version_item("ffmpeg", f"N-{m[1]}", f"N-{snap.split('-')[0]}", note=f"latest release {release}; x86_64 only (Rosetta)")
    if it.status == "update":
        it.note += "; update manually from https://evermeet.cx/ffmpeg/"
    return [it]
