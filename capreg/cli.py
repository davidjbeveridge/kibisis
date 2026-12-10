import argparse
from pathlib import Path
import sys
import json
import subprocess

from .core import RegistryError, canonical, codex_toml, load, plan, resolve, route, search, validate
from .importers import checked_path, import_config, inventory
from .skillq import SkillqAdapter, import_metadata, live_status, read_request
from .runtime import call_tool, codex_probe, mcp_command
from .providers import provider_plan


def build_parser():
    parser = argparse.ArgumentParser(description='Capability metadata registry and opt-in native adapters.')
    parser.add_argument('--config', action='append', default=[], help='JSON layers, in global/project/machine/profile order')
    from . import __version__
    parser.add_argument('--version',action='version',version=__version__)
    sub = parser.add_subparsers(dest='command', required=True)
    p=sub.add_parser('catalog-search');p.add_argument('--profile',required=True);p.add_argument('--query',default='')
    p=sub.add_parser('catalog-describe');p.add_argument('--profile',required=True);p.add_argument('--id',required=True)
    p=sub.add_parser('proposal-stage');p.add_argument('--profile',required=True);p.add_argument('--id',required=True);p.add_argument('--entry',required=True)
    p=sub.add_parser('proposal-review')
    for flag in ('queue','proposal','expected-sha256','target','owner','out'):p.add_argument('--'+flag,required=True)
    p=sub.add_parser('install-plan');p.add_argument('--id',required=True);p.add_argument('--out',required=True)
    p=sub.add_parser('install-fixture')
    for flag in ('plan','expected-sha256','out'):p.add_argument('--'+flag,required=True)
    p=sub.add_parser('local-bind')
    for flag in ('id','url','out','expected-sha256'):p.add_argument('--'+flag,required=True)
    p=sub.add_parser('local-inspect',help='Initialize and list the exact bound loopback MCP; never activate or call tools')
    p.add_argument('--id',required=True);p.add_argument('--out',required=True);p.add_argument('--protocol-version',choices=('2025-03-26','2025-06-18'),default='2025-06-18')
    p=sub.add_parser('local-select',help='Review selected read-only tools into an explicit machine layer; no activation')
    for flag in ('target','id','contract','expected-contract-sha256','expected-sha256'):p.add_argument('--'+flag,required=True)
    p.add_argument('--tool',action='append',required=True)
    p=sub.add_parser('local-activate')
    for flag in ('state','id','url','contract','expected-contract-sha256','owner','expected-sha256'):p.add_argument('--'+flag,required=True)
    p.add_argument('--read-only-reviewed',action='store_true',help='Explicit independent read-only review for selected tools lacking annotation hints')
    p.add_argument('--artifact',action='append',required=True);p.add_argument('--client',action='append',choices=('paperclip','opencode','codex','claude','pi','hermes'),required=True)
    sub.add_parser('harness-matrix')
    p=sub.add_parser('harness-plan')
    for flag in ('harness','native-config','profile','sdk-root','state','out'):p.add_argument('--'+flag,required=True)
    p.add_argument('--proposal-dir')
    p=sub.add_parser('harness-apply')
    for flag in ('plan','expected-sha256','receipt'):p.add_argument('--'+flag,required=True)
    p.add_argument('--watch-state')
    p=sub.add_parser('harness-rollback')
    for flag in ('receipt','expected-sha256'):p.add_argument('--'+flag,required=True)
    p.add_argument('--watch-state')
    p=sub.add_parser('watch-init')
    for flag in ('state','targets','queue'):p.add_argument('--'+flag,required=True)
    p.add_argument('--capture-existing',action='store_true')
    p=sub.add_parser('watch-serve',help='Explicit opt-in foreground watcher; no daemon installation')
    p.add_argument('--state',required=True);p.add_argument('--interval',type=float,default=1)
    p=sub.add_parser('watch-poll')
    p.add_argument('--state',required=True);p.add_argument('--iterations',type=int,default=1);p.add_argument('--interval',type=float,default=1)
    p=sub.add_parser('composio-vault-check',help='Diagnose only the exact approved item/field; never display the key or call a provider')
    p.add_argument('--session-file')
    p=sub.add_parser('operator-spec',help='Capture reviewed existing isolated lane selections into a machine-local spec')
    p.add_argument('--setup',action='append',required=True);p.add_argument('--owner',required=True);p.add_argument('--out',required=True)
    p.add_argument('--catalog-state');p.add_argument('--catalog-binding');p.add_argument('--catalog-session-file');p.add_argument('--proposal-dir')
    p=sub.add_parser('operator-plan',help='Preview all isolated lanes and pin local inputs; never install or grant approval')
    p.add_argument('--spec',required=True);p.add_argument('--destination',required=True);p.add_argument('--out',required=True)
    p=sub.add_parser('operator-apply',help='Generate/resume exactly reviewed isolated lanes without live activation')
    p.add_argument('--plan',required=True);p.add_argument('--expected-sha256',required=True)
    p=sub.add_parser('operator-status',help='Current per-lane readiness with fresh harness-bound proof qualification')
    p.add_argument('--directory',required=True);p.add_argument('--proof',action='append',default=[])
    p=sub.add_parser('operator-smoke',help='Explicit approved read-only MCP smoke; does not claim native model execution')
    p.add_argument('--setup',required=True);p.add_argument('--requests',required=True);p.add_argument('--out',required=True)
    p=sub.add_parser('reconcile-preview',help='Preview owned sanitized metadata add/update without local execution bindings')
    p.add_argument('--target',required=True);p.add_argument('--candidate',required=True);p.add_argument('--id',required=True)
    p.add_argument('--owner',required=True);p.add_argument('--out',required=True)
    p=sub.add_parser('reconcile-apply',help='Apply exact reviewed metadata writeback with compare checks and backup')
    p.add_argument('--plan',required=True);p.add_argument('--expected-sha256',required=True)
    p=sub.add_parser('reconcile-rollback',help='Restore exact metadata backup after current-hash and resolution checks')
    p.add_argument('--target',required=True);p.add_argument('--backup',required=True);p.add_argument('--expected-sha256',required=True)
    p=sub.add_parser('composio-check',help='Fresh sanitized status for one toolkit in the reviewed project/user; no sessions or upstream calls')
    p.add_argument('--toolkit',default='reddit');p.add_argument('--binding');p.add_argument('--session-file')
    p=sub.add_parser('composio-discover',help='Read-only public catalog; optional reviewed project account metadata, never sessions or execution')
    p.add_argument('--state',required=True);p.add_argument('--out',required=True)
    p.add_argument('--accounts',action='store_true');p.add_argument('--binding');p.add_argument('--expected-state-sha256')
    p.add_argument('--session-file')
    p=sub.add_parser('composio-status',help='Sanitized local observations; account positives require current protected binding')
    p.add_argument('--state',required=True);p.add_argument('--binding');p.add_argument('--session-file')
    p=sub.add_parser('machine-init',help='Initialize machine-local approvals outside Git/sync')
    p.add_argument('--state',required=True)
    p=sub.add_parser('machine-rollback',help='Restore this ledger backup after an exact current-hash check')
    p.add_argument('--state',required=True);p.add_argument('--backup',required=True);p.add_argument('--expected-sha256',required=True)
    p=sub.add_parser('codex-marketplace',help='Package approved skills/resources and optionally install in isolated CODEX_HOME')
    p.add_argument('--setup',required=True);p.add_argument('--install',action='store_true')
    p=sub.add_parser('client-status',help='Refresh per-entry readiness and attribute bounded verification proofs')
    p.add_argument('--setup',required=True);p.add_argument('--proof',action='append',default=[])
    p=sub.add_parser('library-plan',help='Check existing installed skills against a reviewed local provenance manifest')
    p.add_argument('--manifest',required=True);p.add_argument('--root',required=True);p.add_argument('--expected-sha256',required=True)
    p=sub.add_parser('library-adopt',help='Bind reviewed installed library through a new machine overlay')
    p.add_argument('--plan',required=True);p.add_argument('--expected-sha256',required=True)
    p.add_argument('--state',required=True);p.add_argument('--out',required=True);p.add_argument('--owner',required=True)
    p.add_argument('--client',choices=('paperclip','opencode','codex'),action='append',required=True)
    for action in ('machine-approve','machine-revoke','machine-status','client-prepare','reconcile-adopt'):
        p=sub.add_parser(action)
        if action != 'reconcile-adopt': p.add_argument('--state',required=True)
        if action in ('machine-approve','machine-revoke','reconcile-adopt'): p.add_argument('--id',required=True)
        if action in ('machine-approve','reconcile-adopt'):
            p.add_argument('--owner',required=True); p.add_argument('--expected-sha256',required=True)
        if action=='machine-approve':
            p.add_argument('--client',choices=('paperclip','opencode','codex','claude','pi','hermes'),action='append',required=True)
            p.add_argument('--artifact',action='append',default=[])
        if action in ('machine-status','client-prepare'):
            p.add_argument('--client',choices=('paperclip','opencode','codex','claude','pi','hermes') if action=='machine-status' else ('paperclip','opencode','codex'),required=True)
        if action=='client-prepare':
            p.add_argument('--profile',required=True);p.add_argument('--sdk-root',required=True)
            p.add_argument('--executable',required=True);p.add_argument('--out',required=True)
            p.add_argument('--tool-only',action='store_true')
            p.add_argument('--opencode-major',type=int,choices=(1,2),default=1)
            p.add_argument('--proposal-dir')
        if action=='reconcile-adopt':
            p.add_argument('--candidate',required=True);p.add_argument('--target',required=True)
    for name in ('validate', 'resolve'):
        sub.add_parser(name)
    listing = sub.add_parser('list')
    listing.add_argument('--kind')
    listing.add_argument('--query', default='')
    imp = sub.add_parser('import-config')
    imp.add_argument('path')
    sub.add_parser('inventory')
    skill = sub.add_parser('import-skillq')
    skill.add_argument('path')
    read = sub.add_parser('skill-read')
    read.add_argument('id')
    routing = sub.add_parser('route')
    routing.add_argument('--project')
    for name in ('plan', 'export'):
        p = sub.add_parser(name)
        p.add_argument('--client', choices=('codex', 'paperclip'), required=True)
        p.add_argument('--profile', required=True)
        p.add_argument('--project')
        if name == 'export':
            p.add_argument('--out', required=True, help='New, nonexisting preview directory')
    provider = sub.add_parser('provider-plan', help='Deprecated inference metadata diagnostic; no provider configuration emitted')
    provider.add_argument('--project')
    provider.add_argument('--profile', help='Required exposure profile for Codex provider preview')
    provider.add_argument('--client', choices=('openai', 'codex'), default='openai')
    execute = sub.add_parser('execute')
    execute.add_argument('--profile', required=True)
    execute.add_argument('--id', required=True)
    execute.add_argument('--operation', required=True)
    execute.add_argument('--inputs', default='{}')
    tool = sub.add_parser('tool')
    tool.add_argument('--profile', required=True)
    tool.add_argument('--name', required=True)
    tool.add_argument('--arguments', default='{}')
    edit = sub.add_parser('set-enabled')
    edit.add_argument('--target', required=True)
    edit.add_argument('--id', required=True)
    edit.add_argument('--enabled', choices=('true', 'false'), required=True)
    selection = sub.add_parser('select-route')
    selection.add_argument('--target', required=True)
    selection.add_argument('--scope', default='global')
    selection.add_argument('--id', required=True)
    infer = sub.add_parser('infer')
    infer.add_argument('--prompt', required=True)
    infer.add_argument('--project')
    infer.add_argument('--stream', action='store_true')
    client = sub.add_parser('client-config')
    client.add_argument('--client', choices=('opencode',), required=True)
    client.add_argument('--profile', required=True)
    client.add_argument('--sdk-root', required=True)
    client.add_argument('--project')
    client.add_argument('--opencode-major',type=int,choices=(1,2),default=1)
    for action in ('skill-manifest', 'migrate-skills'):
        migration = sub.add_parser(action)
        migration.add_argument('--source', required=True)
        if action == 'migrate-skills': migration.add_argument('--destination', required=True)
    run = sub.add_parser('client-run')
    run.add_argument('--client', choices=('codex','opencode'), required=True)
    run.add_argument('--profile', required=True)
    run.add_argument('--sdk-root', required=True)
    run.add_argument('--executable')
    run.add_argument('--project')
    run.add_argument('arguments', nargs=argparse.REMAINDER)
    for action in ('identity-init','identity-recipient'):
        p=sub.add_parser(action);p.add_argument('--identity',required=True)
    for action in ('credential-export','credential-import','credential-check','credential-exec'):
        p=sub.add_parser(action);p.add_argument('--provider',action='append',required=True)
        p.add_argument('--scope',required=True)
        if action=='credential-export':
            p.add_argument('--recipient',action='append',required=True);p.add_argument('--out',required=True)
        else:
            p.add_argument('--identity',required=True);p.add_argument('--archive',required=True)
        if action=='credential-import':p.add_argument('--out',required=True)
        if action=='credential-exec':p.add_argument('argv',nargs=argparse.REMAINDER)
    p=sub.add_parser('codex-plan',help='Preview one normal Codex registry entry, without model or credential edits')
    for flag in ('native-config','profile','sdk-root','node','python','state','out'):p.add_argument('--'+flag,required=True)
    p.add_argument('--replace-owned',action='store_true')
    p=sub.add_parser('codex-apply',help='Apply exact reviewed normal Codex registry setup with encrypted rollback')
    for flag in ('plan','expected-sha256','identity','backup'):p.add_argument('--'+flag,required=True)
    p=sub.add_parser('codex-install',help='Add narrow read-only registry MCP without changing existing native routes')
    p.add_argument('--native-config',required=True);p.add_argument('--profile',required=True);p.add_argument('--sdk-root',required=True)
    p.add_argument('--node',required=True);p.add_argument('--python',required=True);p.add_argument('--identity',required=True)
    p.add_argument('--backup',required=True);p.add_argument('--expected-sha256',required=True)
    p.add_argument('--state');p.add_argument('--replace-owned',action='store_true')
    p=sub.add_parser('codex-rollback');p.add_argument('--native-config',required=True);p.add_argument('--backup',required=True);p.add_argument('--identity',required=True)
    p=sub.add_parser('native-readiness');p.add_argument('--source',required=True)
    p=sub.add_parser('native-copy');p.add_argument('--source',required=True);p.add_argument('--out',required=True);p.add_argument('--identity',required=True)
    p=sub.add_parser('native-copy-verify');p.add_argument('--copy',required=True);p.add_argument('--identity',required=True)
    p=sub.add_parser('sync-once');p.add_argument('--settings',required=True)
    p=sub.add_parser('sync-local');p.add_argument('--repo',required=True);p.add_argument('--exchange',required=True);p.add_argument('--peer',required=True);p.add_argument('--incoming')
    p=sub.add_parser('peer-split');p.add_argument('--source',required=True);p.add_argument('--portable-out',required=True);p.add_argument('--machine-out',required=True)
    p=sub.add_parser('credential-backup');p.add_argument('--archive',required=True);p.add_argument('--out',required=True)
    for action in ('peer-init','peer-put','peer-export','peer-seed','peer-import','peer-preview','peer-merge'):
        p=sub.add_parser(action);p.add_argument('--repo',required=True)
        if action in ('peer-init','peer-seed','peer-import','peer-preview','peer-merge'):p.add_argument('--peer',required=True)
        if action in ('peer-seed','peer-import'):p.add_argument('--bundle',required=True)
        if action=='peer-export':p.add_argument('--out',required=True)
        if action=='peer-put':p.add_argument('--label',required=True);p.add_argument('--source',required=True)
        if action=='peer-merge':p.add_argument('--expected-head',required=True);p.add_argument('--expected-incoming',required=True)
    pack = sub.add_parser('skill-package-export', help='Create a reviewed portable skill archive')
    pack.add_argument('--source', required=True)
    pack.add_argument('--out', required=True)
    pack = sub.add_parser('skill-package-inspect', help='Validate a skill archive and print its manifest')
    pack.add_argument('--archive', required=True)
    pack = sub.add_parser('skill-package-stage', help='Stage a hash-reviewed archive in a private .cache directory')
    pack.add_argument('--archive', required=True)
    pack.add_argument('--expected-sha256', required=True)
    pack.add_argument('--out', required=True)
    legacy = sub.add_parser('legacy-skills-plan', help='Preview in-place adoption of existing skills')
    legacy.add_argument('--legacy-config')
    legacy.add_argument('--project')
    legacy.add_argument('--include-native', action='store_true')
    legacy.add_argument('--out', required=True)
    legacy = sub.add_parser('legacy-skills-adopt', help='Write a new configuration from a reviewed local plan')
    legacy.add_argument('--plan', required=True)
    legacy.add_argument('--expected-sha256', required=True)
    legacy.add_argument('--out', required=True)
    learn = sub.add_parser('learn-prepare', help='Snapshot selected skills for external evaluators')
    learn.add_argument('--skill', required=True)
    learn.add_argument('--rival', action='append', default=[])
    learn.add_argument('--out', required=True)
    learn = sub.add_parser('learn-propose', help='Import a hash-reviewed optimizer candidate without applying')
    learn.add_argument('--workspace', required=True)
    learn.add_argument('--workspace-sha256', required=True)
    learn.add_argument('--engine', choices=['reach','skillopt','skillopt-sleep'], required=True)
    learn.add_argument('--artifact', required=True)
    learn.add_argument('--artifact-sha256', required=True)
    learn.add_argument('--evidence', action='append', default=[])
    learn.add_argument('--out', required=True)
    learn = sub.add_parser('learn-compare-reach', help='Compare paired Reach evaluation artifact metrics')
    learn.add_argument('--baseline', required=True)
    learn.add_argument('--candidate', required=True)
    learn = sub.add_parser('learn-promotion-plan', help='Preview an exact gated skill update')
    learn.add_argument('--workspace', required=True)
    learn.add_argument('--workspace-sha256', required=True)
    learn.add_argument('--proposal', required=True)
    learn.add_argument('--proposal-sha256', required=True)
    learn.add_argument('--evaluation', required=True)
    learn.add_argument('--evaluation-sha256', required=True)
    learn.add_argument('--out', required=True)
    learn = sub.add_parser('learn-promote', help='Apply only the exact reviewed skill promotion plan')
    learn.add_argument('--plan', required=True)
    learn.add_argument('--expected-sha256', required=True)
    learn.add_argument('--receipt', required=True)
    learn = sub.add_parser('learn-rollback', help='Restore the exact prior version from a promotion receipt')
    learn.add_argument('--receipt', required=True)
    learn.add_argument('--expected-sha256', required=True)
    learn = sub.add_parser('learn-queue-tick', help='Prepare due jobs from a reviewed local schedule')
    learn.add_argument('--schedule', required=True)
    learn.add_argument('--expected-sha256', required=True)
    learn.add_argument('--state', required=True)
    learn.add_argument('--max-jobs', type=int, default=1)
    learn = sub.add_parser('learn-queue-status', help='Inspect local learning queue')
    learn.add_argument('--state', required=True)
    learn = sub.add_parser('learn-queue-close', help='Close one exact queued learning job without granting approval')
    learn.add_argument('--state', required=True)
    learn.add_argument('--job', required=True)
    learn.add_argument('--workspace-id', required=True)
    learn.add_argument('--outcome', choices=['reviewed','rejected','cancelled','failed'], required=True)
    learn = sub.add_parser('learn-evaluation-reach', help='Normalize paired Reach reports for reviewed promotion')
    learn.add_argument('--proposal', required=True)
    learn.add_argument('--proposal-sha256', required=True)
    learn.add_argument('--baseline', required=True)
    learn.add_argument('--candidate', required=True)
    learn.add_argument('--out', required=True)
    project = sub.add_parser('projects-import-plan', help='Review a union of native local project snapshots')
    project.add_argument('--state', required=True)
    project.add_argument('--source', nargs=2, action='append', required=True, metavar=('FORMAT','PATH'))
    project.add_argument('--out', required=True)
    project = sub.add_parser('projects-import-apply', help='Adopt reviewed local project metadata')
    project.add_argument('--plan', required=True)
    project.add_argument('--expected-sha256', required=True)
    project = sub.add_parser('projects-list', help='List the machine-local shared projects')
    project.add_argument('--state', required=True)
    project = sub.add_parser('projects-projection', help='Preview native project registration gaps')
    project.add_argument('--state', required=True)
    project.add_argument('--harness', required=True)
    project = sub.add_parser('projects-open', help='Preview or interactively open a project in a harness')
    project.add_argument('--state', required=True)
    project.add_argument('--project', required=True)
    project.add_argument('--harness', required=True)
    project.add_argument('--execute', action='store_true')
    project = sub.add_parser('projects-capture-codex', help='Capture allowlisted native Codex project metadata')
    project.add_argument('--executable', required=True)
    project.add_argument('--executable-sha256', required=True)
    project.add_argument('--codex-home', required=True)
    project.add_argument('--out', required=True)
    project = sub.add_parser('projects-capture-opencode', help='Capture native OpenCode project metadata from a local API')
    project.add_argument('--endpoint', required=True)
    project.add_argument('--version', choices=['opencode-v1','opencode-v2'], required=True)
    project.add_argument('--out', required=True)
    project = sub.add_parser('projects-codex-plan', help='Preview additive native Codex project registration')
    project.add_argument('--state', required=True)
    project.add_argument('--executable', required=True)
    project.add_argument('--executable-sha256', required=True)
    project.add_argument('--codex-home', required=True)
    project.add_argument('--out', required=True)
    project = sub.add_parser('projects-codex-apply', help='Register explicitly reviewed missing native Codex projects')
    project.add_argument('--plan', required=True)
    project.add_argument('--expected-sha256', required=True)
    project.add_argument('--out', required=True)
    project = sub.add_parser('projects-opencode-plan', help='Preview additive OpenCode V2 location registration')
    project.add_argument('--state', required=True)
    project.add_argument('--endpoint', required=True)
    project.add_argument('--out', required=True)
    project = sub.add_parser('projects-opencode-apply', help='Resolve reviewed native OpenCode V2 project locations')
    project.add_argument('--plan', required=True)
    project.add_argument('--expected-sha256', required=True)
    project.add_argument('--out', required=True)
    project = sub.add_parser('projects-sync-tick', help='Reconcile reviewed local project sources additively')
    project.add_argument('--config-file', required=True)
    project.add_argument('--expected-sha256', required=True)
    project.add_argument('--state', required=True)
    release = sub.add_parser('skill-release-publish', help='Publish an exact deployed reviewed skill release')
    release.add_argument('--receipt', required=True)
    release.add_argument('--receipt-sha256', required=True)
    release.add_argument('--exchange', required=True)
    release = sub.add_parser('skill-release-inspect', help='Check an incoming release against a local baseline')
    release.add_argument('--release', required=True)
    release.add_argument('--expected-sha256', required=True)
    release.add_argument('--target', required=True)
    release = sub.add_parser('skill-release-deploy', help='Apply an explicitly pinned incoming skill release')
    release.add_argument('--release', required=True)
    release.add_argument('--expected-sha256', required=True)
    release.add_argument('--target', required=True)
    release.add_argument('--receipt', required=True)
    release = sub.add_parser('skill-release-tick', help='Deploy exact locally approved release subscriptions')
    release.add_argument('--config-file', required=True)
    release.add_argument('--expected-sha256', required=True)
    release.add_argument('--exchange', required=True)
    release.add_argument('--recovery', required=True)
    release.add_argument('--max-releases', type=int, default=4)
    project = sub.add_parser('projects-add', help='Add an explicit local project to the common catalog')
    project.add_argument('--state', required=True)
    project.add_argument('--name', required=True)
    project.add_argument('--root', action='append', required=True)
    daemon = sub.add_parser('daemon-tick', help='Run reviewed machine-local orchestration lanes')
    daemon.add_argument('--config-file', required=True)
    daemon.add_argument('--expected-sha256', required=True)
    daemon.add_argument('--state', required=True)
    daemon = sub.add_parser('daemon-status', help='Read local orchestration status')
    daemon.add_argument('--state', required=True)
    daemon = sub.add_parser('daemon-service-plan', help='Write an uninstalled macOS LaunchAgent manifest')
    daemon.add_argument('--config-file', required=True)
    daemon.add_argument('--expected-sha256', required=True)
    daemon.add_argument('--state', required=True)
    daemon.add_argument('--python', required=True)
    daemon.add_argument('--interval', type=int, default=300)
    daemon.add_argument('--out', required=True)
    sub.add_parser('skillq-status')
    bundled = sub.add_parser('skillq-bundled-contract', help='Preview a pinned machine-local contract for bundled Skillq')
    bundled.add_argument('--skill-config', required=True)
    bundled.add_argument('--cwd', help='Explicit project scope; defaults to home (global only)')
    for operation in ('metadata', 'search', 'read'):
        live = sub.add_parser('skillq-' + operation)
        live.add_argument('--contract', required=True)
        if operation == 'search':
            live.add_argument('--query', required=True)
        if operation == 'read':
            live.add_argument('--id', required=True)
    runtime = sub.add_parser('runtime-tool', help=argparse.SUPPRESS)
    runtime.add_argument('--profile', required=True)
    serve = sub.add_parser('serve-mcp', help='Opt-in stdio registry tools using an existing MCP SDK')
    serve.add_argument('--profile', required=True)
    serve.add_argument('--sdk-root', required=True)
    probe = sub.add_parser('codex-probe', help='Plan or execute a bounded native Codex CLI version-tool check')
    probe.add_argument('--profile', required=True)
    probe.add_argument('--sdk-root', required=True)
    probe.add_argument('--id', required=True)
    probe.add_argument('--model')
    probe.add_argument('--project')
    probe.add_argument('--execute', action='store_true')
    return parser, sub.choices


