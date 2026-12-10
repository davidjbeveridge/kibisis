#!/usr/bin/env python3
"""Single-version release metadata, tightly bounded npm packaging, and audit."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tomllib

ROOT=Path(__file__).resolve().parents[1]
PACKAGE='@davidjbeveridge/kibisis'
VERSION=re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)')
ALLOWED_TOP={'package.json','README.md','CHANGELOG.md','LICENSE','bin/kib',
             'npm/cli.cjs','npm/bootstrap.py','docs/kibisis-install.md','docs/quickstart.md'}
SECRET=re.compile(rb'(?:gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{30,}|sk-[A-Za-z0-9_-]{24,}|AKIA[A-Z0-9]{16}|xox[baprs]-[A-Za-z0-9-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)')
PRIVATE_HOST=re.compile(rb'(?i)(?:/Users/[a-z0-9._-]+|\.ts\.net\b|@gmail\.com\b)')
MAX_BYTES=32*1024*1024


def fail(message):
    raise SystemExit(message)


def checked_version():
    pkg=json.loads((ROOT/'package.json').read_text())
    version=pkg['version']
    if pkg['name']!=PACKAGE or not VERSION.fullmatch(version):
        fail('Invalid npm package name or stable SemVer.')
    python=tomllib.loads((ROOT/'pyproject.toml').read_text())['project']['version']
    init=(ROOT/'capreg/__init__.py').read_text()
    mcp=(ROOT/'capreg/mcp_server.mjs').read_text()
    if (python!=version or not re.search(r'^__version__ = "'+re.escape(version)+r'"$',init,re.M)
        or not re.search(r"new McpServer\(\{ name: 'capability-registry', version: '"+re.escape(version)+r"'",mcp)):
        fail('npm, Python, CLI and MCP versions must agree.')
    return version


def set_version(version):
    if not VERSION.fullmatch(version):
        fail('Expected canonical stable SemVer, e.g. 0.16.1.')
    current=checked_version()
    if tuple(map(int,version.split('.')))<=tuple(map(int,current.split('.'))):
        fail('Release versions must increase; use kib rollback for installed code.')
    replacements=[
        ('package.json',r'(?m)^  "version": "[^"]+",',f'  "version": "{version}",'),
        ('pyproject.toml',r'(?m)^version = "[^"]+"$',f'version = "{version}"'),
        ('capreg/__init__.py',r'(?m)^__version__ = "[^"]+"$',f'__version__ = "{version}"'),
        ('capreg/mcp_server.mjs',r"(new McpServer\(\{ name: 'capability-registry', version: ')[^']+(')",rf'\g<1>{version}\g<2>'),
    ]
    changes={}
    for name,pattern,replacement in replacements:
        path=ROOT/name
        output,count=re.subn(pattern,replacement,path.read_text())
        if count!=1:
            fail('Unexpected version field: '+name)
        changes[path]=output
    for path,output in changes.items():
        path.write_text(output)
    return checked_version()


def allowed(name):
    if name in ALLOWED_TOP or name == 'capreg/skills/chat/kib/SKILL.md':
        return True
    p=PurePosixPath(name)
    if (not p.parts or p.parts[0]!='capreg' or
        any(part.startswith('.') or part in ('__pycache__','node_modules') for part in p.parts)):
        return False
    if p.parts[:3]==('capreg','skills','bin'):
        return len(p.parts)==4 and p.name in ('claude','opencode','pi','fx','hermes')
    return p.suffix in ('.py','.mjs') or name=='capreg/schema.json' or (
        len(p.parts)==3 and p.parts[1]=='skills' and p.suffix in ('.md','.swift'))


def audit(archive,version):
    names=set()
    total=0
    with tarfile.open(archive,'r:gz') as tar:
        for entry in tar:
            name=entry.name
            if not name.startswith('package/') or name in names or not entry.isfile():
                fail('Unexpected tarball member: '+name)
            names.add(name)
            relative=name[len('package/'):]
            p=PurePosixPath(relative)
            if p.is_absolute() or '..' in p.parts or not allowed(relative):
                fail('Unexpected package payload: '+relative)
            total+=entry.size
            if total>MAX_BYTES or entry.size>4*1024*1024:
                fail('Package exceeds release size limits.')
            data=tar.extractfile(entry).read()
            if SECRET.search(data) or PRIVATE_HOST.search(data):
                fail('Potential private or credential-like content: '+relative)
            if relative=='package.json':
                pkg=json.loads(data)
                if (pkg.get('name')!=PACKAGE or pkg.get('version')!=version or
                    pkg.get('private') is True or pkg.get('dependencies') or pkg.get('optionalDependencies')
                    or any(k in pkg.get('scripts',{}) for k in ('preinstall','install','postinstall','prepare'))):
                    fail('Unexpected package identity, dependencies, or install lifecycle scripts.')
    required={'package/'+name for name in ALLOWED_TOP if name!='LICENSE'}
    required.update('package/'+name for name in ('capreg/kib.py','capreg/kib_install.py','capreg/kib_setup.py','capreg/schema.json',
                    'capreg/mcp_server.mjs','capreg/operator_mcp.mjs','capreg/operator_mcp.py','capreg/skills/chat/kib/SKILL.md','capreg/skills/skillq.py','capreg/skills/SkillEvents.swift'))
    if not required<=names:
        fail('Missing required package files: '+', '.join(sorted(required-names)))
    return {'version':version,'files':len(names),'uncompressedBytes':total,
            'sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'archive':str(archive)}


def pack(output):
    version=checked_version()
    if f'## [{version}]' not in (ROOT/'CHANGELOG.md').read_text():
        fail('Add release notes for '+version+' before packing.')
    output=Path(output).resolve()
    output.mkdir(parents=True,exist_ok=True)
    result=subprocess.run(['npm','pack','--json','--ignore-scripts','--pack-destination',str(output)],
                          cwd=ROOT,check=True,capture_output=True,text=True)
    info=json.loads(result.stdout)
    if not isinstance(info,list) or len(info)!=1:
        fail('Expected exactly one npm package.')
    filename=info[0]['filename']
    if Path(filename).name!=filename or not filename.endswith('.tgz'):
        fail('Unexpected npm tarball name.')
    archive=output/filename
    return audit(archive,version)


def main():
    p=argparse.ArgumentParser()
    sub=p.add_subparsers(dest='command',required=True)
    v=sub.add_parser('version')
    v.add_argument('--set')
    a=sub.add_parser('pack')
    a.add_argument('--out',default='dist')
    a=sub.add_parser('audit')
    a.add_argument('archive')
    args=p.parse_args()
    if args.command=='version':
        print(set_version(args.set) if args.set else checked_version())
    else:
        result=pack(args.out) if args.command=='pack' else audit(Path(args.archive),checked_version())
        print(json.dumps(result,indent=2))


if __name__=='__main__':
    main()
