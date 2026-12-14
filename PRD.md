# renovo — Product Requirements

Status: current as of 2026-12-06 · Owner: Troy Conrad

## 1. Overview

`renovo` is a single command that inventories every updatable component on a macOS workstation, reports current and latest versions, applies updates on request, and makes those updates traceable and — where the underlying mechanism allows — reversible.

It covers consolidated updaters (macOS system updates, Mac App Store, Homebrew, the Iru/Kandji MDM agent) and standalone software that updates itself or not at all (desktop apps, language runtimes, CLI tools installed outside any package manager). Each update source is an independently loadable plugin.

### 1.1 Goals

- One report showing the version status of everything installed, with a reason for anything that can't be checked. By default it lists what needs attention; up-to-date and externally managed items are counted but shown only on request.
- One command to apply updates, with a snapshot taken first so every change is recorded and, where possible, undoable.
- Safe by default: nothing changes without confirmation; downloads are verified before installation; OS and major-version upgrades are never applied implicitly. Every update is labeled major, minor or patch, and a run can be limited to the smaller ones.
- Extensible: adding support for a new product means adding one self-contained plugin.
- Fast enough to run routinely (a full check completes in well under a minute).

### 1.2 Non-goals

- Replacing Homebrew, the App Store, or MDM. `renovo` orchestrates them; it does not re-implement them.
- Migrating users off discontinued products. End-of-life software is reported with its successor, never auto-replaced.
- Full-system rollback. Undo is per-component and only where the component's own tooling supports reinstalling a prior version.
- Cross-platform support. macOS only.

### 1.3 Users

A single technical user on their own Mac, comfortable with a terminal and `sudo`, who wants visibility and control over updates without manually visiting dozens of updaters.

## 2. Installation and layout

- Distributed as one self-contained script that declares its own dependencies inline; running it resolves them automatically. No virtual environment or package installation step.
- Lives in an application directory in the user's home: `~/renovo/`.

| Path | Purpose |
|---|---|
| `~/renovo/renovo.py` (script) | Entry point; symlinked onto `PATH` as `renovo` (e.g. `~/bin/renovo`) |
| `~/renovo/plugins/` | One module per update source, loaded at runtime |
| `~/renovo/config.toml` | User configuration; created with commented defaults on first run |
| `~/renovo/snapshots/<YYYY-MM-DDTHHMMSS>/` | One directory per apply run |
| `~/renovo/cache/` | Cached catalogs and temporary install workspaces (`work/`) |
| `~/renovo/cache/downloads/` | Downloads kept after a failed install so a retry reuses them (same URL and checksum); deleted once the install succeeds, or after 30 days untouched |

## 3. Command-line interface

```
renovo [check] [--json] [--status STATUS|all ...] [--level major|minor|patch] [--ignore-missing] [FILTERS]
renovo apply  [--status STATUS|all ...] [--level major|minor|patch] [--os] [--opaque] [--yes] [--verbose] [--[no-]skip-running] [--ignore-missing] [FILTERS]
renovo undo   <snapshot> [--yes] [FILTERS]
renovo snapshots
```

`check` is the default command.

### 3.1 Commands

| Command | Behavior |
|---|---|
| `check` | Run every selected plugin, print the summary and table (or JSON). Read-only. |
| `apply` | Re-check, show the planned updates, confirm, snapshot, apply sequentially, print results. |
| `undo <snapshot>` | Revert applied, undoable items from a named snapshot, newest first. |
| `snapshots` | List snapshots with counts of applied, undoable, and already-undone items. |

### 3.2 Options

| Option | Commands | Behavior |
|---|---|---|
| `--only PATTERN ...` | check, apply, undo | Include only matching plugins/items |
| `--except PATTERN ...` | check, apply, undo | Exclude matching plugins/items; wins over `--only` |
| `--status STATUS ...` | check, apply | Show only rows with these statuses; takes several values and may be repeated (case-insensitive; validated against the status vocabulary). `all` selects every status. Default: config `status`, else every status except `ok` and `managed` (neither is ever acted on). Selecting `ok` lists all installed software (§4.3) |
| `--level LEVEL` | check, apply | Largest update to show and apply: `major` (everything), `minor` (minor and patch), or `patch` (case-insensitive). Larger updates, and updates whose level is `?`, are hidden from the table and left out of the apply plan; non-update rows are unaffected. Default: config `level`, else `major` (§5.2) |
| `--json` | check | Emit machine-readable records instead of the table; follows `--status` and `--level` |
| `--ignore-missing` | check, apply | Suppress the helper-tool install prompt |
| `--os` | apply | Include opt-in sources (macOS system updates; may restart) |
| `--opaque` | apply | Include `opaque` rows (heavy topgrade steps). `--only` also includes the opaque rows it selects |
| `--yes` | apply, undo | Skip confirmation; required when not attached to a terminal |
| `-v`, `--verbose` | apply | Print each update's full output above the status line (§4.6) |
| `--skip-running` / `--no-skip-running` | apply | Skip direct-download updates of running apps instead of quitting them (§6.1); overrides `skip_running` in config |

### 3.3 Selection patterns

