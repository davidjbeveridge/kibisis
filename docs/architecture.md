# Architecture and design boundaries

Kibisis combines Skillq's local ranked skill catalog and Capability Registry's reviewed metadata and runtime. Both engines retain internal module names for compatibility. Skills use ordinary SKILL.md frontmatter and resources. Discovering a skill is distinct from reading it, installing it, activating a tool, or granting execution. The CLI is stdlib Python; Node MCP facade reuses an installed SDK. Profiles filter the locally exposed capability set, not an OS sandbox.

Metadata layers are global, project, machine, and profile. Shared desired metadata contains no executable binding or credential values. Machine-local state binds reviewed local artifacts, contracts, tool availability and approvals. Native account/inference/trust settings are not portable. Project catalog reconciles canonical root sets and explicit native IDs; never merges conversations or unrelated projects by display name.

Learning uses version-pinned snapshots and external evaluators. A proposed change needs exact baseline/candidate identity, paired held-out improvement, a human-reviewed gate, and a private rollback receipt. The scheduler prepares bounded jobs; no paid inference or unreviewed promotion runs automatically. Packages preserve file hashes and modes; private release exchange requires explicit receiver-side pins and exact baseline matching.

Periodic daemon lanes handle discovery, learning, approved delivery and existing peer sync. The existing filesystem watcher is event-driven; full native installation and single watcher migration still require qualification. The future native UI should reuse the same daemon/state and reviewed plan APIs. See [roadmap](roadmap.md).
