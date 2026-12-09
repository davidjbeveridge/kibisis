# Install, bootstrap, and upgrade

Prerequisites: macOS or Linux, Node.js 18+, npm/npx, Git, Python 3.11+. Install code from the public source repository until the npmjs release is available:

```sh
npx --yes --ignore-scripts --package='git+https://github.com/davidjbeveridge/kibisis.git#main' -- kibisis --setup
```

For an exact reviewed release, replace `main` with a full commit SHA. Omit `--setup` to install code only. The stable launcher is `~/.local/bin/kib`, with verified versions and an atomic current link under `~/.local/share/kibisis`. The installer does not install runtime prerequisites, rewrite shell profiles, or grant native permissions. Add the launcher directory to PATH as needed.

```sh
~/.local/bin/kib doctor
kib setup --plan-only
kib setup
```

`kib setup` reviews recognizable legacy command changes; noninteractive use previews by default. `--yes` applies recognized changes. For precise recovery and additional source paths use `kib migrate --help` and `kib migrate --apply PLAN_PATH --expected-sha256 PLAN_HASH`. The private plan/receipt records exact reversible edits. Restart affected harnesses and reload reviewed services after applying. See [harness migration and retirement](harness-migration.md).

For a new installation, read-only discovery works without modifying native configuration. `kib skills-setup --base-only` installs the legacy-compatible selective-skill integration on a fresh machine only; then use `kib setup`. Do not rerun this old installer over an existing migrated library.

```sh
kib upgrade --ref REVIEWED_GIT_COMMIT
kib upgrade --source /absolute/reviewed/checkout
kib rollback
```

Published registry upgrades will use `kib upgrade --check`, `kib upgrade`, or `kib upgrade --version VERSION`. The new public source version has not been published to npm. A previous private registry package does not establish availability on npmjs.com.

Code rollback is separate from `kib migrate --rollback RECEIPT --expected-sha256 HASH`. Do not use code rollback to undo native or data changes. Keep state and receipts private.

## Update managed installs

`kib update --check --global` checks the recorded sources for global skills.
`kib update --project --yes SKILL_NAME` refreshes a named project skill from its
recorded source. Run project updates from the project directory. Omit the name to
update the whole selected scope. These commands use the upstream skills installer
and its lockfiles. For copies installed from local paths, run
`kib update --restore-project --dry-run` to preview, then
`kib update --restore-project` to reinstall the entire project lockfile. This
can replace local edits and restores Git entries at their locked revisions.
The update check returns a nonzero status when it finds updates.
Skills copied or discovered without installer provenance need to be installed
from a reviewed source before they can receive source updates.

`kib update --kibisis` accepts the same source options as `kib upgrade`. Use
`--kibisis --ref SHA` for a reviewed Git release or `--kibisis --source PATH` for
a reviewed local checkout. `kib update --releases` accepts the same settings as
`kib skill-release-tick` and deploys only pinned subscriptions. Native vendor
tools and inventory-only entries retain the update lifecycle of their owner.

## Use Kibisis from Codex chat

Approved setup installs the bundled `kib` skill alongside the operator MCP.
In the Codex CLI or IDE composer, type `$kib` and select it. Use `$kib help`
for the command list or `$kib install OWNER/REPOSITORY` with a skill source.
In Codex CLI, `/skills` also opens the skill picker. In ChatGPT desktop,
look for `kib` in the Skills sidebar.

## Operator MCP

`kib setup` previews global Codex registration for `kibisis`. Approve the
preview or use `kib setup --yes` to apply it. The registration includes the
full operator MCP and reuses Node and the SDK from a recognized Kibisis bridge
when available. On a fresh Codex install, supply the installed SDK explicitly
with `kib setup --operator-sdk-root /path/to/node_modules/@modelcontextprotocol/sdk`.
The npm bootstrap accepts the same flags after `--setup`. Setup preserves any
existing `kibisis` entry, including its configured tool selection. Start a
new Codex session to discover the tools.

For another trusted local MCP client, use this stdio command with an existing Node
installation and the installed MCP SDK directory.

```sh
kib serve-operator-mcp --sdk-root /path/to/node_modules/@modelcontextprotocol/sdk \
  --allow check-updates --allow update --allow doctor
```

Use `--all` to expose every public Kibisis operator command to that client.
The existing profile-scoped capability MCP is a separate server. The transport
entry points themselves start servers and are configured in the client.

Each operator command has its own tool, such as `kib_update`, `kib_upgrade`,
or `kib_projects_list`. Supply the command's flags and operands in the
`arguments` array. Registry tools also accept `configs` in layer order.
Call the corresponding tool directly for update checks, Kibisis code upgrades,
and pinned release deployment. Pass `["--help"]` for command usage where the
CLI supports it. Tools use the server's working directory and local user
permissions. Calls have no terminal input and return stdout and an exit status.
Grant `--all` only to clients you trust with the full local CLI.
