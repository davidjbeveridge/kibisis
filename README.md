# Kibisis

**Equip your agents. Take their capabilities anywhere.**

Kibisis (`kib`) is a local-first capability manager for coding agents. It unifies skills, reviewed MCP/CLI capabilities, project inventories, and skill learning so that switching harnesses does not mean rebuilding an agent's entire environment.

## Why this exists

Different agents discover skills, store workspaces, and configure tools differently. Installing the same skills repeatedly creates duplicate files, conflicting versions, and substantial migration cost. Loading every skill and tool definition into a model's prompt consumes context before real work starts. Skills also become stale unless there is a way to measure and improve them.

Kibisis began as two complementary tools: **Skillq**, a context-efficient local skill discovery engine, and **Capability Registry**, a scoped registry of tools and capabilities. Their consolidation makes one portable capability library possible without replacing a harness's native permissions, account, or inference settings. The aim is to install a capability once, discover it on demand, improve it through evidence, and use it across agents and machines.

## Install

macOS or Linux; Node.js 18+, npm/npx, Git, and Python 3.11+. No global Python dependencies. The source is public; **the new npm registry release is not published yet**.

```sh
npx --yes --ignore-scripts --package='git+https://github.com/davidjbeveridge/kibisis.git#main' -- kibisis --setup
```

This installs a versioned local release and starts a guided migration review. It does not automatically approve tools, install background services, or change native model settings. For a code-only installation, omit `--setup`. Use a reviewed commit SHA instead of `main` for reproducibility.

```sh
~/.local/bin/kib doctor
~/.local/bin/kib setup
```

Add `~/.local/bin` to PATH if your shell does not already include it. See [installation and bootstrap](docs/kibisis-install.md) and [harness migration](docs/harness-migration.md). If you prefer delegation, give your local coding agent the migration prompt in that guide.

## Quick start

```sh
kib stats
kib search 'extract tables from PDF invoices'
kib read QUALIFIED_ID_FROM_SEARCH
kib registry --help
kib projects-list --help
kib learn-prepare --help
kib --help
```

Existing Skillq installations are discovered in place. Without a legacy config, read-only discovery looks in recognized local skill roots. Search ranks metadata; only the selected skill body is loaded. `kib read` uses the qualified ID and its resource directory, so same-name skills and project scopes remain distinct.

Use `kib update --check` to check recorded skill sources and `kib update` to refresh them. Use `kib serve-operator-mcp` to expose selected Kibisis commands to a trusted local agent. [Update and MCP setup](docs/kibisis-install.md)

## Architecture

```text
 Codex   OpenCode   Antigravity   Claude   Other harnesses
   |         |           |          |          |
   +---------+-----------+----------+----------+
          reviewed adapters / native setup
                         |
               kib CLI / MCP facade
         +---------------+----------------+
         |               |                |
    skill discovery   capability       project
    and resources     metadata         catalog
         |               |                |
         +------ local configuration -----+
                         |
          optional local scheduling lanes
      learning | release delivery | peer sync
```

The Python core uses the standard library and reads ordinary skill files, rather than requiring a database or inference gateway. The existing Node MCP SDK supports a small facade for approved capability discovery and dispatch. Local bindings, activation ledgers, credentials and native trust decisions stay machine-local. Project roots and harness IDs are distinct from chat histories. The optional event watcher and periodic scheduler are separate from normal request handling. See [architecture](docs/architecture.md).

## Capabilities and current boundaries

| Area | Implemented | Remaining qualification or gap |
| --- | --- | --- |
| Skills | Scoped discovery, ranked metadata, exact reads, variant handling, legacy adoption | Native context/picker behavior varies by harness |
| Capability registry | Metadata, profiles, reviewed local bindings, bounded CLI and upstream MCP discovery/execution | Vendor/account-specific activations and new adapters require qualification |
| Projects | Local catalog, additive discovery, multi-root identities, Codex and OpenCode V2 native API adapters | Full native sidebar parity, Antigravity/Claude project APIs, authenticated OpenCode, cross-machine path mappings |
| Learning | Reach and SkillOpt/Sleep artifact interchange, paired score gates, reviewed promotion and rollback, bounded queue | Live optimizer training, paid-model budgets and facade-specific evaluation |
| Sharing | Deterministic skill packages, hash-checked releases, pinned local subscriptions, Git metadata peer sync | Configure actual private transport; validate two live peers |
| Daemon | Reviewed periodic lanes and macOS service preview | Native service install/upgrade qualification, unified event watcher, desktop UI |
| Installation | npx source/tarball install, immutable releases, stable launcher, reviewed migration and code rollback | Full retirement of custom legacy integrations requires local review; public npm distribution pending |

### Harness support

| Harness | Current integration |
| --- | --- |
| Codex | Native skill policies and project RPC adapter; scoped MCP configuration; legacy router migration |
| OpenCode | V1/V2 registry adapters; V2 project location API; selective launch and project deep links |
| Antigravity / agy | Recognized native skill roots and interactive project launch; configure supported instructions locally |
| Claude Code / Pi / fx | Selective launch adapters and recognized legacy instructions; profile-specific MCP where supported |
| Hermes | Scoped explicit `config.yaml` MCP plan/apply/rollback and opt-in watcher; selective `SOUL.md` instructions and direct launcher; Hermes 1.0.0 observed, with native-version qualification required |
| Paperclip | Reviewed V1 capability adapter; live V2 runner compatibility still requires qualification |
| Other harnesses | Explicit skill roots and project records; use documented native setup where supported |

Antigravity's native MCP write path, automatic CLI/desktop instruction migration, and project-list synchronization are not qualified. No claim that every harness or every version can automatically install and expose the same native configuration.

## Learning and synchronization

Kibisis manages skill identity, evidence, promotion and release delivery. [Skill Reach](https://github.com/google/skill-reach) evaluates selection and description quality; [SkillOpt](https://github.com/microsoft/skillopt) and Sleep can improve instruction bodies through external training or replay. Kibisis prepares bounded snapshots, imports candidate artifacts, and requires paired held-out improvement with no task regression before reviewed promotion. External engines own model calls and budgets. See [learning](docs/skill-learning.md), [projects](docs/project-portability.md), and [daemon and release delivery](docs/daemon-and-releases.md).

## Upgrade and rollback

```sh
kib upgrade --ref REVIEWED_GIT_COMMIT
kib rollback
```

Until the new npm release is published, upgrade from an exact Git commit or a reviewed local checkout. After a registry release, `kib upgrade --check` and `kib upgrade` use the configured npm registry. Code rollback does not undo data changes or native migrations.

## Development and status

```sh
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s capreg/skills -p 'test_*.py' -v
npm run version:check
npm run release:pack
```

Regression tests and package smoke tests run on Linux and macOS. Native desktop installation and live model interactions need independent qualification on the actual machine. See [roadmap and known gaps](docs/roadmap.md), [migration](docs/legacy-skills-migration.md), [release process](docs/release.md), and [changelog](CHANGELOG.md).

**License:** Source-visible, currently UNLICENSED. Public repository access does not grant an open-source license. The owner has not yet selected a distribution license.
