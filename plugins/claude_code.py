"""Claude Code CLI (native installer), which also owns the Claude Code URL Handler app."""
import shutil

from renovo import cli_version, http_json, parallel, run, version_item

ORDER = 30
APPS = ["Claude Code URL Handler"]
TOPGRADE_STEPS = ["claude_code"]


def check(ctx):
    claude = shutil.which("claude")
    if not claude:
        return []
    cur, latest = parallel(lambda: cli_version(claude),
                           lambda: http_json("https://registry.npmjs.org/@anthropic-ai/claude-code/latest")["version"])
    return [version_item("Claude Code CLI", cur, latest, apply=lambda: run([claude, "update"], check=True),
                         undo={"argv": [claude, "install", cur]})]