def main(argv=None):
    parser, _ = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command in ('harness-matrix','harness-plan','harness-apply','harness-rollback'):
            from . import interop
            if args.command=='harness-matrix':out=interop.MATRIX
            elif args.command=='harness-plan':out=interop.plan(args.native_config,args.harness,args.config,args.profile,args.sdk_root,args.state,args.out,args.proposal_dir)
            elif args.command=='harness-apply':out=interop.apply(args.plan,args.expected_sha256,args.receipt,args.watch_state)
            else:out=interop.rollback(args.receipt,args.expected_sha256,args.watch_state)
        elif args.command in ('watch-init','watch-poll','watch-serve'):
            from . import watch
            if args.command=='watch-init':out=watch.init(args.state,json.loads(checked_path(args.targets).read_text()),args.queue,args.capture_existing)
            elif args.command=='watch-serve':out=watch.serve(args.state,args.config,args.interval,emit=lambda v:print(canonical(v),end='',flush=True))
            else:out=watch.run(args.state,args.config,args.iterations,args.interval)
        elif args.command in ('catalog-search','catalog-describe','proposal-stage','proposal-review','install-plan','install-fixture','local-bind','local-activate','local-inspect','local-select'):
            doc=resolve([load(p) for p in args.config]) if args.command!='install-fixture' else None
            if args.command.startswith('catalog-'):
                out=call_tool(doc,args.profile,'catalog_search' if args.command=='catalog-search' else 'catalog_describe',{'query':args.query} if args.command=='catalog-search' else {'id':args.id})
            elif args.command=='proposal-stage':
                out=call_tool(doc,args.profile,'catalog_propose',{'id':args.id,'entry':json.loads(checked_path(args.entry).read_text())})
            elif args.command=='proposal-review':
                from .proposals import review
                out=review(args.config,args.target,args.queue,args.proposal,args.expected_sha256,args.owner,args.out)
            elif args.command=='install-plan':
                from .installation import plan as install_plan
                out=install_plan(doc,args.id,args.out)
            elif args.command=='install-fixture':
                from .installation import install_fixture
                out=install_fixture(args.plan,args.expected_sha256,args.out)
            elif args.command=='local-bind':
                from .local_http import bind
                out=bind(doc,args.id,args.url,args.expected_sha256,args.out)
            elif args.command=='local-inspect':
                from .local_http import inspect
                out=inspect(doc,args.id,args.protocol_version,args.out)
            elif args.command=='local-select':
                from .local_http import select
                out=select(args.config,args.target,args.id,json.loads(checked_path(args.contract).read_text()),args.expected_contract_sha256,args.tool,args.expected_sha256)
            else:
                from .local_http import activate
                out=activate(doc,args.state,args.id,args.url,json.loads(checked_path(args.contract).read_text()),args.expected_contract_sha256,args.owner,args.client,args.expected_sha256,args.artifact,args.read_only_reviewed)
        elif args.command=='composio-vault-check':
            from .composio_catalog import vault_check
            out=vault_check(args.session_file)
        elif args.command.startswith('operator-'):
            from .operator import spec_from_setups,plan as operator_plan,apply as operator_apply,audit,smoke
            if args.command=='operator-spec':out=spec_from_setups(args.setup,args.out,args.owner,args.catalog_state,args.catalog_binding,args.catalog_session_file,args.proposal_dir)
            elif args.command=='operator-plan':out=operator_plan(args.spec,args.destination,args.out)
            elif args.command=='operator-apply':out=operator_apply(args.plan,args.expected_sha256)
            elif args.command=='operator-smoke':out=smoke(args.setup,args.requests,args.out)
            else:out=audit(args.directory,args.proof)
        elif args.command in ('reconcile-preview','reconcile-apply','reconcile-rollback'):
            from .reconcile import preview as reconcile_preview,apply as reconcile_apply,rollback as reconcile_rollback
            if args.command=='reconcile-preview':out=reconcile_preview(args.config,args.target,args.candidate,args.id,args.owner,args.out)
            elif args.command=='reconcile-apply':out=reconcile_apply(args.plan,args.expected_sha256)
            else:out=reconcile_rollback(args.config,args.target,args.backup,args.expected_sha256)
        elif args.command=='composio-check':
            from .composio_catalog import check_toolkit
            out=check_toolkit(args.toolkit,args.binding,args.session_file)
        elif args.command=='composio-discover':
            from .composio_catalog import refresh
            out=refresh(args.state,args.out,args.binding,args.accounts,args.expected_state_sha256,args.session_file)
        elif args.command=='composio-status':
            from .composio_catalog import status
            out=status(args.state,args.binding,args.session_file)
        elif args.command=='client-status':
            from .status import client_status
            out=client_status(args.setup,args.proof)
        elif args.command=='machine-rollback':
            from .managed import rollback
            out=rollback(args.state,args.backup,args.expected_sha256)
        elif args.command=='codex-marketplace':
            from .marketplace import build
            out=build(args.setup,args.install)
        elif args.command=='machine-init':
            from .managed import initialize
            out=initialize(args.state)
        elif args.command in ('native-copy','native-copy-verify'):
            from .nativecopy import copy_native,verify_native_copy
            out=copy_native(args.source,args.out,args.identity) if args.command=='native-copy' else verify_native_copy(args.copy,args.identity)
        elif args.command=='sync-once':
            from .sync import sync_once
            out=sync_once(args.settings)
        elif args.command=='native-readiness':
            from .nativecopy import native_readiness
            out=native_readiness(args.source)
        elif args.command=='codex-plan':
            from .codexinstall import preview
            out=preview(args.native_config,args.config,args.profile,args.sdk_root,args.node,args.python,args.state,args.out,args.replace_owned)
        elif args.command=='codex-apply':
            from .codexinstall import apply_plan
            out=apply_plan(args.plan,args.expected_sha256,args.identity,args.backup)
        elif args.command=='codex-install':
            from .codexinstall import install
            out=install(args.native_config,args.config,args.profile,args.sdk_root,args.node,args.python,args.identity,args.backup,args.expected_sha256,args.state,args.replace_owned)
        elif args.command=='codex-rollback':
            from .codexinstall import rollback
            out=rollback(args.native_config,args.backup,args.identity)
        elif args.command=='sync-local':
            from .sync import local_exchange
            out=local_exchange(args.repo,args.exchange,args.peer,args.incoming)
        elif args.command in ('identity-init','identity-recipient'):
            from .credentials import identity_init,identity_recipient
            out=identity_init(args.identity) if args.command=='identity-init' else {'recipient':identity_recipient(args.identity),'privateValueIncluded':False}
        elif args.command=='credential-backup':
            from .credentials import backup_ciphertext
            out=backup_ciphertext(args.archive,args.out)
        elif args.command.startswith('peer-'):
            from .peers import init_peer,put_layer,export_peer,seed_peer,import_peer,preview_peer,merge_peer,split_layers
            if args.command=='peer-split':out=split_layers(args.source,args.portable_out,args.machine_out)
            elif args.command=='peer-init':out=init_peer(args.repo,args.peer)
            elif args.command=='peer-put':out=put_layer(args.repo,args.label,args.source)
            elif args.command=='peer-export':out=export_peer(args.repo,args.out)
            elif args.command=='peer-seed':out=seed_peer(args.repo,args.bundle,args.peer)
            elif args.command=='peer-import':out=import_peer(args.repo,args.bundle,args.peer)
            elif args.command=='peer-preview':out=preview_peer(args.repo,args.peer)
            else:out=merge_peer(args.repo,args.peer,args.expected_head,args.expected_incoming)
        elif args.command in ('skill-manifest', 'migrate-skills'):
            from .migration import manifest, migrate
            out = manifest(args.source) if args.command == 'skill-manifest' else migrate(args.source, args.destination)
        elif args.command in ('skill-package-export', 'skill-package-inspect', 'skill-package-stage'):
            from .skill_package import export_package, inspect_package, stage_package
            if args.command == 'skill-package-export':
                out = export_package(args.source, args.out)
            elif args.command == 'skill-package-inspect':
                out = inspect_package(args.archive)
            else:
                out = stage_package(args.archive, args.expected_sha256, args.out)
        elif args.command in ('legacy-skills-plan', 'legacy-skills-adopt'):
            from .legacy_skills import plan_legacy, adopt_legacy
            out = (plan_legacy(args.out, args.legacy_config, args.project, args.include_native)
                   if args.command == 'legacy-skills-plan' else
                   adopt_legacy(args.plan, args.expected_sha256, args.out))
        elif args.command in ('learn-prepare', 'learn-propose', 'learn-compare-reach'):
            from .learning import prepare, propose, compare_reach
            if args.command == 'learn-prepare':
                out = prepare(args.skill, args.rival, args.out)
            elif args.command == 'learn-propose':
                out = propose(args.workspace, args.workspace_sha256, args.engine, args.artifact,
                              args.artifact_sha256, args.out, args.evidence)
            else:
                out = compare_reach(args.baseline, args.candidate)
        elif args.command in ('learn-promotion-plan', 'learn-promote', 'learn-rollback'):
            from .promotion import promotion_plan, promote, rollback
            if args.command == 'learn-promotion-plan':
                out = promotion_plan(args.workspace, args.workspace_sha256, args.proposal,
                                     args.proposal_sha256, args.evaluation, args.evaluation_sha256, args.out)
            elif args.command == 'learn-promote':
                out = promote(args.plan, args.expected_sha256, args.receipt)
            else:
                out = rollback(args.receipt, args.expected_sha256)
        elif args.command in ('learn-queue-tick', 'learn-queue-status', 'learn-queue-close'):
            from .learning_queue import tick, status, close
            if args.command == 'learn-queue-tick':
                out = tick(args.schedule, args.expected_sha256, args.state, args.max_jobs)
            elif args.command == 'learn-queue-status':
                out = status(args.state)
            else:
                out = close(args.state, args.job, args.workspace_id, args.outcome)
        elif args.command == 'learn-evaluation-reach':
            from .promotion import reach_evaluation
            out = reach_evaluation(args.proposal, args.proposal_sha256, args.baseline, args.candidate, args.out)
        elif args.command in ('projects-capture-codex','projects-capture-opencode','projects-codex-plan','projects-codex-apply'):
            from .project_native import capture_codex, capture_opencode, codex_plan, codex_apply
            if args.command == 'projects-capture-codex':
                out = capture_codex(args.executable, args.executable_sha256, args.codex_home, args.out)
            elif args.command == 'projects-capture-opencode':
                out = capture_opencode(args.endpoint, args.version, args.out)
            elif args.command == 'projects-codex-plan':
                out = codex_plan(args.state, args.executable, args.executable_sha256, args.codex_home, args.out)
            else:
                out = codex_apply(args.plan, args.expected_sha256, args.out)
        elif args.command in ('projects-opencode-plan','projects-opencode-apply'):
            from .project_native import opencode_plan, opencode_apply
            out = (opencode_plan(args.state, args.endpoint, args.out)
                   if args.command == 'projects-opencode-plan' else
                   opencode_apply(args.plan, args.expected_sha256, args.out))
        elif args.command == 'projects-sync-tick':
            from .project_sync import sync_tick
            out = sync_tick(args.config_file, args.expected_sha256, args.state)
        elif args.command == 'projects-add':
            from .projects import add_project
            out = add_project(args.state, args.name, args.root)
        elif args.command.startswith('projects-'):
            from .projects import import_plan, apply_import, list_projects, projection, launch
            if args.command == 'projects-import-plan':
                out = import_plan(args.state, args.source, args.out)
            elif args.command == 'projects-import-apply':
                out = apply_import(args.plan, args.expected_sha256)
            elif args.command == 'projects-list':
                out = list_projects(args.state)
            elif args.command == 'projects-projection':
                out = projection(args.state, args.harness)
            else:
                out = launch(args.state, args.project, args.harness, args.execute)
        elif args.command.startswith('skill-release-'):
            from .skill_release import publish, inspect_release, deploy, sync_tick
            if args.command == 'skill-release-publish':
                out = publish(args.receipt, args.receipt_sha256, args.exchange)
            elif args.command == 'skill-release-inspect':
                out = inspect_release(args.release, args.expected_sha256, args.target)
            elif args.command == 'skill-release-deploy':
                out = deploy(args.release, args.expected_sha256, args.target, args.receipt)
            else:
                out = sync_tick(args.config_file, args.expected_sha256, args.exchange,
                                args.recovery, args.max_releases)
        elif args.command.startswith('daemon-'):
            from .daemon import tick, status, service_plan
            if args.command == 'daemon-tick':
                out = tick(args.config_file, args.expected_sha256, args.state)
            elif args.command == 'daemon-status':
                out = status(args.state)
            else:
                out = service_plan(args.config_file, args.expected_sha256, args.state,
                                   args.python, args.interval, args.out)
        elif args.command == 'skillq-bundled-contract':
            from .bundled_skillq import bundled_contract
            out = bundled_contract(args.skill_config, args.cwd)
        elif args.command == 'skillq-status':
            out = live_status()
        elif args.command in ('skillq-metadata', 'skillq-search', 'skillq-read'):
            adapter = SkillqAdapter.load(args.contract)
            if args.command == 'skillq-metadata':
                out = adapter.metadata()
            elif args.command == 'skillq-search':
                out = adapter.search(args.query)
            else:
                out = adapter.read(args.id)
        elif args.command == 'import-config':
            out = validate(import_config(args.path))
        elif args.command == 'inventory':
            doc, report = inventory()
            out = {'registry': validate(doc), 'report': report}
        elif args.command == 'import-skillq':
            out = validate(import_metadata(json.loads(checked_path(args.path).read_text())))
        else:
            documents = [load(p) for p in args.config]
            doc = resolve(documents)
            if args.command in ('library-plan','library-adopt'):
                from .library import plan_library,adopt_library
                if args.command=='library-plan':out=plan_library(doc,args.manifest,args.root,args.expected_sha256)
                else:out=adopt_library(doc,args.plan,args.expected_sha256,args.state,args.out,args.client,args.owner)
            elif args.command in ('machine-approve','machine-revoke','machine-status','client-prepare','reconcile-adopt'):
                from .managed import approve,revoke,report,prepare,reconcile
                if args.command=='machine-approve':out=approve(doc,args.state,args.id,args.client,args.owner,args.expected_sha256,args.artifact)
                elif args.command=='machine-revoke':out=revoke(args.state,args.id)
                elif args.command=='machine-status':out=report(doc,args.state,args.client)
                elif args.command=='client-prepare':out=prepare(doc,args.config,args.state,args.client,args.profile,args.sdk_root,args.executable,args.out,args.tool_only,args.opencode_major,runtime_env={'CAPREG_PROPOSAL_DIR':args.proposal_dir} if args.proposal_dir else None)
                else:out=reconcile(args.config,args.target,args.candidate,args.id,args.owner,args.expected_sha256)
            elif args.command.startswith('credential-'):
                from .credentials import export_credentials,import_credentials,check_credentials,credential_exec
                if args.command=='credential-export':out=export_credentials(doc,args.provider,args.scope,args.recipient,args.out)
                elif args.command=='credential-import':out=import_credentials(doc,args.provider,args.scope,args.archive,args.identity,args.out)
                elif args.command=='credential-check':out=check_credentials(doc,args.provider,args.scope,args.archive,args.identity)
                else:out=credential_exec(doc,args.provider,args.scope,args.archive,args.identity,args.argv[1:] if args.argv[:1]==['--'] else args.argv)
            elif args.command == 'client-run':
                from .clients import run_client
                return run_client(doc,args.config,args.profile,args.sdk_root,args.client,
                                  args.arguments[1:] if args.arguments[:1]==['--'] else args.arguments,args.executable,args.project)
            elif args.command == 'client-config':
                from .clients import opencode_config
                out = opencode_config(doc, args.config, args.profile, args.sdk_root, args.project,major=args.opencode_major)
            elif args.command == 'execute':
                out = call_tool(doc, args.profile, 'capability_execute', {'id':args.id, 'operation':args.operation, 'inputs':json.loads(args.inputs)})
            elif args.command == 'tool':
                out = call_tool(doc, args.profile, args.name, json.loads(args.arguments))
            elif args.command == 'set-enabled':
                from .operations import edit_registry
                out = edit_registry(args.config, args.target, ident=args.id, enabled=args.enabled == 'true')
            elif args.command == 'select-route':
                raise RegistryError('registry inference selection is retired; configure inference in the harness')
            elif args.command == 'infer':
                from .operations import inference
                out = inference(doc, args.prompt, args.project, args.stream)
            elif args.command == 'provider-plan':
                out = provider_plan(doc, args.project, args.client, args.profile)
            elif args.command == 'runtime-tool':
                request = json.load(sys.stdin)
                out = call_tool(doc, args.profile, request['name'], request.get('arguments', {}))
            elif args.command == 'serve-mcp':
                from .runtime import exposed
                exposed(doc, args.profile)
                return subprocess.call(mcp_command(args.config, args.profile, args.sdk_root))
            elif args.command == 'codex-probe':
                if any(d['layer'] == 'project' for d in documents):
                    raise RegistryError('project-specific native account integration is unavailable; no personal fallback')
                out = codex_probe(doc, args.config, args.profile, args.sdk_root, args.id, args.execute, args.model, args.project)
            elif args.command == 'validate':
                out = {'valid': True, 'capabilities': len(doc['capabilities'])}
            elif args.command == 'resolve':
                out = doc
            elif args.command == 'list':
                out = search(doc, args.query, args.kind)
            elif args.command == 'skill-read':
                out = read_request(doc, args.id)
            elif args.command == 'route':
                out = route(doc, args.project)
            else:
                out = plan(doc, args.client, args.profile, args.project)
                if args.command == 'export':
                    target = Path(args.out).expanduser()
                    # Only a newly created directory, never replace any file or harness config.
                    target.mkdir(parents=False, exist_ok=False)
                    (target / 'plan.json').write_text(canonical(out))
                    (target / 'codex.preview.toml').write_text(codex_toml(out))
                    out = {'previewDirectory': str(target), 'written': ['plan.json', 'codex.preview.toml']}
        print(canonical(out), end='')
        return 0
    except (RegistryError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        # No parser/source exception text or values escape the CLI error channel.
        if args.command in ('infer', 'select-route') or (args.command == 'codex-probe' and args.model is not None):
            print('capreg: registry inference selection is retired; configure models, provider URLs and model authentication separately in the harness.', file=sys.stderr)
            return 2
        if args.command.startswith('operator-') or args.command in ('reconcile-preview','reconcile-apply','reconcile-rollback'):
            from .operator import diagnostic
            print(canonical(diagnostic(error)),end='')
            return 2
        if args.command=='local-inspect':
            print('capreg: local MCP unavailable or protocol/catalog verification failed. Open the approved app on this machine and retry; no contract or approval was created.',file=sys.stderr)
            return 2
        print('capreg: invalid or blocked operation; check schema, explicit billing scope, credential status and output path.', file=sys.stderr)
        return 2
