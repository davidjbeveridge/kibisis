# Adopt existing skills (legacy migration)

No uninstall, reinstallation, directory move, or global filesystem scan is
required. The consolidated package can reuse the current Skillq installation
and its config, or discover standalone skills from a bounded list of known
native directories. Adoption is intentionally separate from native activation.

## 1. Preview an existing installation

Install the combined package in an isolated virtual environment or use
`python3 -m capreg` from the reviewed checkout. Do not replace an old PATH
entry or stop an existing service just to test this migration.

```sh
STATE="$HOME/.local/share/capability-registry/migration"
mkdir -p "$STATE"
chmod 700 "$STATE"
capreg legacy-skills-plan --out "$STATE/plan.json"
```

If the previous Skillq config at
`~/.config/skill-directory/config.json` exists, the plan preserves its source
names/order, custom roots, plugin roots, exclusions and settings. Additional
recognized native roots are reported, not silently added. Use
`--include-native` to explicitly include them. For a nonstandard old
installation use `--legacy-config /absolute/path/config.json`.

Without a previous config, the plan discovers existing standalone global
roots for Codex, the universal Agent Skills directory, Claude Code, Pi,
OpenCode, fx, OpenClaw, Hermes, Paperclip, Antigravity, Gemini CLI and Cursor.
It does not read arbitrary app caches or install plugins. Existing explicit
plugin roots are retained, not rediscovered or enabled automatically.
Review any harness-specific disablement/managed store that is not represented
in Skillq or the native Codex skills config before adding it.

The local plan contains file paths, hashes, existing configuration,
unreadable entries, same-name variants and broken symlinks. Native Codex
config bytes are not included: only their digest and disabled skill paths
are recorded. Both legacy Skillq exclusions and native Codex explicit
disables are retained. Keep this plan private and outside Git/peer sync.

For one project, supply `--project /absolute/path/to/project`. That scope is
used for inventory and its Codex disables; project skill directories are not
added to the global root list. Separate projects remain separate.

## 2. Adopt in place

Inspect the plan and use its returned SHA-256:

```sh
capreg legacy-skills-adopt --plan "$STATE/plan.json" \
  --expected-sha256 REVIEWED_PLAN_SHA256 \
  --out "$STATE/skillq-adopted.json"

SKILLQ_CONFIG="$STATE/skillq-adopted.json" skillq stats
SKILLQ_CONFIG="$STATE/skillq-adopted.json" skillq search "PDF tables"
```

The adoption command recomputes the inventory and refuses stale plans. It
only writes a new private configuration file, never overwrites the existing
one, and neither changes skill bodies nor registers/activates native skills.
If you selected a project, use that project's working directory for Skillq,
or pin the same scope in the bundled registry adapter:

```sh
capreg skillq-bundled-contract --skill-config "$STATE/skillq-adopted.json" \
  > "$STATE/bundled-contract.json"
# Add --cwd /absolute/project/path for a project-specific contract.
capreg skillq-metadata --contract "$STATE/bundled-contract.json"
```

Keep the machine-local contract and activation decisions separate from
shared registry layers. Legacy Capability Registry config/ledgers,
credentials and other native MCP entries remain unchanged.

## 3. Selective native invocation and existing services

In-place adoption is a discovery migration, not an automatic native
cutover. Users who already installed Skillq can continue using the legacy
`~/.local/bin/skillq`, native launcher integrations, original config, and
watcher. The bundled source preserves the original installer and its
existing paths, service labels and recovery receipts. The package's
`skillq-setup` is an explicit native installation/upgrade operation;
on macOS the existing installer upgrades its managed assets through its
original automatic installer, rather than creating a second watcher.

For fresh users who want native context optimization, review the inventory
first, then run the existing `skillq-setup --base-only` or (on macOS) the
automatic installation. This is a separate change to Codex policy and,
with automatic setup, possible physical consolidation of eligible global
skill directories. Do not use it merely to inventory skills. The installer
writes its default config; it does not automatically install the alternate
adopted config or register arbitrary managed/native plugin stores.

Use an explicit reviewed configuration to run `skillq sync-codex` only
when ready to change invocation metadata. Keep existing custom paths and
native disablement settings; do not globally expose project skills.
Review the original Skillq installer/recovery documentation for launcher
and hook behavior, consolidation receipts and rollback restrictions.

The old repository does not need to be deleted and its installed clients
need not be uninstalled. Stop using an alternate adopted config simply by
unsetting SKILLQ_CONFIG and reverting the bundled adapter binding through
the existing registry plan/rollback mechanism. No files were relocated
during adoption. No full native installer/service cutover was verified on
a production Mac by this migration.
