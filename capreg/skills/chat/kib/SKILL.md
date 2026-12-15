---
name: kib
description: Use Kibisis from chat to discover its commands, find or read skills, install from a skill source, update managed installs, or operate the capability registry.
---

Use the installed `kib` CLI from the current project directory. If it is missing from PATH, check `~/.local/bin/kib`. Follow the host's normal operation routing and approvals.

- For `$kib`, `$kib help`, or a capabilities question, run `kib --help` and summarize the relevant commands. For registry operations, use `kib registry --help` or the relevant subcommand's help.
- For `$kib install SOURCE`, run `kib install SOURCE` with the supplied flags and scope. If the user gives only a skill name, resolve the install source first. Ask for clarification if multiple plausible sources remain.
- For skill discovery use `kib search QUERY` and `kib read ID`. To check installed skill updates use `kib update --check`. Apply updates only when requested.
- When the host permits a Kibisis MCP call, map the command to its `kib_*` tool, replacing hyphens in the command name with underscores. Supply the CLI flags and operands as separate strings in `arguments`. Keep registry layer paths in `configs`.

- For LaunchAgent errors (EX_CONFIG), inspect the program path in the `.plist` and compare against the live `which` output. If the launchd path is stale or missing, update the `ProgramArguments[0]` to the full path of an existing binary.
- Before re-enabling a failed LaunchAgent, verify the binary exists at the path recorded in `.plist`; update the `.plist` entry before `launchctl bootstrap` if missing or stale.

Pass arguments literally and report the command's result. For project operations, use the intended project's working directory.
