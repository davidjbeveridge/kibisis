# Selective local skill directory

Python 3.11+; standard library only. Search/read uses no network, model, embeddings, or added MCP schemas. Automatic installation handling uses a local event watcher. Standalone global skill folders live under `~/.agents/skills`. Compatibility links keep existing installer and skill paths usable.

Codex's native picker and `$skill` invocation remain available. Bulk skills use the supported `agents/openai.yaml` setting:

```yaml
policy:
  allow_implicit_invocation: false
```

The skill remains enabled for explicit selection, but its name and description are omitted from the default model context. The default catalog currently contains only `imagegen`, `openai-docs`, and `skill-search`, with a 512-token cap as a growth guard. The pre-existing disabled `hatch-pet` remains disabled. Skill bodies and unrelated settings remain unchanged. Project installs receive the same explicit-only invocation policy.

```sh
~/.local/bin/skillq search "create Word document"
~/.local/bin/skillq search "deploy Cloudflare Worker" --json
~/.local/bin/skillq read agents/gog-cli
~/.local/bin/skillq stats
```

Search prints six ranked descriptions and paths by default, with no skill bodies. It groups byte-identical copies, while different same-name instructions require a qualified ID. `read` loads one complete skill and identifies its resource directory. Unknown/ambiguous names fail explicitly. `--full-text` also searches bodies locally; `--limit 1..30` controls the result count. Search never executes a skill.

`~/.config/skill-directory/config.json` lists source roots, intentionally excluded skills, the small default set, and `codex_command`. Sources are scanned on every query, so edits are visible immediately. Hidden/backup/resource trees are skipped and symlink cycles terminate. Search/read does not require a running Codex process.

## Automatic installation handling

On macOS, `python3.13 install.py` bootstraps the directory, consolidates known standalone global skill roots, and installs the automatic integration. The same command upgrades an existing installation. `--base-only` installs search and Codex policy without enabling consolidation or the watcher. The watcher requires a macOS login session, Swift, and a working `npx`. Put `~/.local/bin` before other npx installations on PATH for synchronous interception.

`skillq install SOURCE --global --agent codex` uses the shared installer. Omit `--global` for the current project. `skillq update` delegates to the same installer. Both also accept its original options. The watcher covers native and manual file installs independently of the invoking harness.

Global reconciliation handles standalone, user-owned skill directories in the supported home-level roots. It moves the whole skill directory, retains distinct variants, and deduplicates only complete matching trees (including resources and modes). Legacy locations remain symlinks. Private move receipts live at `~/.local/state/skill-directory/consolidation.json`; recoverable duplicate folders live under its excluded `.cache/consolidation` directory. The old base `--rollback` refuses after physical consolidation because its per-file receipts cannot undo directory moves safely. Automatic trigger removal does not undo directory moves. Managed plugins, bundled system skills, operator-disabled skills, pre-existing custom registrations, nonportable folders, and project trees retain their original ownership and locations.

Installed on this Mac: a transparent `~/.local/bin/npx` wrapper and the native macOS FSEvents LaunchAgent `local.skillq.automatic`. No follow-up registration or sync command is required for new global/project installs, custom destinations, or projects outside the home directory.

| Install path | Automatic behavior |
| --- | --- |
| `npx skills add …` / `npx skills update` | Runs the original npx with unchanged arguments, then applies the policy before returning. Global and current-project destinations are covered. Unrelated npx commands pass straight through. |
| Codex's shipped skill installer | The watcher detects the installed `SKILL.md`, registers custom destinations automatically, and applies the policy. Includes arbitrary `--dest` paths and external projects. No bundled installer patch. |
| Direct copies, absolute-path npx, bundled metadata regeneration | The same watcher registers valid owned skill files and applies the policy shortly after the filesystem event, including skill directories moved into place. This is asynchronous; allow a short delay before immediately starting a new chat. |

The watcher subscribes to local filesystem events, including paths outside HOME and writable mounted local volumes; mount/unmount notifications update subscriptions. It filters skill filenames and standard directory names before validating a skill. It never crawls the filesystem, executes skill instructions, polls, calls a model, or sends network requests. Package caches, `node_modules`, Git internals, fetched installer staging copies, and this package's isolated test fixtures are excluded. Only readable, current-user-owned files with valid skill frontmatter are candidates. Ordinary filesystem access controls still apply.

Custom skills receive explicit-only policy before a deterministic symlink is published. They get that symlink in the owning project's `.agents/skills` or the global `~/.agents/skills` directory. This is supported native discovery: Codex and `skillq` can select/read the skill while its resources remain at the original destination. A private `~/.local/state/skill-directory/registrations.json` records source, scope, and alias. Scope comes from standard layout, nearest Git/Hg root, AGENTS/CLAUDE instructions, or known Codex project configuration; a directory without a project marker is treated as global. No user-created alias or other destination is overwritten. Operator-disabled skills are not reintroduced through aliases. Alias creation is included in the canonical recovery ledger.