- A pattern is `PLUGIN` or `PLUGIN:ITEM`.
- Matching is case-insensitive and supports shell-style globs (`*`, `?`, `[...]`): `brew:python*`, `apps:google*`, `*:docker`.
- Both flags accept multiple values and may be repeated; values accumulate.
- A plugin-only `--only` pattern selects the whole plugin; a `PLUGIN:ITEM` pattern selects that plugin but only the matching rows.
- A plugin-only `--except` skips the plugin entirely; a `PLUGIN:ITEM` `--except` runs the plugin and drops the matching rows.
- Plugins excluded at plugin level are not executed at all (filtering saves time, not just output).
- A pattern whose plugin part matches no installed plugin produces a warning listing valid plugin names.
- Config `hide` (§9) holds permanent `--except` patterns for `check` and `apply`.
- Filters may go before or after the subcommand: the subcommand and everything after it are moved to the front before parsing, so a multi-value flag can't consume the subcommand name. Bare `renovo --only brew` works because `check` is implied.

### 3.4 Helper tools

Some sources need an auxiliary CLI (e.g. `mas` for the App Store). On every `check`/`apply`, for each missing helper:

- A notice names the tool, what it enables, and the install command.
- In an interactive terminal, the user is asked whether to install it now (default: no).
- The prompt repeats on every run until the tool is installed or `--ignore-missing` is passed.
- Notices and prompts go to stderr so `--json` output stays clean.

### 3.5 Exit and error behavior

- Non-macOS hosts: exit with a message.
- Running as root without `sudo` (no invoking user): refused.
- Invalid `--status` or `--level` values, or invalid values in config `status` or `level`: rejected with the list of valid values.
- `apply` without a terminal and without `--yes`: refused.
- Ctrl-C at any point: exits with status 130 and a one-line `interrupted` message, no traceback. During apply, the manifest already records every item finished so far (§6, step 8).

## 4. Console output

### 4.1 Progress line

While checks run, a single self-updating line on stderr shows a spinner, completed/total count, and the names of plugins currently running, ending in `...`:

```
⠴ Checking (24/32) apps, brew, mas, pingplace, teleport...
```

- The line is truncated to the terminal width less a 20-column margin, keeping the trailing `...`. The margin keeps a narrowed window from re-wrapping the line into rows the spinner can't erase.
- It never wraps and disappears when checks finish.

### 4.2 Summary line

Printed immediately above the table: one colored count per status that occurs, in a fixed order, followed by the total.

```
ok 21 · update 141 · unknown 1 · managed 4 · eol 5 · total 172
```

Counts cover every item checked, after `--only`/`--except` and config `hide` but regardless of `--status`, so rows hidden from the table are still counted. When the table hides rows, a dim line under it says how many and of which statuses: `10 managed/ok row(s) hidden — --status all to show`. Updates hidden by `--level` get a second line: `9 update(s) larger than minor hidden — --level major to show`. Console output is plain text apart from explicit styling: numbers and words like `row(s)` are not auto-colored.

### 4.3 Results table

| Column | Content |
|---|---|
| Plugin | Plugin that produced the row (the name used in filters) |
| Item | Component name |
| Current | Installed version |
| Latest | Latest available version, when known |
| Level | For `update` rows, the size of the update, colored by risk: `major` orange, `minor` yellow, `patch` green, or a dim `?` when it can't be determined (§5.2); blank otherwise |
| Status | Colored status (or the apply result after an apply) |
| Undo | `yes` if undoable; `no` for an update that can't be undone; blank otherwise |
| Note | Version source, ownership, reason, or guidance; capped width, wraps |

