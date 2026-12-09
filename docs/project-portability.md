# Machine-local projects and workspace portability

The project registry is independent of inference, credentials, conversation history,
and native trust. Its purpose is a shared list of existing local folders/workspaces
and harness-native project bindings. Keep it outside Git and peer metadata; these
absolute paths and IDs are machine/account-specific.

## Supported surfaces

| Harness | Inventory | Native registration / open | Limit |
| --- | --- | --- | --- |
| Codex | Experimental app-server project/list, paginated; older desktop saved-workspace roots import | Reviewed additive project/create; codex app <directory>; CLI -C and --add-dir | Server inventory is not proof of the desktop renderer/sidebar; rootless and remote projects excluded |
| OpenCode V2 | GET /api/project on explicitly selected loopback server | Reviewed GET /api/location with location[directory], re-list to verify; desktop deep link | Can load normal project config/plugins; no bulk UI manipulation; existing archived projects, ambiguous clones, nested/worktrees and multi-root projects excluded |
| OpenCode V1 | GET /project or captured project-list JSON | CLI open by directory | No verified bulk native registration |
| Claude Code | Path keys only in explicit ~/.claude.json projects map | Start Claude in project cwd, --add-dir for extra roots | Do not fabricate trust/history entries or write ~/.claude.json |
| Antigravity (agy) | Explicit selected project name, native ID and folders | --project=<native ID> or --new-project for a single unbound root, interactively | Project settings and permissions stay native; no verified project-list/write API or inferred private project-file schema |
| Pi, fx, Gemini CLI, Cursor | Explicit local folder list | Launch in cwd (Cursor opens directory) | No automatic native list write; multi-root launch refused if unsupported |

