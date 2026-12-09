"""Small, guided native setup for an installed Kibisis CLI."""
import argparse
import sys

from .core import RegistryError, canonical
from . import codex_operator_setup, kib_install, kib_migrate


def main(argv):
    parser=argparse.ArgumentParser(prog='kib setup',
        description='Review native migrations and register the Kibisis operator MCP in Codex.')
    parser.add_argument('--yes',action='store_true',
        help='Apply the listed migrations and register the full operator MCP without an interactive prompt.')
    parser.add_argument('--plan-only',action='store_true',
        help='Print a migration plan without writing native configuration.')
    parser.add_argument('--native',action='append',nargs=2,default=[],metavar=('FORMAT','PATH'))
    parser.add_argument('--instruction',action='append',default=[])
    parser.add_argument('--operator-sdk-root', help='Use this installed MCP SDK for Codex operator setup.')
    args=parser.parse_args(argv)
    if args.yes and args.plan_only:
        parser.error('--yes and --plan-only are mutually exclusive')
    status=kib_install.doctor()
    if not status['releaseVerified']:
        raise RegistryError('install Kibisis before native setup')
    plan=kib_migrate.plan(args.native,args.instruction)
    operator = codex_operator_setup.plan(args.operator_sdk_root)
    add_operator = operator['status'] == 'add'
    print(canonical({**plan, 'codexOperatorMcp': operator}),end='')
    if not plan['changes'] and not add_operator:
        if not status['legacySkillqConfig']:
            print('No existing Skillq configuration. Discovery works now. For optional native selective skill setup on a fresh machine, run kib skills-setup --base-only, then kib setup.',file=sys.stderr)
        if plan['blocked']:
            print('Some inputs need manual review; use kib migrate with explicit native paths.',file=sys.stderr)
        return 0
    if args.plan_only:
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            print('No native edits made. Review the plan and rerun kib setup with --yes.',file=sys.stderr)
            return 0
        answer=input('Apply the listed native setup changes? [y/N] ')
        if answer.strip().lower() not in ('y','yes'):
            print('No native edits made.')
            return 0
    if plan['changes']:
        result=kib_migrate.apply(plan['plan'],plan['sha256'])
        print(canonical(result),end='')
        print('Keep the migration receipt for rollback.',file=sys.stderr)
    if add_operator:
        print(canonical({'codexOperatorMcp': codex_operator_setup.apply(operator, args.operator_sdk_root)}),end='')
    print('Restart affected harness sessions and reload listed services as needed.',file=sys.stderr)
    return 0