- The table shows rows whose status is selected by `--status` (default: every status except `ok` and `managed`, overridable by config `status`), minus updates larger than `--level`. The apply "Current state" table follows the same selection; the apply results table shows every attempted item.
- Rows are ordered by the plugin's apply order, then plugin name, then item name.
- **Outdated-only plugins** (`brew`, `node`'s npm globals, `uv`, `macos`, `updater`) report only items that need updating, unless the run shows `ok` rows: then they also list their up-to-date installed items (and `macos` its current version). All other plugins list every installed item they cover.
- **Selecting `ok`** (`--status ok`, `--status all`, or config) lists all installed software: each outdated-only plugin also asks its manager what is installed and adds the up-to-date items as `ok` rows (current = latest), replacing its summary row. Runs that hide `ok` skip these extra queries.

  | Plugin | Installed-items source |
  |---|---|
  | `brew` | `brew list --formula --versions` and `brew list --cask --versions`; with several kegs installed, the highest version |
  | `node` | `npm ls -g --depth=0 --json` under the nvm default Node |
  | `uv` | `uv tool list` |
  | `macos` | The installed macOS version, always shown as its own row |
- The table fits the real terminal width; a stale exported `COLUMNS` value is ignored.
- Columns compress and wrap rather than overflow.

### 4.4 Status vocabulary

| Status | Meaning | Color |
|---|---|---|
| `ok` | Up to date | green |
| `update` | Newer version available | bold yellow |
| `manual` | Newer version available, but renovo can't apply it; the note says how, and check and apply end by listing these | yellow |
| `opaque` | May have updates, but the source can't say which (heavy topgrade steps); applied only via `--only` or `--opaque` | blue |
| `unknown` | No reliable version source, or versions can't be compared | dim |
| `managed` | Updated by another mechanism (MDM, parent app, config skip) | cyan |
| `pinned` | Deliberately held at its version (e.g. Homebrew pin) | magenta |
| `eol` | Discontinued; note names the successor | orange |
| `error` | The check failed; note carries the error | red |

### 4.5 JSON output

`--json` emits an array of records with: item name, current, latest, status, update level (`major`/`minor`/`patch`/`?` for updates, otherwise null), note, undo descriptor (if any), apply result (if any), and plugin name. The progress line and helper notices stay on stderr.

### 4.6 Apply status line

While an item is applied, its `→` heading and a single self-updating line below it show a spinner, elapsed time, and the latest status. When the item finishes, both are replaced by one result line, so completed items stack up and only the running item carries a status line:

```
  Item               Current   Latest    Time
✓ brew: jq           1.7.1   → 1.8.0   (0:04)
✗ apps: Example      2.4.1   → 2.5.0   (0:31)
    failed: code signature team mismatch: installed=ABCDE12345 download=None
→ brew: python@3.14  3.14.0  → 3.14.1
  ⠴ 0:42  ==> Pouring python@3.14--3.14.1.arm64_sequoia.bottle.tar.gz
  press S to skip
```

- The status is, whichever is most recent:
  - the latest output line of the running install command
  - a download bar with size and rate: `downloading ━━━━━━━───── 48.2/212.0 MB · 9.1 MB/s`
  - a step name for work between commands (`verifying code signature`, `waiting up to 5:00 for Zoom to quit`, `installing zoom.us.app`)
- Only install commands feed the line. Probes (version queries, "is the app running", archive listing) do not.
- Commands that would otherwise write to the terminal (OS updates, MDM library items) are collapsed into the line too.
- The live lines never wrap: they are redrawn at the current terminal width less a 20-column margin, truncated with an ellipsis, so resizing the window — including narrowing it — doesn't leave stale copies behind.
- The header row and each `✓`/`✗` line are truncated to the terminal width when printed; a failure reason beneath may wrap so it is never cut. Already-printed lines are not re-laid out on later resizes.
- The result line is a green `✓` or red `✗` with the heading and duration; a failure adds its reason on the line beneath.
- Item name, current version, latest version, and duration are padded into aligned columns across the whole run, under a bold `Item / Current / Latest / Time` header printed once before the first item. In a terminal, a dim `press S to skip` line sits directly below the running item's status line, until `S` is pressed.
- Before a command that needs `sudo`, if sudo would ask for a password (its cached credentials have expired), the live lines pause while credentials are validated, and the password prompt names the item, so it is never overdrawn. With credentials still cached, nothing pauses. The prompt stays in scrollback and the live lines resume below it; nothing printed earlier is erased.
- If that validation fails (wrong password, Ctrl-C), the item fails with `sudo authentication failed`. The command itself then runs as `sudo -n`, so it can never prompt again: a second prompt would be hidden under the live line, and the `S` reader would consume what's typed, leaving the run stuck indefinitely. If sudo still asks for a password, the item fails at once with sudo's error.
- **Skipping with `S`.** In a terminal, pressing `S` at any point while an item applies skips it, whatever the item is doing (§6.2). The quit wait names the key: `waiting up to 5:00 for Firefox to quit · press S to skip it`.
- With `--verbose`, the heading is printed first, each install command's full output scrolls beneath it with the status line at the bottom, and the item closes with `✓ applied (1:03)` or `✗ failed: <reason> (0:12)`.
- Full output is always written to the snapshot's apply log, whichever mode is used.

## 5. Checking

### 5.1 Pipeline

1. Discover and load plugins. A plugin that fails to load becomes an `error` row; the rest proceed.
2. Load configuration (creating it on first run).
3. Check phase: selected plugins run concurrently, at most eight at a time, with plugins marked slow started first. Opt-in plugins are skipped by `apply` without `--os`. There is no separate setup phase: shared facts are gathered on demand, the first time any check asks for them, and then shared by every check in the run:
   - ownership claims: each plugin's declared apps plus its claims hook (App Store apps by receipt, Apple system apps, apps installed by Homebrew casks)
   - baseline update channels (the MDM library)
   A filtered run that never asks for them (e.g. `--only uv`) never gathers them. A claims or baseline hook that fails counts as empty.
4. Any plugin exception becomes a single `error` row for that plugin; other plugins are unaffected.
5. Fallback rows are merged (§10.2), item-level filters apply, and `skip_apps` turns matching rows into `managed` (§5.4); rows are sorted and rendered.

### 5.2 Version comparison

- A version's comparable form is its leading run of dot-separated integers (`Build 4200` → 4200; `8.0.2 (build 6302)` → 8.0.2; `N-104401` → 104401).
- Catalog versions with a comma suffix (`10.0.1,6570`) compare on the part before the comma.
- Two versions compare over their shared prefix only, so `7.2.2` and `7.2.2.88465` are equal.
- If either side has no numeric form, the result is `unknown`.

**Update level.** An update's level comes from the first component that differs between the current and latest comparable forms, over their shared prefix:

| First differing component | Level | Example |
|---|---|---|
| 1st | `major` | `1.7.1` → `2.0.0` |
| 2nd | `minor` | `1.7.1` → `1.8.0`; `1.4` → `1.17.2` |
| 3rd or later | `patch` | `3.14.0` → `3.14.1`; `7.2.2.88465` → `7.2.2.88470` |

The level is `?` when the versions don't look semantic: either side has only one component (build numbers such as `Build 4200` → `4215`), the first component is 1000 or more (dates such as `2024.10` → `2024.11`), or the level can't be found from the shared prefix. For `--level`, `?` counts as `major`, so a limited run never applies an update whose size is unknown.

### 5.3 Application inventory

Applications are discovered in `/Applications` and `~/Applications` by reading each bundle's metadata (identifier, short version, build, App Store receipt, Sparkle feed). A bundle with unreadable metadata is skipped without affecting others; metadata containing characters that the platform's own parser tolerates but strict XML rejects is still read.

### 5.4 Application ownership and routing

Each app is reported by exactly one source:

| App kind | Reported by |
|---|---|
| Has an App Store receipt | App Store plugin |
| Apple system app | OS updates (not listed individually) |
| Installed as a Homebrew cask | Homebrew plugin |
| Claimed by a vendor plugin | That plugin |
| Everything else | Generic apps plugin |

For the generic apps plugin, the version oracle is, in order:

1. The public Homebrew cask catalog, matched by bundle name, then bundle identifier, then display name. Cached for six hours.
   - The bundle name is matched against the name the cask *installs* the app under. A cask that renames its app (`BackblazeRestore.app` installed as `Backblaze Restore.app`) is indexed under the new name, so it doesn't claim a different app that happens to share the source name.
   - A cask that provides only a manual vendor installer (e.g. `Backblaze Installer.app`) has no bundle to swap in. Its row is `manual` ("vendor installer; update in-app"), so renovo doesn't download an image it can't use.
   - With config `skip_auto_updating`, apps whose cask is marked as self-updating are also `manual`.
2. The app's own Sparkle update feed. Beta-channel entries are ignored, and non-standard feed namespaces are tolerated.
3. Otherwise, `unknown` with the reason.

Apps listed in `skip_apps` are reported as `managed` ("skipped (config)"), with nothing to apply, whichever plugin reports them: the core applies it to every row that names the app it updates (app rows, Homebrew cask rows, updater rows).

### 5.5 MDM (Iru/Kandji) baseline policy

- MDM library items are only visible when running under `sudo`. Without it, an MDM row says to rerun with `sudo`.
- Library items are matched to installed apps by name, plus an explicit app→item map in config for items whose names differ.
- The MDM version is treated as the minimum baseline:
  - If a newer version is available from a direct vendor download, that wins (note: "newer than Kandji baseline").
  - Otherwise, if the app is MDM-managed, the update is applied by triggering the MDM library item.
  - Otherwise, the row says to update in-app.
- MDM-managed apps with no version source show `managed`.

### 5.6 Operating-system updates

- Available updates are listed with their title and whether they require a restart.
- Minor updates within the installed major version are applicable, but only with `--os`.
- Major-version upgrades are `manual` ("install from System Settings").

## 6. Applying updates

1. Run a full check with the same filters.
2. Select items with status `update` that have an apply action and are no larger than `--level` (§5.2), excluding opt-in sources unless `--os` is given.
3. Show the current-state table, with rows selected by `--status` (§4.3).
4. Skip any item that would update an app `renovo` is running inside — its terminal, or an editor's integrated terminal — found by walking the process tree to every enclosing `.app` bundle and matching it against the app bundle each row updates (app rows, Homebrew cask rows via the cask's app, updater rows). Each skip prints a red `✗` error naming the app and is recorded as `skipped` in the results and manifest. (`TERM_PROGRAM` is not used: wrappers such as cmux report the terminal engine they embed, not themselves.)
5. Show the list of items to update; confirm unless `--yes`.
6. Create a snapshot directory named for the current timestamp and write it before any change:
   - a manifest of every checked item with its pre-apply state and undo descriptor
   - an inventory contributed by plugins, written concurrently: Homebrew bundle and version list, application list with versions, global npm packages
   - an apply log capturing every command run and its output
