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
