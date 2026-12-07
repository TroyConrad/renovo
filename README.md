# renovo

*Latin: "I renew."* One command that checks, applies and undoes updates for everything updatable on a Mac.

renovo puts every update source in one table: macOS, the Mac App Store, Homebrew, desktop apps, language toolchains, CLI tools and vendor installers. You see current and latest versions side by side, choose exactly what to update with filters, and roll back from a snapshot if an update goes wrong.

```
renovo                      # check everything (read-only)
renovo apply                # apply the updates shown, after confirming
renovo apply --only brew apps:google*  --except brew:node
renovo snapshots            # list past apply runs
renovo undo 2026-12-05T175614
```

## Features

- **One table for every source.** Each source is a plugin in `plugins/`: macOS, mas, Homebrew, apps in /Applications (Info.plist versions checked against Homebrew cask data and Sparkle feeds), node, uv, bun, Claude Code, AWS CLI, kubectl, Teleport, Vagrant, Zoom, Webex, the Iru/Kandji MDM agent and more.
- **Uses other updaters as sources.**
  - [updater](https://github.com/lu-zhengda/updater) fills in apps renovo can't version itself.
  - [topgrade](https://github.com/topgrade-rs/topgrade) steps appear as rows of their own, so filters apply to them too.
- **Filters.** `--only` and `--except` take `PLUGIN` or `PLUGIN:ITEM` globs. `--status` filters by row status, and `--level major|minor|patch` limits updates to that size.
- **Safe installs.**
  - Downloads are checked against their published sha256 when the vendor or cask provides one, and with `codesign --verify --deep --strict` and a team-ID match before the app is swapped in.
  - Apps that are running are asked to quit, or skipped with `--skip-running`.
  - renovo never updates the terminal it's running in.
- **Undo.** Every `apply` writes a snapshot. `renovo undo <snapshot>` reverses what can be reversed: Homebrew formulas go back to the version you had, CLI tools and runtimes (node, bun, Claude Code and others) reinstall their previous version, and apps from updater use `updater rollback`. The table's Undo column shows which updates can be reversed.
- **Download cache.** A failed install keeps its download, so the next try doesn't download it again. The download is deleted once the install succeeds.
- **Opt-in for risky sources.** macOS system updates need `--os`. Large topgrade steps, such as container and Ollama pulls, need `--opaque` or `--only`.

## Requirements

- macOS. renovo currently supports macOS only; Linux support is planned.
- [uv](https://docs.astral.sh/uv/). The script declares its dependencies (`requests`, `rich`) inline, so there's nothing else to install.
- Optional: `brew`, `mas`, `updater`, `topgrade`. Sources whose tool is missing are skipped; renovo offers to install `mas` when it's missing.

## Install

```sh
git clone https://github.com/TroyConrad/renovo.git
ln -s "$PWD/renovo/renovo.py" ~/bin/renovo   # or anywhere on your PATH
renovo
```

Run it under `sudo` (`sudo renovo apply`) to include MDM-managed items and avoid repeated password prompts. Tools installed for your user still run as you.

## Data and configuration

renovo keeps its state in `~/renovo/`:

| Path | Contents |
|---|---|
| `config.toml` | Settings; created with commented defaults on first run |
| `snapshots/` | One folder per apply run, used by `undo` |
| `cache/` | Catalogs, temporary install workspaces and kept downloads |

## Writing a plugin

Add `plugins/<name>.py` with a `check(ctx)` function that returns `Item` rows, or, for a plugin that owns specific apps, `APPS = [...]` and a `check_app(app, ctx)` called for each one installed. The rest of the contract (`ORDER`, `OPT_IN`, `SLOW`, `FALLBACK`, `TOPGRADE_STEPS`, `claims`, `baseline`, `undo`, `snapshot`) and the row builders are documented at the top of `renovo.py`, and [PRD.md](PRD.md) covers the full design.

## Development

```sh
uv run --no-project --with pytest --with requests --with rich python -m pytest -q test_renovo.py
uvx ruff check .
```

## License

MIT. See [LICENSE](LICENSE).
