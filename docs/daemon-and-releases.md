# Local daemon and approved release delivery

The daemon is a private operator-owned scheduler entry point, not a native UI,
HTTP listener, or permission broker. It coordinates reviewed lanes on each
machine: project discovery, learning queue, exact skill release subscriptions,
and optionally the existing metadata peer transport. The existing event-driven
Skillq watcher remains separate; do not replace or duplicate it until the
native Mac installation migration is qualified.

## Publish a reviewed skill release

After a successful local learn-promote, use its exact receipt hash. Create
a private directory on each machine and configure its transfer using an
already-authorized channel such as a private Syncthing share or SSH copy.
Do not add this directory to the metadata-only peer Git repository. A release
contains skill instructions/resources and may be sensitive; review all of
them before publishing. Neither release hashes nor file validation establish
semantic safety.

    X="$HOME/.local/share/capability-registry/skill-releases"
    mkdir -p "$X"; chmod 700 "$X"
    capreg skill-release-publish --receipt /absolute/private/.cache/promotion-receipt \
      --receipt-sha256 REVIEWED_RECEIPT_SHA256 --exchange "$X"

Publication requires that the promoted live resource tree still matches the
receipt and creates a content-addressed directory with release.json and
candidate.zip. It contains full portable resources and before/after manifests,
not machine paths, source transcripts, credentials, account bindings or approval
ledgers. Exact duplicate publication is a no-op. The transport is external;
this command does not install Syncthing or configure SSH.

On a receiving machine, approve the exact release hash and target directory:

    capreg skill-release-inspect --release "$X/REVIEWED_RELEASE_SHA256" \
      --expected-sha256 REVIEWED_RELEASE_SHA256 --target /absolute/local/skills/pdf

    R="$HOME/.local/share/capability-registry/.cache/release-recovery"
    mkdir -p "$R"; chmod 700 "$R"
    capreg skill-release-deploy --release "$X/REVIEWED_RELEASE_SHA256" \
      --expected-sha256 REVIEWED_RELEASE_SHA256 --target /absolute/local/skills/pdf \
      --receipt "$R/pdf-release-001"

A release can only replace the existing standalone SKILL.md document on an
exact full-resource baseline; resource, mode, name, or local invocation policy
drift is blocked. There is no automatic new skill installation or overwrite
of locally modified files. The existing promotion rollback command accepts
the new local receipt. Artifact-pinned runtime approvals can become stale;
they are never automatically renewed or copied.

## Approved automatic delivery

A private reviewed subscription file pins exact release/target pairs:

    {"schemaVersion":1,"releases":[
      {"releaseSha256":"REVIEWED_RELEASE_SHA256","target":"/absolute/local/skills/pdf"}
    ]}

    capreg skill-release-tick --config-file /absolute/private/subscription.json \
      --expected-sha256 REVIEWED_SUBSCRIPTION_SHA256 --exchange "$X" --recovery "$R"

The tick ignores unapproved releases, waits for pinned releases to arrive,
and applies only exact matching baselines. It rotates through the subscription
to avoid starvation and preserves receipts. The next release for a skill needs
its own reviewed pin. A failed or rolled-back release with an existing
receipt requires explicit reconciliation, not silent reapplication. No
transport, live credentials, or permission grants are managed by this tick.

## Combine periodic jobs

Use a private state directory:

    D="$HOME/.local/share/capability-registry/daemon"
    mkdir -p "$D"; chmod 700 "$D"

A daemon.json file explicitly selects any subset of these lanes:

    {
      "schemaVersion":1,
      "lanes":{
        "projects":{
          "config":"/absolute/private/project-sources.json",
          "sha256":"REVIEWED_PROJECT_SOURCE_CONFIG_SHA256",
          "state":"/absolute/private/projects/catalog.json"
        },
        "learning":{
          "schedule":"/absolute/private/learning-schedule.json",
          "sha256":"REVIEWED_LEARNING_SCHEDULE_SHA256",
          "state":"/absolute/private/.cache/learning-queue",
          "maxJobs":1
        },
        "releases":{
          "config":"/absolute/private/subscription.json",
          "sha256":"REVIEWED_SUBSCRIPTION_SHA256",
          "exchange":"/absolute/private/skill-releases",
          "recovery":"/absolute/private/.cache/release-recovery",
          "maxReleases":4
        }
      }
    }

The optional peer lane accepts settings and sha256 for the existing reviewed
peer-sync settings file. Only include it when replacing the existing peer
scheduler, not while that scheduler is still active. The original metadata
exchange and its SSH trust and Git conflict rules remain unchanged.

    capreg daemon-tick --config-file "$D/daemon.json" \
      --expected-sha256 REVIEWED_DAEMON_CONFIG_SHA256 --state "$D"
    capreg daemon-status --state "$D"

The daemon serializes its ticks, runs the fixed selected lanes independently,
and records status without raw failure diagnostics. An offline project
source does not prevent a due learning or release tick. A learning tick
does not launch a paid optimizer, and project discovery does not launch or
register native projects. External paid training/replay must be explicitly
authorized and budgeted in its own engine.

After manual qualification, generate a macOS LaunchAgent manifest:

    capreg daemon-service-plan --config-file "$D/daemon.json" \
      --expected-sha256 REVIEWED_DAEMON_CONFIG_SHA256 --state "$D" \
      --python /absolute/installed-venv/bin/python --interval 300 \
      --out "$D/com.capreg.daemon.plist"

This writes a preview only. Verify the installed interpreter can import the
consolidated package from the private state directory, review the plist, and
install it through your existing user scheduler if desired. No service is
installed or launched by these commands. Keep local logs/private receipts
out of Git and shared folders. The service may run longer than the requested
interval if a native source or learning job takes time; overlapping daemon
ticks are refused. The project and learning runbooks describe their
independent bounds and limitations.

A future native application should render daemon status, edit reviewed
configuration, preview changes, and use the same plan/apply/rollback paths.
Do not add a separate UI-owned state model or bypass native confirmations.