Adapters are version-sensitive and need qualification on the actual installed
clients. References: [Codex project RPC protocol](https://github.com/openai/codex/blob/main/codex-rs/app-server-protocol/src/protocol/v2/project.rs),
[OpenCode API](https://opencode.ai/docs/api),
[OpenCode location implementation](https://github.com/anomalyco/opencode/blob/dev/packages/core/src/location.ts),
[OpenCode deep-link implementation](https://github.com/anomalyco/opencode/blob/dev/packages/app/src/shell/deep-links/machine.ts),
[Antigravity project documentation](https://antigravity.google/docs/projects),
[Claude project state](https://code.claude.com/docs/en/settings).

Exact canonical root sets define local identity. Different clones and different
multi-folder groups remain distinct. A name conflict is not resolved by merging
unrelated roots; select the exact catalog ID. Import is additive, preserves the
first reviewed name/order, and refuses conflicting native IDs rather than
rewriting bindings. A native deletion, archive, rename, or account switch never
automatically deletes/renames other harness projects. Use separate catalogs for
separate accounts or native stores if their identities conflict. There is no
automatic path remapping between computers.

## Start from your existing projects

Use a private directory (resolve any symlink ancestors first):

    P="$HOME/.local/share/capability-registry/projects"
    mkdir -p "$P"; chmod 700 "$P"

Capture a native app-server project inventory with an absolute real executable
and its reviewed SHA-256, and explicit local CODEX_HOME:

    capreg projects-capture-codex --executable /absolute/codex \
      --executable-sha256 REVIEWED_BINARY_SHA256 --codex-home "$HOME/.codex" \
      --out "$P/codex.json"

This starts a short-lived local app-server, performs initialize and project/list
only, and drops metadata, threads, recency and other state. It does not call a
model. It cannot guarantee the running desktop renderer uses that exact store.
Use an isolated test home first. An unsupported RPC fails closed; no database
editing fallback is attempted. The legacy desktop format is read-only and
refuses the newer local-projects layout.

For an already-running, explicitly selected local OpenCode server:

    capreg projects-capture-opencode --endpoint http://127.0.0.1:4096 \
      --version opencode-v2 --out "$P/opencode.json"

Use the actual server origin, not an assumed port. Only literal loopback HTTP
is allowed; no redirects, proxies, remote access, session export or implicit
auth credential extraction. Authentication-required servers currently block.
OpenCode V1 uses the version-specific /project adapter instead.

For Antigravity or other project stores without a qualified list API, create
an explicit export in the private directory (select real roots and native ID):

    {"projects":[{"name":"Example","roots":["/absolute/project"],
                  "harness":"agy","nativeId":"reviewed-local-project-id"}]}

The native ID is optional if the harness binding is omitted. The export is
not an Antigravity native file format and must not be installed into its config.

Review and combine sources:

    capreg projects-import-plan --state "$P/catalog.json" \
      --source codex-rpc "$P/codex.json" \
      --source opencode-v2 "$P/opencode.json" \
      --source claude-local "$HOME/.claude.json" \
      --source explicit "$P/selected.json" --out "$P/import-plan.json"

    capreg projects-import-apply --plan "$P/import-plan.json" \
      --expected-sha256 REVIEWED_IMPORT_PLAN_SHA256

Only provide sources that exist and that you intend to combine. The Claude
adapter reads only project path keys into the result, not trust decisions,
MCP definitions, account details, or metrics. The local plan contains source
paths/hashes and the proposed project catalog. A stale source or catalog
blocks apply. Original files are not edited.

Add a new project or launch an existing one without changing its native
permission configuration:

    capreg projects-add --state "$P/catalog.json" --name Example Project \
      --root /absolute/example-project
    capreg projects-list --state "$P/catalog.json"
    capreg projects-open --state "$P/catalog.json" --project Example Project \
      --harness claude --execute

Without --execute, projects-open previews the fixed argv only. The native
tool owns its interactive permission and setup flow. The OpenCode desktop
deep link uses the macOS open command and can prompt for confirmation or
create a new native session; do not run it as a bulk background registration.
Antigravity --new-project is also an explicit interactive operation, not an
idempotent background registration. Import its reviewed ID afterward.

## Register missing projects natively

Preview each destination, inspect the exact plan, then apply:

    capreg projects-projection --state "$P/catalog.json" --harness codex
    capreg projects-codex-plan --state "$P/catalog.json" \
      --executable /absolute/codex --executable-sha256 REVIEWED_BINARY_SHA256 \
      --codex-home "$HOME/.codex" --out "$P/codex-plan.json"
    capreg projects-codex-apply --plan "$P/codex-plan.json" \
      --expected-sha256 REVIEWED_PLAN_SHA256 --out "$P/codex-after.json"

Codex creation is additive, uses stable idempotency keys and verifies the
native app-server list. It never modifies thread assignments, existing
project roots/names, native permission grants or renderer state. For OpenCode
V2:

    capreg projects-opencode-plan --state "$P/catalog.json" \
      --endpoint http://127.0.0.1:4096 --out "$P/opencode-plan.json"
    capreg projects-opencode-apply --plan "$P/opencode-plan.json" \
      --expected-sha256 REVIEWED_PLAN_SHA256 --out "$P/opencode-after.json"

The location API persists project discovery and may load normal native project
configuration and plugins. Review each folder before approving; this is not
a read-only action even though its HTTP method is GET. No session creation
is requested. Archived projects are not automatically reopened; existing
bindings that disappear are not recreated. It refuses nested/linked worktree
roots; native canonicalization can still expose a clone conflict, which blocks
further registration. It never rewrites the native database. Neither adapter
proves that a desktop sidebar renders the registered project.

If either batch is interrupted, prior successful native registrations can
remain. Capture again, review a new additive plan, and import the resulting
native IDs via projects-import-plan/apply. No destructive automatic rollback
of native projects or sessions is performed. Each pass limits registration to
32 missing projects. The actual installed desktop/server combinations need
isolated and live qualification.

## Periodic discovery

Review a source configuration JSON such as:

    {"schemaVersion":1,"sources":[
      {"kind":"file","format":"claude-local","path":"/absolute/.claude.json"},
      {"kind":"opencode","version":"opencode-v2","endpoint":"http://127.0.0.1:4096"},
      {"kind":"codex","executable":"/absolute/codex","executableSha256":"REVIEWED_SHA256","home":"/absolute/.codex"}
    ]}

Each source is explicit; no broad home crawl. A periodic tick re-reads all
sources and adds new project metadata and compatible bindings under a lock.
The approved source configuration is pinned; the inventories themselves can
change. If a configured source fails, the catalog stays intact. No native
registration, permission changes, session launch or deletion occurs in a tick.
Keep optional/offline harnesses out of an always-on source list or run
separate reviewed imports when available.

    capreg projects-sync-tick --config-file "$P/sources.json" \
      --expected-sha256 REVIEWED_SOURCE_CONFIG_SHA256 --state "$P/catalog.json"

Use the daemon's projects lane for periodic discovery. This is a shared
project catalog with supported native projections, not a claim of full
bidirectional native sidebar parity for every vendor. Repo-owned AGENTS.md,
portable skill folders and reviewed project capability overlays travel via
their own existing mechanisms; native model, account, trust, permissions,
worktree setup, hooks, sessions and MCP credentials are not copied from one
harness into another. A future desktop UI should use this same backend and
surface unsupported projections and conflicts clearly.