Discovery is triggered by installation, edits, and skill-directory moves. Existing untouched arbitrary directories are not crawled. Previously registered destinations are reconciled at startup. External-project behavior was verified with previously unknown projects in `/private/tmp`; physical-drive mount notifications are implemented but no removable drive was available for a live mount test. Network volumes are not included by automatic mount enumeration.

Search adds only the current project's ancestor skill directories, stopping at its Git root; sibling project skills stay out. The watcher can update project metadata without adding that project's catalog to global discovery. Its generated `agents/openai.yaml` files are ordinary project files; include them in a commit if the policy should travel with the repository. Existing interface metadata, dependencies, other policy settings, and operator-owned disables are preserved. Malformed skills are skipped without preventing valid installs from being optimized; numeric status reports the issue. Registration collisions are reported as errors and preserve the existing path.

The wrapper requires `~/.local/bin` ahead of the original npx on PATH, as it is on this Mac. Already-running shells may need `hash -r`; absolute npx invocations still have the asynchronous watcher. Check or repair locally with:

```sh
command -v npx
launchctl print gui/$(id -u)/local.skillq.automatic
cat ~/.local/state/skill-directory/automatic-status.json
cat ~/.local/state/skill-directory/watcher-status.json
~/.local/bin/skillq auto-sync
```

Private status contains timestamps, policy/registration counts, process health, and generic errors; it never stores commands, prompts, hook payloads, or skill bodies. Recovery snapshots and project-registration paths are private. A working Python 3.13 executable is pinned in this Mac's service configuration; the search utility itself requires only Python 3.11+ stdlib. The installed default Python 3.14 has a broken `plistlib`/libexpat import, so use `python3.13` for the service installer.

Plugin-version discovery refreshes automatically at watcher startup and on plugin installation/version-directory or runtime registry events. `skillq sync-codex` remains available as an explicit repair. Ordinary skill installs use fast local synchronization without starting another Codex process. Codex may regenerate its bundled system metadata when switching CLI versions; the watcher restores explicit-only policies automatically. Earlier conversation history cannot shrink retroactively.

Codex lifecycle hooks are supported as an optional additional synchronization point:

```sh
python3.13 ~/.local/share/skill-directory/install_automatic.py --with-hooks
```

They are **not registered by default**. OpenAI requires human review/trust of each new hook definition in `/hooks`; this installer never writes trust hashes or bypasses that boundary. The wrapper and watcher work without them. Existing operations hooks remain unchanged.

Current native inventory and default-prompt checks are recorded in `registration-final-checks.json`. The rendered default catalog still has exactly three skills; only the pre-existing `hatch-pet` is disabled. Backend picker availability and explicit activation are verified; a visual picker interaction was not completed.

## Other harnesses


Bootstrap adds a compact search instruction for installed Claude Code, Pi, OpenCode, and fx. It puts Skillq's launcher directory first on PATH in Bash, Zsh, and installed Fish shells. In a new terminal, use the ordinary commands below. Package-managed executables stay at their original paths and the launchers resolve them through PATH on every call.

| Command | Behavior |
| --- | --- |
| `codex` | Standard Codex launch. The native picker stays enabled and default context keeps the three core skills. |
| `pi` | Disables native skill loading with `--no-skills` and appends the shared search instruction. |
| `claude` | Uses `--disable-slash-commands` and appends the shared search instruction. Use Skillq for skill discovery in these sessions. |
| `opencode` | Adds the shared instruction and denies the native skill tool for that launch through a config overlay. |
| `fx` | Sets the native skill catalog budget to zero and uses the global search instruction. |

The launchers retain the working directory, caller arguments, and configured model and provider. Recognized maintenance commands pass through with their original arguments. For one launch with the native catalog, use `SKILLQ_NATIVE_SKILLS=1 claude` or the equivalent for the other harnesses. Absolute executable paths, pre-existing shell aliases, and processes that bypass the configured shell PATH use native behavior. For a custom shell startup file, prepend `~/.local/share/skill-directory/bin` to PATH. The explicit `skillq run <harness>` form remains available.

OpenClaw, Hermes, and Paperclip were absent on the verification host. Their standalone file roots are recognized by consolidation, and local agents with shell/file tools can use `INSTRUCTIONS.md` in their own instruction surface. Managed stores, custom home overrides, hosted agents, and native catalog controls for these three are outside the verified integration.

## Validation and recovery

Run `python3 test_skillq.py` for metadata preservation, discovery, version filtering, explicit-only migration, operator-disable preservation, and idempotent synchronization. Run `python3 test_install.py` for installation, default-prompt omission, search/read, metadata recovery, and safe rollback in an isolated home. Run `python3 test_automatic.py` for project scope, installer interception, malformed metadata, concurrency, and private status. Run `python3 test_registration.py` for custom/global/external registration, aliases, scoping, cache exclusion, collisions, core-name handling, and operator disables. The full suite currently has 38 tests. `registration-live-evidence.json` records installed-service custom destinations, unknown external projects, direct copies/moves, native invocation, cache exclusion and real offline npx. `automatic-live-evidence.json` records the earlier real npx global/project installs, the shipped Codex installer with only its repository transport replaced by a local fixture, watcher effects, and native picker/prompt checks. Explicit skill activation was verified against a local HTTP request capture with zero model calls; visual picker interaction was not tested.

