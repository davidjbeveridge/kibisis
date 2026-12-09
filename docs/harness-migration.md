# Bootstrap, migrate, and retire legacy integrations

On an existing machine use the [installer](kibisis-install.md) and `kib migrate` to produce an exact plan, then review and apply it. The current version adopts legacy config in place: `~/.config/skill-directory/config.json`, `~/.local/state/skill-directory` and existing skill directories are data, not disposable old code. Keep them, the old consolidation receipt and recovery files. A migration is not a native grant, and it is not a destructive uninstall.

## Harnesses

- **Codex:** inspect the actual `CODEX_HOME`, native skills policy, owned skill-search instruction, and generated hooks. Preserve disabled skills, trust and all unrelated settings. Rewire only recognized legacy commands; `kib sync-codex` uses the existing selective policies.
- **OpenCode:** inspect the installed major version and native config. The bundled selective launcher and recognized instruction migration support native settings without copying credentials. Use `kib run opencode` where appropriate; verify actual UI/CLI behavior. V2 project registration is a separate reviewed operation.
- **Antigravity / agy:** `legacy-skills-plan --include-native` recognizes installed `.gemini/antigravity-cli/skills` and `.gemini/config/skills` roots. Agy native configuration differs by version. Inspect the installed CLI help and actual documented workspace/instruction surface; add the same selective-search guidance through the supported mechanism. The automated migration does not write arbitrary Antigravity MCP JSON or hidden state. Never assume desktop and CLI share all state.

Use `~/.local/bin/kib search` and `~/.local/bin/kib read` in the harness instruction; absolute paths are important for GUI clients. Keep rules project-scoped and do not duplicate discovery instructions. When adopting additional roots, preserve the old configuration and disabled/excluded paths, deduplicate by resolved source, and validate catalog hashes and IDs.

## Retire old runtime safely

Inspect old command references in native instructions, MCP entries, hook JSON, shell wrappers, npx forwarding and LaunchAgents. The migrated Skillq watcher can still reference its existing compiled `skill-events` binary; keep it until the same reviewed watcher is relocated or rebuilt under Kibisis and the service is reloaded. A legacy npx symlink can still reference the old `npx_wrapper.py`; preserve its real npm executable binding and forwarding behavior while switching to a verified stable shim invoking current bundled code. Reapprove changed native hooks through native mechanisms when required, never manufacture trust. Do not delete working legacy code before the replacement starts and passes. Keep data, existing symlinks to canonical skill resources, legacy config and rollback receipts. Only retire the obsolete code and duplicate services after checking no active references remain.

## Delegation prompt

Copy this into a local agent with permission to inspect and change the installation on the machine. It deliberately bounds native inference to one smoke test per installed harness.

```text
Install Kibisis from the public GitHub repository on this machine, migrate the existing Skillq/Capability Registry setup, and retire the redundant legacy runtime. Read the README and docs/harness-migration.md first.

1. Inventory installed versions, skill roots, disabled skills, native instructions, MCP bindings, hooks, wrappers, services, and existing rollback receipts. Keep credentials private. Back up only affected configuration locally; never move or delete skill resources, project data, approvals, or session histories.
2. Resolve main to an exact Git commit. Run `npx --yes --ignore-scripts --package="git+https://github.com/davidjbeveridge/kibisis.git#<commit>" -- kibisis` and `~/.local/bin/kib doctor`. Generate/review `kib migrate` and apply its exact plan; add any explicitly verified local instruction or native-config paths. Preserve existing config and skill IDs, merge missing Antigravity/agy, OpenCode and Codex skill roots without duplicates or lost exclusions.
3. Configure Codex, Antigravity (agy CLI and desktop if installed), and OpenCode using their installed versions' supported native instructions/skill mechanisms. Ensure specialized tasks invoke the stable absolute `~/.local/bin/kib search` and then `kib read` for the relevant qualified ID. Preserve other tools, native permissions, auth and models. Rebind only owned legacy hooks, launchers, watcher and npx wrapper to Kibisis or its current bundled code; reload affected services and restart clients. Do not invent undocumented agy config or bypass native trust.
4. Perform one bounded real smoke test per installed harness, using a disposable uniquely named test skill with a nonce. Ask it to find the skill through `kib search`, read it via `kib read`, and return the nonce. Observe actual tool/command usage, not just a plausible answer. Remove only the test skill. Report pass/fail and the evidence for each.
5. After successful checks, remove or move aside only obsolete legacy executable files and shims that have no remaining references; keep the adopted config/state, skill data and private recovery receipts. A compatibility shim may route old `skillq` calls to `kib`; do not run legacy uninstall/rollback over the adopted library. If a harness or service remains dependent on old code, leave that component intact and report the blocker. No broad cleanup, prolonged loops, repeated model tests, or public npm publication.

Finish with a concise report: installed version, migration/retirement changes, skill inventory preservation, Codex/agy/OpenCode smoke results, remaining blockers, rollback paths.
```

If the native environment prevents a real test, report it as blocked rather than counting CLI output alone as a pass.
