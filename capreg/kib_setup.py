"""Small, guided native setup for an installed Kibisis CLI."""
import argparse
import sys

from .core import RegistryError, canonical
from . import kib_install, kib_migrate


def main(argv):
    parser=argparse.ArgumentParser(prog='kib setup',
        description='Discover existing integrations and apply only recognized, reviewed command migration.')
    parser.add_argument('--yes',action='store_true',
        help='Apply recognized changes without an interactive prompt (unrecognized inputs are preserved).')
    parser.add_argument('--plan-only',action='store_true',
        help='Print a migration plan without writing native configuration.')
    parser.add_argument('--native',action='append',nargs=2,default=[],metavar=('FORMAT','PATH'))
    parser.add_argument('--instruction',action='append',default=[])
    args=parser.parse_args(argv)
    if args.yes and args.plan_only:
        parser.error('--yes and --plan-only are mutually exclusive')
    status=kib_install.doctor()
    if not status['releaseVerified']:
        raise RegistryError('install Kibisis before native setup')
    plan=kib_migrate.plan(args.native,args.instruction)
    print(canonical(plan),end='')
    if not plan['changes']:
        if not status['legacySkillqConfig']:
            print('No existing Skillq configuration. Discovery works now. For optional native selective skill setup on a fresh machine, run kib skills-setup --base-only, then kib setup.',file=sys.stderr)
        if plan['blocked']:
            print('Some inputs need manual review; use kib migrate with explicit native paths.',file=sys.stderr)
        return 0
    if args.plan_only:
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            print('No native edits made. Review the plan and rerun kib setup --yes or kib migrate --apply with its hash.',file=sys.stderr)
            return 0
        answer=input('Apply the listed recognized command migrations? [y/N] ')
        if answer.strip().lower() not in ('y','yes'):
            print('No native edits made.')
            return 0
    result=kib_migrate.apply(plan['plan'],plan['sha256'])
    print(canonical(result),end='')
    print('Restart affected harness sessions and reload listed services as needed. Keep the receipt for rollback.',file=sys.stderr)
    return 0
