"""Small, guided native setup for an installed Kibisis CLI."""
import argparse
from pathlib import Path
import sys

from .core import RegistryError, canonical
from . import codex_operator_setup, kib_install, kib_migrate


def _chat_skill_plan():
    home = Path.home().resolve()
    path = home / '.agents/skills/kib'
    source = kib_install.root() / 'current/capreg/skills/chat/kib'
    row = {'path': str(path), 'source': str(source)}
    if any(parent.is_symlink() for parent in (path.parent, path.parent.parent)):
        return {**row, 'status': 'blocked', 'reason': 'Skill directory traverses a symlink'}
    if not (source / 'SKILL.md').is_file():
        return {**row, 'status': 'blocked', 'reason': 'Bundled skill is missing from the active release'}
    if path.is_symlink() and path.readlink() == source:
        return {**row, 'status': 'installed'}
    if path.exists() or path.is_symlink():
        return {**row, 'status': 'blocked', 'reason': 'Existing kib skill is user-managed'}
    return {**row, 'status': 'add'}


def _install_chat_skill(plan):
    with kib_install.lock():
        current = _chat_skill_plan()
        if current != plan:
            if current['status'] == 'installed':
                return current
            raise RegistryError('Codex chat skill setup changed; rerun kib setup')
        path = Path(plan['path'])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(plan['source'], target_is_directory=True)
        return {**plan, 'status': 'installed'}


def main(argv):
    parser=argparse.ArgumentParser(prog='kib setup',
        description='Review native migrations and install the Kibisis skill and operator MCP in Codex.')
    parser.add_argument('--yes',action='store_true',
        help='Apply the listed setup changes without an interactive prompt.')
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
    skill = _chat_skill_plan()
    add_skill = skill['status'] == 'add'
    print(canonical({**plan, 'codexOperatorMcp': operator, 'codexChatSkill': skill}),end='')
    if not plan['changes'] and not add_operator and not add_skill:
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
    if add_skill:
        print(canonical({'codexChatSkill': _install_chat_skill(skill)}),end='')
    if add_operator:
        print(canonical({'codexOperatorMcp': codex_operator_setup.apply(operator, args.operator_sdk_root)}),end='')
    print('Restart affected harness sessions and reload listed services as needed.',file=sys.stderr)
    return 0