7. Apply items one at a time, in plugin apply order, each with a live status line (§4.6). Updates never run in parallel.
8. After each item, record its result (`applied`, `failed: <reason>`, or `skipped: <reason>`, including `skipped: S pressed` (§6.2)) and rewrite the manifest, so an interrupted run still leaves an accurate record.
9. A failure is recorded and the run continues.
10. Print a results table and the undo command.

Apply order: Homebrew → Node/npm → uv/bun/Claude Code → standalone binaries → apps → MDM → updater → App Store → topgrade → macOS (last, as it may restart).

### 6.1 Direct application install safety

When an app is updated from a direct download:

- The download is streamed to a workspace and checked against the published checksum when one exists.
- Archive type is detected from content, not the URL: zip, tar, disk image, or installer package.
- For app bundles:
  - The new bundle must pass deep code-signature verification.
  - It must be signed by the same developer team as the installed app.
  - Unsigned downloads are rejected.
- Installer packages must carry an Apple-issued signature, and may additionally be required to come from a specific Developer ID team (team ID, not name).
- If the app is running and `skip_running` is on (config or `--skip-running`), the item is skipped at once without asking the app to quit. Homebrew cask and App Store updates are not affected.
- Otherwise the running app is asked to quit without waiting on its reply, then given up to `quit_timeout` (default five minutes) to exit. An app still running after that — e.g. stuck on a save dialog — is skipped, and the run moves on to the next item. In a terminal, pressing `S` during the wait skips it immediately. The old bundle is moved aside, the new one copied in, and the old one restored if the copy fails. `S` can't interrupt this swap (§6.2).
- The app is relaunched if it was running: the new version, or the old one if the item was skipped or the copy failed.
- Ownership is decided before the swap. A bundle the invoking user owns is swapped as that user. Any other bundle (root-owned from MDM or a vendor installer) is swapped entirely under `sudo` (move aside, copy, restore on failure, remove the old copy), and the new bundle is given the old bundle's owner and group. Trying as the user first is avoided: `mv` and `ditto` succeed in `/Applications` while `rm` of root files fails, which would leave a root-installed app owned by the user.
- Workspaces are always cleaned up.