Recovery snapshots are under `~/.local/state/skill-directory` (0700 directory, 0600 files). They may include private configuration; do not publish them. Remove automatic interception/service while keeping the existing selective skill setup:

```sh
python3.13 ~/.local/share/skill-directory/install_automatic.py --remove
```

Temporarily stop its watcher with `launchctl bootout gui/$(id -u)/local.skillq.automatic`; the npx wrapper remains active. Load it again with `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.skillq.automatic.plist`. To undo the entire setup:

```sh
python3 ~/.local/share/skill-directory/install.py --rollback
```

Rollback refuses to overwrite files changed after their recorded managed version, including regenerated bundled metadata. Reconcile those changes before strict rollback. Original recovery snapshots are retained. Existing operational skill packages are not deleted.

OpenAI documents explicit-only invocation in [Build skills](https://developers.openai.com/codex/skills/#optional-metadata). The 512-token catalog budget is documented in the [configuration reference](https://developers.openai.com/codex/config-reference/). Other-harness examples use installed Pi docs, installed Claude CLI help, [OpenCode skills](https://opencode.ai/docs/skills/), and [fx skills](https://fx.sh/docs/capabilities/skills).

Hook trust requirements: [Codex hooks](https://developers.openai.com/codex/hooks/#review-and-trust-hooks).

Automatic integration removal keeps registered picker aliases and explicit-only policies. Full rollback includes its recorded aliases and refuses to remove a path that the user has replaced.

## Existing-installation backfill

A one-time local filename inventory was run on 2026-10-23 to find existing custom destinations and project installations outside the current workspace. Filename hits were deduplicated across macOS Data-volume aliases. Caches, backups, temporary/session/CI copies, source-only installation bundles, disabled/stale plugin versions, and the pre-existing disabled skill were excluded. Synced read-only project mirrors were preserved.

The backfill covers 503 eligible installations and adds 53 picker links (24 global, 29 scoped to their projects). Ten legacy skills needed `name`/`description` frontmatter; their original instruction bodies were preserved and the resulting files passed the Codex skill validator. Private file inventories, preservation hashes and recovery receipts remain under `~/.local/state/skill-directory`. The sanitized final report is `existing-discovery-verification.json`.

The desktop uses two picker backends: ordinary installations appear in `skills/list`, while enabled remote/local marketplace skills appear through `plugin/read`. Verification checks both and checks default prompt rendering within each discovered owner scope. Project skills stay within their owning project; this backfill does not install source-library bundles globally.

Dedicated watcher workers now have a hard 20-second deadline. Normal event/install sync reads only the relevant registered projects; startup reconciles known registrations. A stalled read exits with code 124 and releases the shared lock, so it cannot block other installers indefinitely. The native watcher's status reports the worker exit code. No model, provider, hook, or trust setting is changed by registration.

Enabled local plugins use their live source folders from Codex's installed-plugin snapshot, rather than a same-version cache mirror. Remote packages still use exact installed versions.

## Durability recheck — 2026-10-28

Re-tested the shipped Codex Skill Installer (repository transport supplied by a local fixture), real current `npx skills` 1.7.4 global/project installs, direct copies, custom destinations, and external project scope. Npx policy synchronization completes before returning. Other installers use asynchronous filesystem events and can take a few seconds. Existing login sessions/shells that bypass the wrapper still have the watcher backstop.

The recheck found and fixed plugin-update gaps: whole version directories can be moved into place without individual skill-file events; active runtime sources may live under otherwise excluded `.cache` paths; and desktop context can use active cached copies even when the search index correctly prefers live local sources. The watcher now recognizes those events, refreshes the native enabled-plugin snapshot outside the shared lock, and repairs both live sources and exact active cache copies. Cache mirrors are policy targets, not extra search entries; stale and disabled package versions remain excluded. Ordinary skill installs still avoid starting a Codex process. Policy writes do not recursively trigger another plugin refresh.

Service upgrades restart an unchanged LaunchAgent definition with `launchctl kickstart`, avoiding a bootout/bootstrap registration race. A live restart verified startup reconciliation, `RunAtLoad`, and `KeepAlive`; an OS reboot was not performed. Runtime and plugin-version rename tests passed against the running service. The default catalog was checked after repair and contains only the three core skills. Existing text already in a conversation is not removed retroactively.

Current evidence: `durability-live-installs.json`, `durability-update-events.json`, `durability-service-restart.json`, and `durability-verification.json`. The 38-test suite includes event-classifier, cache-mirror, failed-refresh isolation and source-discovery regressions. Readable, current-user-owned, valid `SKILL.md` folders are required; excluded temporary/cache artifacts and non-file skill stores are not treated as ordinary installs. Network downloads/authentication remain the original installer's responsibility.
