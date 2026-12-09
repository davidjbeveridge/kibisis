# Quickstart

See [installation](kibisis-install.md).

```sh
kib doctor
kib stats
kib search 'read PDF invoices'
kib read QUALIFIED_ID_FROM_SEARCH
kib registry --help
kib projects-list --help
kib learn-prepare --help
kib daemon-status --help
```

Use an actual qualified skill ID from search. Search is metadata-only by default; read loads one skill with its resource directory. Existing Skillq configuration is reused. For native harness configuration, follow [the migration guide](harness-migration.md). For registry-backed operations select an explicit reviewed configuration and profile. No native permission, provider authentication or daemon activation is implicit.

Source upgrade: `kib upgrade --ref REVIEWED_GIT_COMMIT`; rollback: `kib rollback`. Public npm publication is pending.