### 6.2 Skipping an item with `S`

While an item applies in a terminal, a background reader takes single key presses without Enter or echo. Pressing `S` skips the item at once, whatever it is doing:

| Item is… | Effect of `S` |
|---|---|
| Running a command (brew, npm, nvm, uv, curl, `softwareupdate`, the MDM CLI, …) | The command and every process it started are sent SIGTERM, then SIGKILL if they're still running 5 seconds later. The whole process tree is signaled because shells and installers don't all pass the signal on. Root-owned processes under a non-root run get it relayed through `sudo`. |
| Between commands | The next command is stopped as soon as it starts. |
| Downloading | The download stops at its next chunk. |
| Waiting for an app to quit | The wait ends. |

- The item is recorded as `skipped: S pressed` and the run moves on to the next item.
- Cleanup that follows a skip still runs, such as unmounting disk images, removing workspaces, and relaunching an app that was quit. Further presses during that item are ignored.
- **Steps that can't be skipped.** Steps where stopping midway could leave the item broken ignore `S` and say so on the status line, e.g. `can't skip while replacing Zoom.app: stopping midway could leave it broken`. These steps are:
  - the app-bundle swap (move aside, copy in, restore on failure), through to the relaunch
  - `installer -pkg`

  A press made just before one of these steps starts skips the item before anything changes.
- While a `sudo` password prompt is showing, the reader is paused and the terminal returned to normal mode, so it never swallows typed characters.
- Without a terminal (e.g. `--yes` from a script), there is no key reader.
- Standalone binaries download beside the target and move into place, so a skipped download leaves the old binary working.

## 7. Undo

- `undo <snapshot>` considers items whose result was `applied`, that are not already undone, and that match the filters.
- Items without an undo mechanism are listed as not undoable.
- After confirmation, undoable items are reverted in reverse apply order. Each success is timestamped in the manifest; failures are reported and the run continues. An undo log is written to the snapshot.

| Source | Undo mechanism |
|---|---|
| Homebrew formulae | Old version kept on upgrade; undo removes newer versions, relinks the old one, and pins it |
| npm globals, uv tools, bun, Claude Code CLI | Reinstall the previous version |
| Node (nvm) | Restore the previous default version (old version remains installed) |
| Standalone binaries with a versioned download (e.g. kubectl, acli, config-defined tools) | Reinstall the previous version in place |
| Apps updated through `updater` | `updater rollback`, only when updater keeps backups (`max_backups` > 0) |
| Apps, casks, App Store, MDM items, OS updates, pkg-installed tools | Not undoable; the snapshot records the prior version for manual recovery |

Snapshots record versions only; app bundles are not archived (a deliberate size trade-off).

## 8. Privilege model

- Run as the user: everything works except the MDM library. Steps needing root (pkg installs, OS updates, MDM actions, replacing root-owned apps) prompt for a password when reached; the command then runs with `sudo -n`, so a failed or unseen prompt fails the item rather than hanging (§4.6).
- Run under `sudo`:
  - MDM is included and no password prompts occur.
  - Only privileged steps run as root; every other command (Homebrew, nvm/npm, uv, bun, Claude Code, App Store, app quit/relaunch) runs as the invoking user, with that user's home and tool paths.
  - Files written under `~/renovo` are returned to the invoking user's ownership on exit.
- Running as root without an invoking user is refused.

## 9. Configuration

`config.toml`, created with commented defaults:

| Key | Purpose |
|---|---|
| `skip_apps` | App names never updated, by any plugin (reported as managed) |
| `hide` | Items hidden permanently: `PLUGIN` or `PLUGIN:ITEM` patterns with the same syntax as `--except` (§3.3), e.g. `["apps:Microsoft*", "*:zoom*", "aws"]`. They are added to every `check` and `apply` run's exclusions, so hidden items are never shown, counted, written to JSON or applied, and a hidden plugin isn't run at all. Unlike `skip_apps`, nothing appears, not even with `--status all`. `undo` ignores `hide`, so earlier updates can still be reverted. An app can be reported by different plugins (apps, a Homebrew cask, the App Store, a vendor plugin), so `*:name*` hides it from all of them. A bare string is accepted as a one-item list, and a pattern whose plugin part matches nothing gets the usual warning |
| `quit_timeout` | Seconds to wait for a running app to quit before its update is skipped (default 300) |
| `status` | Default `--status` selection for check and apply: a list of statuses, `["all"]` for every status, or empty (default) for every status except `ok` and `managed` |
| `level` | Default `--level` for check and apply: `"major"` (default, everything), `"minor"` (minor and patch) or `"patch"` |
| `skip_auto_updating` | `true` reports apps whose Homebrew cask says they update themselves without downloading and applying them (default `false`) |
| `skip_running` | `true` skips direct-download updates of running apps instead of quitting them (default `false`); `apply --[no-]skip-running` overrides it per run |
| `topgrade_heavy` | topgrade step IDs shown as `opaque` instead of `update` (default `["containers", "ollama"]`: large pulls). Like light topgrade rows, opaque rows have no versions, so they count as major for `--level` |
| `[kandji_apps]` | App name → MDM library item name, for items not named after the app (others match only an item that is the app's name, optionally followed by "for ...", "(Mac)" or a version) |
| `[[binary]]` | Ad-hoc standalone CLI tools. Fields: name, path, version command, version regex, latest source (GitHub repo or plain-text URL), optional install command template with version and path placeholders (enables apply and undo) |

Vendor CLIs with their own plugins are not configured here.

## 10. Plugin system

### 10.1 Principles

- One plugin per company or organization. A vendor with several products (e.g. Beyond Compare 4 and 5; Teleport `tsh` and `tctl`) uses one plugin; two vendors never share one.
- Plugins are discovered from the plugins directory at runtime. Files whose names begin with an underscore are ignored. The plugin's file name is its name in the table and in filters.
- A broken plugin degrades to one `error` row; it never stops the run.

### 10.2 Plugin contract

A plugin may declare:

| Declaration | Meaning | Default |
|---|---|---|
| Apply order | Position in the apply sequence and table sort | middle |
| Opt-in | Only checked and applied by `apply --os` (`check` still lists it) | no |
| Slow | Started first in the check pool | no |
| Owned apps | App names this plugin reports (removed from the generic apps plugin); a claims hook can add more | none |
| topgrade steps | topgrade steps this plugin covers; the topgrade plugin never lists them | none |
| Helper tools | Tool name → install command and what it enables | none |
| Fallback | Rows only stand in for apps no other plugin can version: a row replaces other plugins' `unknown` rows with the same name (case-insensitive) and is dropped if any other plugin gives that app another status. Matching sees only plugins that ran, so `--only <fallback plugin>` shows its rows unfiltered | no |

A plugin provides:

| Hook | Required | Purpose |
|---|---|---|
| check | yes, unless check-app is given | Return the plugin's rows. A plugin may list only outdated items unless the run shows `ok` rows (§4.3) |
| check-app | no | Instead of check: called once per installed app the plugin owns (in parallel), skipping apps the filters exclude |
| claims | no | More app names the plugin owns (e.g. every App Store app, every brew-installed cask's app). Resolved on demand, the first time a plugin asks, so filtered runs that don't need them skip the work |
| baseline | no | Per-app update channels (label and apply action, e.g. the MDM library), resolved on demand; app rows fall back to them when there's no direct download |
| undo | no | Reverts items whose undo descriptor isn't a generic "run this command" |
| snapshot | no | Writes additional inventory into the snapshot before apply |

### 10.3 Item model

Each row carries:

- a name
- the app bundle it updates, if any (for `skip_apps` and the running-terminal guard of §6, step 4)
- the current and latest versions
- a status
- a note
- an optional apply action (performed only during `apply`); it can signal "skip" to record the item as skipped rather than failed
- an optional undo descriptor, persisted in the manifest: either a command to run or plugin-specific data handed back to the plugin's undo hook

### 10.4 Shared services

The core offers plugins the following services, so vendor logic stays small:

- **Command execution:** privilege-aware (root vs. invoking user), with logging during apply; during apply, install commands feed the status line of §4.6, and every command can be stopped by `S` (§6.2).
- **Status steps:** a call that names the current step (e.g. `verifying code signature`) on the status line.
- **Skip support:** an `S`-aware sleep for plugin wait loops, and a way to mark a step that `S` must not interrupt (§6.2).
- **HTTP:** a shared, connection-pooled client with a consistent user agent and timeouts (GET and HEAD); GitHub API calls are authenticated with the user's GitHub CLI token when available.
- **Concurrency:** run independent lookups at the same time and collect their results in order.
- **Platform:** the CPU architecture spelled as a download URL wants it.
- **Tool versions:** the version a command-line tool reports, and version strings without a leading `v`.
- **Versions:** the comparison rules of §5.2.
- **App inventory and lookup:** §5.3.
- **Cask catalog:** lookup by installed bundle name, bundle identifier, display name, or cask token. Records carry the version, download, checksum, the app bundles it installs, whether the cask is manual-installer only, and whether the app updates itself. Refetched after 6 hours, only if it changed (ETag).
- **Sparkle feeds:** latest-release lookup.
- **Installers:** download with checksum and progress, disk-image mounting, the app installer of §6.1 (including the quit timeout), signed-package installation, and standalone command-line binaries (bare or inside a tarball) swapped in atomically, keeping a failed download for the next run.
- **Files:** atomic writes (temp file and rename) for caches and the snapshot manifest.
- **Row builders:**
  - app rows that apply the baseline-channel policy, optionally sharing one apply action across several apps installed by a single package
  - catalog-backed app rows
  - fixed-status rows (eol, managed)
  - rows for an app another app's installer versions (managed while the versions match, an update through the parent when they differ)
  - generic version rows that derive `update`/`unknown` from current and latest; given a reinstall-command template, they supply both the apply action (latest version) and the undo command (current version)
  - full-inventory rows for outdated-only plugins: installed (name, version) pairs not already listed, as `ok`

### 10.5 Plugin catalog

| Plugin | Source | Notes |
|---|---|---|
| `macos` | OS software updates | Opt-in; major upgrades `manual`; restarting updates applied last; outdated-only |
| `mas` | Mac App Store | Requires `mas`; not undoable |
| `kandji` | Iru/Kandji MDM | `sudo` only; offers its library as the baseline channel for app rows |
| `brew` | Homebrew formulae and casks | Formula undo via retained old versions; outdated-only |
| `node` | nvm default Node (same major) and global npm packages | Undoable; npm globals outdated-only |
| `uv` | uv-managed tools | Undoable; outdated-only |
| `bun`, `claude_code` | Respective self-managed tools | Undoable |
| `binaries` | Ad-hoc `[[binary]]` config entries | Undoable when an install template is given |
| `kubernetes`, `acli`, `aws`, `vagrant`, `ffmpeg` | Vendor CLIs outside package managers | kubectl (sha256-checked) and acli installed as standalone binaries and undoable; aws and ffmpeg report-only; vagrant applies via signed vendor pkg |
| `apps` | Generic `/Applications` checker | Cask catalog (with a token mapping for apps it can't match, e.g. Malwarebytes and Logitech Camera Settings), then Sparkle |
| `beyond_compare` | Scooter Software | Each major version checked within its own line |
| `teleport` | Teleport `tsh`/`tctl` | Pinned to installed major; flags newer majors; one package updates both |
| `topgrade` | One row per topgrade step active on this Mac, found by dry-running each step alone (in parallel) and cached in `cache/topgrade-steps.json` until topgrade's binary, `~/.config/topgrade.toml` or the covered steps change, or for 24 hours | No versions: light steps are `update` rows applied with `topgrade --only STEP --yes` on every apply; `topgrade_heavy` steps are `opaque`. Steps another plugin declares it covers (e.g. system, mas, brew_formula, brew_cask, claude_code, node, uv, bun) are never listed; microsoft_office is never even probed, because it ignores `--dry-run` and runs Microsoft AutoUpdate for real. No undo |
| `updater` | Apps the `updater` CLI reports outdated (`updater outdated --json`) | Fallback plugin; Homebrew formulas left to `brew`; applies one app at a time with `updater update --bundle-id` (majors included; `--level` gates them); undo via `updater rollback` only when updater's `max_backups` > 0 |
| `zoom`, `dynalist`, `filezilla`, `pingplace` | Vendor-specific latest-version sources | Some report-only (no stable download, or unsigned builds) |
| `backblaze` | Backblaze backup client and its bundled restore app | Client reported against the `backblaze` cask (manual installer, report-only; the client updates itself). The restore app is `managed`, or `manual` (rerun Backblaze's installer) when its version differs from the client's. The standalone `backblaze-restore` cask is a separate product and is never applied to it |
| `google_drive_shortcuts` | Google Docs/Sheets/Slides launchers | `managed` by Google Drive |
| `iru_self_service` | MDM Self Service app | `managed` by the MDM agent |
| `webex`, `nvalt`, `sequel_pro` | Discontinued products | `eol` with successor |

## 11. Non-functional requirements

| Area | Requirement |
|---|---|
| Performance | Full check of ~170 items completes in about 10 seconds on the reference machine; filtered runs execute only selected plugins |
| Concurrency | At most eight plugin checks at once; applies strictly sequential |
| Isolation | Any single plugin, bundle, feed, or network failure affects only its own rows |
| Security | Verified checksums where published; code-signature and team-ID continuity for apps; Apple-trusted signatures for packages; no unsigned installs; least privilege under `sudo`; replaced app bundles keep their original owner |
| Traceability | Every apply leaves a snapshot with pre-state, per-item results, and a full command log |
| API limits | GitHub lookups authenticate when a token is available, raising the limit from 60 to 5,000 requests/hour |
| Testability | Core logic (version comparison, update levels, selection, routing, parsing, CLI parsing, undo dispatch) is covered by automated tests |
| Portability | Self-contained; no setup beyond `uv` and the script itself |

## 12. Known gaps and open items

### 12.1 What has run live

Apply has run live 18 times on one Mac (October and December 2026, under the tool's earlier name), from the console and from snapshot logs:

| Path | Live result |
|---|---|
| Direct app installer, zip | About 25 installs, including apps that were running (quit, swapped, relaunched) |
| Direct app installer, disk image | Several installs, including images whose bundles carry Finder info |
| Direct app installer, signed package | One large vendor package, through `sudo` |
| Root-owned bundle swap under `sudo` | One install |
| Homebrew formulas and casks | About 50 formula and several cask upgrades |
| App Store (`mas`) | Two upgrades; one failed once on a transient `mas` error and succeeded on the next run |
| updater | One app, across a major version |
| topgrade | 11 light steps in one run |
| Whole run under `sudo` | Once: five disk-image installs succeeded and every zip install failed (the workspace bug below) |

Those runs found five bugs, all fixed:
- Packages downloaded without a `.pkg` extension were rejected by `installer`; downloads now keep their kind's extension.
- Some disk images leave Finder info on files inside the bundle, which `codesign --strict` rejects; it is now stripped before verifying.
- A `sudo` password prompt could hide under the live status lines and hang the run; prompts now appear only when needed, with the live lines paused (§4.6).
- Under `sudo`, the install workspace was created by root, so extraction running as the invoking user failed with "Permission denied"; the workspace now belongs to the invoking user. **This fix has not yet run live.**
- Ctrl-C printed a Python traceback; it now exits cleanly (§3.5).

### 12.2 Still never run live

- The tar-archive install path.
- MDM-triggered updates, vagrant's package install, the acli and kubectl binary installs, and Node/npm, uv, bun and Claude Code updates.
- macOS system updates.
- Every undo path, including Homebrew keg undo: no undo has been run yet.

These are covered only by unit tests and code review.

### 12.3 Other gaps

- **topgrade can list steps that then fail.** A step counts as active when topgrade's dry run says it would run, which doesn't check that the tool works. Live, two steps failed at apply: one whose CLI was missing from `PATH`, and pnpm, whose global bin directory wasn't on `PATH`. They fail as ordinary `failed` rows.
- **Skipping a package manager midway is only as safe as the tool.** `S` stops brew, npm, nvm, uv, `softwareupdate` or the MDM CLI wherever they are. Most of them handle SIGTERM cleanly, but an interrupted Homebrew pour or npm global install can leave a partial install, and an MDM library item may keep installing in the agent after its CLI is stopped. Only the app swap and package installs are protected (§6.2).
- **The status line updates per output line.** A command that prints a partial line without a newline shows it only when it exits.
- **Resizing is handled only partly.** Live lines tolerate narrowing up to their 20-column margin; narrowing by more in one step can leave stale copies on screen. Printed lines and tables are never re-laid out. Full re-layout needs a full-screen interface.
- **The concurrency cap is not global.** The generic apps plugin runs its own pool of eight lookups inside one plugin slot, and several plugins run their own lookups in parallel, so more than eight operations can be in flight.
- **Teleport probing walks one release at a time.** Each step checks the next patch and the next minor together, but steps follow one another, so a large gap costs several round trips.
- **The cask catalog (~19 MB) is fully parsed on each run that needs it.** It is downloaded again only when it changed (ETag).
- **MDM library parsing depends on the CLI's plain-text output format.**
- **Bundle-identifier matching can still pick a sibling product.** A cask matched by its quit identifier rather than by app name may be a different distribution of the same app (as `backblaze-restore` is for the client's bundled restore app). Renamed-target indexing fixes the name match only; such vendors need a plugin claim, as Backblaze has.
- **Some judgments are inferences, not vendor statements:** Webex Meetings end-of-life; the PingPlace repository match.
- **Several vendors publish no checksum** (Zoom, Beyond Compare, Dynalist, acli). Integrity there rests on code-signature and team checks, or on HTTPS alone for CLI tarballs.
- **Sparkle EdDSA signatures are not verified.** Code-signature checks are the integrity gate.
- **Claimed-but-silent apps:** the Claude Code URL Handler is owned by the Claude Code plugin but not reported as its own row.
- **Large version jumps aren't guarded:** a kubectl several minor versions behind is offered as a normal update despite the client/cluster skew policy. It is labeled `minor`, so `--level patch` holds it back, but `--level minor` does not.
- **Update levels assume semantic versioning.** Vendors that don't follow it are labeled by position anyway: `0.x` minor bumps that break things show as `minor`, and nmap `7.991` → `7.992` or pcre2 `10.48` → `10.49` show as `minor`. Date versions are recognized only by a first component of 1000 or more, so `24.10` → `25.1` shows as `major`.
- **ffmpeg** has no native Apple Silicon build from its current source; Homebrew's build is the recommended replacement.

## 13. Proposed roadmap

| Priority | Proposal | Value |
|---|---|---|
| P1 | Live validation of the paths in §12.2 (undo first, on low-risk items) and a re-run under `sudo`, then a recorded test matrix per install path | Confidence in the core promise |
| P1 | Global concurrency limit shared by all plugins and nested lookups | Honors the eight-at-a-time requirement exactly |
| P1 | `apply --dry-run`: snapshot plan and commands without executing | Safe preview; easier review |
| P2 | Faster version discovery for CDN-probed products (Teleport): search by release listing or wider parallel probes | Removes the longest tail |
| P2 | A compact on-disk cask catalog index | Faster startup, lower memory |
| P2 | Per-plugin timeouts and timing in the report; auto-mark slow plugins | Predictable runtime; self-tuning order |
| P2 | Verify topgrade steps' tools before listing them (on `PATH`, runnable) | Fewer steps that fail at apply |
| P2 | Version-skew guards (e.g. kubectl within one minor of configured clusters; client/cluster majors) | Prevents incompatible upgrades |
| P2 | Per-app signer policy in config (e.g. allow ad-hoc signed builds for named apps) | Enables apply for apps like PingPlace |
| P3 | Optional bundle retention in snapshots for selected apps | True app-level undo when wanted |
| P3 | Snapshot retention policy and pruning command | Bounded disk use |
| P3 | Sparkle EdDSA signature verification | Stronger integrity for feed-sourced apps |
| P3 | Plugin scaffolding command, and an assisted "investigate unknowns" workflow that drafts vendor plugins | Faster coverage growth |
| P3 | Scheduled checks with desktop notifications and a status-only digest | Routine use without running it by hand |
| P3 | Optional adoption of unmanaged apps into Homebrew where a cask exists | Fewer bespoke update paths |
