"""Vagrant, installed by the HashiCorp pkg into /opt/vagrant."""
import json
from pathlib import Path

from renovo import (
    arch,
    http_json,
    http_text,
    install_pkg,
    kept_download,
    mounted,
    version_item,
)

ORDER = 40
MANIFEST = Path("/opt/vagrant/embedded/manifest.json")
RELEASES = "https://releases.hashicorp.com/vagrant/{v}/"


def install(version):
    base, name = RELEASES.format(v=version), f"vagrant_{version}_darwin_{arch()}.dmg"
    sums = http_text(f"{base}vagrant_{version}_SHA256SUMS")
    want = next((line.split()[0] for line in sums.splitlines() if line.endswith(name)), None)
    if not want:
        raise RuntimeError(f"no {name} in vagrant_{version}_SHA256SUMS")
    with kept_download(base + name, "vagrant", want) as (f, _), mounted(f) as mnt:
        install_pkg(next(mnt.glob("*.pkg")), team="D38WU7D763")  # HashiCorp


def check(ctx):
    if not MANIFEST.exists():
        return []
    cur = json.loads(MANIFEST.read_text())["vagrant_version"]
    latest = http_json("https://checkpoint-api.hashicorp.com/v1/check/vagrant")["current_version"]
    return [version_item("vagrant", cur, latest, apply=lambda: install(latest), note="universal dmg via sudo installer; no undo")]
