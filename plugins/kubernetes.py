"""kubectl standalone binary in ~/bin, from the Kubernetes release CDN (dl.k8s.io), checked against its sha256."""
import json

from renovo import (
    HOME,
    arch,
    bare,
    http_text,
    install_binary,
    out,
    parallel,
    version_item,
)

ORDER = 40
PATH = HOME / "bin/kubectl"
URL = "https://dl.k8s.io/release/v{v}/bin/darwin/{arch}/kubectl"


def install(version):
    url = URL.format(v=version, arch=arch())
    install_binary(url, PATH, sha256=http_text(url + ".sha256"))


def undo(data):
    install(data["version"])


def check(ctx):
    if not PATH.exists():
        return []
    cur, latest = parallel(
        lambda: bare(json.loads(out([PATH, "version", "--client", "-o", "json"]))["clientVersion"]["gitVersion"]),
        lambda: bare(http_text("https://dl.k8s.io/release/stable.txt")))
    return [version_item("kubectl", cur, latest, apply=lambda: install(latest), undo={"version": cur},
                         note="keep within one minor of your clusters")]
