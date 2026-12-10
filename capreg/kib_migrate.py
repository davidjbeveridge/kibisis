"""Reviewed legacy command migration. All legacy data stays in place."""
import argparse
import copy
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import stat
import tempfile
import tomllib
import uuid

from .core import RegistryError, canonical
from . import kib_install as install
from .importers import checked_path
from .interop import NAME, KINDS, path_keys, json_clean, json_load, _object, parse

MAX_CONFIG = 1024 * 1024
TEXT_MARKERS = ('## Selective skill discovery','## Shared skill discovery',
                '# Skillq direct launchers','Before specialized work',
                'name: skill-search')
INSTRUCTIONS = ('.agents/skills/skill-search/SKILL.md','.codex/AGENTS.md',
                '.claude/CLAUDE.md','.config/opencode/AGENTS.md',
                '.pi/agent/AGENTS.md','.fx/AGENTS.md','.hermes/SOUL.md',
                '.local/share/skill-directory/INSTRUCTIONS.md',
                '.local/share/skill-directory/bin/claude',
                '.local/share/skill-directory/bin/opencode',
                '.local/share/skill-directory/bin/pi',
                '.local/share/skill-directory/bin/fx',
                '.local/share/skill-directory/bin/hermes')
NATIVE = (('codex','.codex/config.toml'),('claude','.claude.json'),
          ('opencode-v1','.config/opencode/opencode.json'),
          ('opencode-v1','.config/opencode/opencode.jsonc'),
          ('pi','.pi/agent/mcp.json'))
SERVICES = ('com.capreg.peer-sync','com.capreg.daemon','local.skillq.automatic')


def _path(value):
    path = checked_path(value)
    if (not path.is_absolute() or path.resolve(strict=True) != path or
            not path.is_file() or path.stat().st_uid != os.getuid() or
            path.stat().st_nlink != 1):
        raise RegistryError('explicit real user-owned file required')
    return path


def _read(path):
    return install._read(_path(path),MAX_CONFIG)


def _edit(text, changes):
    end = len(text)
    for row in sorted(changes,key=lambda r:r['start'],reverse=True):
        start,old,new = row['start'],row['old'],row['new']
        if type(start) is not int or not 0 <= start <= end or start+len(old)>end or text[start:start+len(old)]!=old:
            raise RegistryError('migration patch no longer matches original')
        text = text[:start]+new+text[start+len(old):]
        end = start
    return text


def _inverse(changes):
    offset = 0
    result = []
    for row in sorted(changes,key=lambda r:r['start']):
        result.append({'start':row['start']+offset,'old':row['new'],'new':row['old']})
        offset += len(row['new'])-len(row['old'])
    return result


def _instruction(text, explicit):
    # Default sources require a recognizable generated instruction/launcher.
    if not explicit and not any(marker in text for marker in TEXT_MARKERS):
        return []
    home = str(Path.home().resolve())
    pattern = re.compile(
        r'(?P<absolute>(?:~|\$HOME|'+re.escape(home)+r')/\.local/bin/skillq)(?=[ \t"\x60]|$)'
        r'|(?P<skill>(?<=\x60)skillq)(?=[ \t])'
        r'|(?P<registry>(?<=\x60)capreg)(?=[ \t])')
    changes=[]
    for match in pattern.finditer(text):
        value=match.group()
        new=(value[:-len('skillq')]+'kib' if match.group('absolute') else
             'kib' if match.group('skill') else 'kib registry')
        changes.append({'start':match.start(),'old':value,'new':new})
    return changes


def _json_field(text, keys):
    cleaned=json_clean(text)
    pos=len(cleaned)-len(cleaned.lstrip())
    for i,key in enumerate(keys):
        rows,_=_object(cleaned,pos)
        if key not in rows:
            raise RegistryError('native registry field unavailable')
        left,right,value=rows[key]
        if i==len(keys)-1:
            return left,right,value
        if not isinstance(value,dict):
            raise RegistryError('native registry object required')
        pos=left
    raise RegistryError('empty native field selector')


def _toml_field(text,key,expected):
    # Generated single-line tables/values only; preserve comments and other bytes.
    headers=list(re.finditer(r'(?m)^[ \t]*\[[^\r\n]+\][ \t]*(?:#[^\r\n]*)?$',text))
    matches=[(i,m) for i,m in enumerate(headers)
             if re.fullmatch(r'[ \t]*\[mcp_servers\.capability_registry\][ \t]*(?:#.*)?',m.group())]
    if len(matches)!=1:
        raise RegistryError('unrecognized legacy Codex registry table')
    index,header=matches[0]
    left=header.end();right=headers[index+1].start() if index+1<len(headers) else len(text)
    fields=list(re.finditer(r'(?m)^[ \t]*'+re.escape(key)+r'[ \t]*=[ \t]*',text[left:right]))
    if len(fields)!=1:
        raise RegistryError('legacy registry field needs manual migration')
    start=left+fields[0].end()
    try:
        value,end=json.JSONDecoder().raw_decode(text,start)
    except ValueError:
        raise RegistryError('non-generated legacy TOML value') from None
    if value!=expected or '\n' in text[start:end]:
        raise RegistryError('unrecognized legacy TOML value')
    line_end=text.find('\n',end)
    if line_end<0:line_end=len(text)
    if not re.fullmatch(r'[ \t\r]*(?:#.*)?',text[end:line_end]):
        raise RegistryError('unexpected native TOML field suffix')
    return start,end,value


def _bridge(entry,kind):
    # Only the recognized legacy facade, not arbitrary native MCPs.
    array=kind in ('paperclip-v1','opencode-v1','opencode-v2')
    if array:
        if entry.get('type')!='local' or not isinstance(entry.get('command'),list):
            raise RegistryError('unrecognized local facade')
        argv=entry['command']
    else:
        if not isinstance(entry.get('command'),str) or not isinstance(entry.get('args'),list):
            raise RegistryError('unrecognized local facade')
        argv=[entry['command'],*entry['args']]
    stable=str(install.launcher())
    if argv[:2]==[stable,'mcp-bridge']:
        return None
    if len(argv)<6 or not all(isinstance(v,str) and v and not any(c in v for c in '\r\n\x00') for v in argv):
        raise RegistryError('unrecognized legacy registry command')
    node,script,sdk,python,profile,*configs=argv
    if Path(node).name not in ('node','node.exe') or not all(Path(v).is_absolute() for v in (script,sdk,python,*configs)):
        raise RegistryError('unrecognized legacy registry runtime')
    script=Path(script)
    if script.name!='mcp_server.mjs' or script.parent.name!='capreg' or not script.is_file():
        raise RegistryError('legacy registry script unavailable')
    code=install._read(script).decode()
    if 'capability_search' not in code or 'runtime-tool' not in code:
        raise RegistryError('legacy registry script ownership not recognized')
    node=shutil.which(node)
    if not node or not Path(node).is_absolute():
        raise RegistryError('legacy Node executable unavailable')
    if not Path(sdk).is_dir() or not all(Path(v).is_file() for v in configs):
        raise RegistryError('legacy registry inputs unavailable')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,199}',profile):
        raise RegistryError('unrecognized registry profile')
    from .interop import profile_scope
    profile_scope(kind,configs,profile)
    args=['mcp-bridge','--node',node,'--sdk-root',sdk,'--profile',profile]
    for config in configs:
        args+=['--config',config]
    return {'command':[stable,*args]} if array else {'command':stable,'args':args}


def _native(text,kind):
    if kind not in KINDS:
        raise RegistryError('unqualified native configuration format')
    raw=text.encode()
    servers=parse(raw,kind)
    if NAME not in servers:
        return []
    entry=servers[NAME]
    replacement=_bridge(entry,kind)
    if replacement is None:
        return []
    edits=[]
    for key,value in replacement.items():
        left,right,previous=(_toml_field(text,key,entry[key]) if kind=='codex'
                             else _json_field(text,[*path_keys(kind),NAME,key]))
        if previous!=entry[key]:
            raise RegistryError('native field value changed')
        # Never include comments within an old command/args value in a receipt.
        if kind!='codex' and text[left:right]!=json_clean(text[left:right]):
            raise RegistryError('commented legacy argv needs manual review')
        edits.append({'start':left,'old':text[left:right],
                      'new':json.dumps(value,ensure_ascii=True,separators=(',',':'))})
    after=_edit(text,edits).encode()
    loader=(lambda data:tomllib.loads(data.decode())) if kind=='codex' else json_load
    expected=copy.deepcopy(loader(raw))
    current=expected
    for key in path_keys(kind):
        current=current[key]
    current[NAME].update(replacement)
    if loader(after)!=expected:
        raise RegistryError('native semantic preservation check failed')
    return edits


def _service(text,label):
    doc=plistlib.loads(text.encode())
    if doc.get('Label')!=label:
        raise RegistryError('unrecognized legacy service label')
    argv=doc.get('ProgramArguments')
    if not isinstance(argv,list) or not all(isinstance(v,str) for v in argv):
        raise RegistryError('unrecognized legacy service argv')
    # Recognize only generated services. Preserve the label, interval, and logs.
    if set(doc)-{'Label','ProgramArguments','WorkingDirectory','RunAtLoad','StartInterval',
                  'KeepAlive','ProcessType','StandardOutPath','StandardErrorPath','EnvironmentVariables'}:
        raise RegistryError('custom service needs manual review')
    env=doc.get('EnvironmentVariables',{})
    if not isinstance(env,dict) or set(env)-{'PATH','HOME'}:
        raise RegistryError('custom service environment needs manual review')
    stable=str(install.launcher())
    if argv and argv[0]==stable:
        return []
    if label=='local.skillq.automatic':
        old=Path.home().resolve()/'.local/share/skill-directory/skillq.py'
        new=install.root()/'current/capreg/skills/skillq.py'
        if len(argv)==4 and argv[3]==str(new):
            return []
        if (len(argv)!=4 or Path(argv[0]).name!='skill-events' or
                argv[1]!=str(Path.home().resolve()) or argv[3]!=str(old) or
                not Path(argv[2]).is_absolute()):
            raise RegistryError('unrecognized Skillq watcher invocation')
        doc['ProgramArguments']=[*argv[:3],str(new)]
    else:
        expected='sync-once' if label=='com.capreg.peer-sync' else 'daemon-tick'
        if len(argv)<5 or argv[1:4]!=['-m','capreg',expected]:
            raise RegistryError('unrecognized Capability Registry service invocation')
        flags=argv[4:]
        allowed={'--settings'} if expected=='sync-once' else {'--config-file','--expected-sha256','--state'}
        if len(flags)!=2*len(allowed) or set(flags[::2])!=allowed:
            raise RegistryError('unrecognized generated service flags')
        doc['ProgramArguments']=[stable,expected,*flags]
    return [{'start':0,'old':text,'new':plistlib.dumps(doc).decode()}]


def _sources(native,instructions):
    home=Path.home().resolve()
    rows=[]
    for relative in INSTRUCTIONS:
        path=home/relative
        if path.exists() or path.is_symlink():
            rows.append(('instruction',str(path),False))
    for kind,relative in NATIVE:
        path=home/relative
        if path.exists() or path.is_symlink():
            if kind=='opencode-v1':
                try:
                    data=json_load(_read(path))
                    if isinstance(data.get('mcp'),dict) and isinstance(data['mcp'].get('servers'),dict):
                        kind='opencode-v2'
                except (OSError,ValueError,TypeError):
                    pass
            rows.append((kind,str(path),False))
    for label in SERVICES:
        path=home/'Library/LaunchAgents'/(label+'.plist')
        if path.exists() or path.is_symlink():
            rows.append(('service:'+label,str(path),False))
    for kind,path in native:
        rows.append((kind,str(Path(path).expanduser().absolute()),True))
    for path in instructions:
        rows.append(('instruction',str(Path(path).expanduser().absolute()),True))
    return sorted({row[1]:row for row in rows}.values(),key=lambda r:r[1])


def _build(native,instructions):
    changes,blocked=[],[]
    for kind,value,explicit in _sources(native,instructions):
        try:
            path=_path(value)
            raw=_read(path)
            text=raw.decode('utf-8')
            if kind=='instruction':
                edits=_instruction(text,explicit)
            elif kind.startswith('service:'):
                edits=_service(text,kind.split(':',1)[1])
            else:
                edits=_native(text,kind)
            if not edits:
                continue
            after=_edit(text,edits).encode()
            if raw==after:
                continue
            changes.append({'kind':kind,'path':str(path),'beforeSha256':install._sha(raw),
                            'afterSha256':install._sha(after),'mode':stat.S_IMODE(path.stat().st_mode),
                            'edits':edits})
        except (OSError,ValueError,TypeError,KeyError,UnicodeError,plistlib.InvalidFileException):
            blocked.append({'kind':kind,'path':value,'reason':'unrecognized-or-unavailable; preserved'})
    return {'schemaVersion':1,'launcher':str(install.launcher()),
            'native':[list(row) for row in native],'instructions':list(instructions),
            'changes':changes,'blocked':blocked,'legacyDataMoved':False,'grantsChanged':False}


def _dir():
    return install._private(install.root()/'migration')


def _output(directory,path):
    if path is None:
        return directory/('plan-'+uuid.uuid4().hex+'.json')
    path=Path(path).expanduser().absolute()
    if path.parent!=directory or path.is_symlink() or path.exists():
        raise RegistryError('new plan path within private Kibisis migration directory required')
    return path


def _require_install():
    if not install.launcher().is_file() or not install.doctor()['releaseVerified']:
        raise RegistryError('install and verify stable Kibisis launcher first')


def plan(native=(),instructions=(),out=None):
    _require_install()
    with install.lock():
        directory=_dir()
        doc=_build(native,instructions)
        path=_output(directory,out)
        raw=canonical(doc).encode()
        install._write(path,raw)
        return {'plan':str(path),'sha256':install._sha(raw),'changes':[
            {'path':row['path'],'kind':row['kind']} for row in doc['changes']],
            'blocked':doc['blocked'],'nativeChanged':False,
            'legacySkillqWatcherKept':True,'reloadRequired':[
                row['path'] for row in doc['changes'] if row['kind'].startswith('service:')]}


def _document(path,expected,directory):
    path=Path(path).expanduser().absolute()
    if path.parent!=directory or path.is_symlink():
        raise RegistryError('private local migration document required')
    raw=install._read(path,8*1024*1024)
    if not isinstance(expected,str) or install._sha(raw)!=expected:
        raise RegistryError('review exact migration document SHA-256 first')
    doc=json.loads(raw)
    if doc.get('schemaVersion')!=1 or doc.get('launcher')!=str(install.launcher()):
        raise RegistryError('foreign migration document')
    return doc,raw


def _replace(path,old,new,mode):
    fd,temp=tempfile.mkstemp(prefix='.kib-migrate-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(new)
            os.fchmod(stream.fileno(),mode)
            stream.flush()
            os.fsync(stream.fileno())
        if _read(path)!=old or stat.S_IMODE(path.stat().st_mode)!=mode:
            raise RegistryError('native file changed during migration')
        os.replace(temp,path)
        install._fsync_dir(path.parent)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _prepared(doc,reverse=False):
    pending=[]
    for row in doc['changes']:
        path=_path(row['path'])
        old=_read(path)
        before,after=row['beforeSha256'],row['afterSha256']
        digest=install._sha(old)
        if reverse and digest==before:
            continue
        if digest!=(after if reverse else before) or stat.S_IMODE(path.stat().st_mode)!=row['mode']:
            raise RegistryError('migration file changed; preserve user edit')
        edits=_inverse(row['edits']) if reverse else row['edits']
        new=_edit(old.decode(),edits).encode()
        if install._sha(new)!=(before if reverse else after):
            raise RegistryError('migration inverse or output hash mismatch')
        pending.append((path,old,new,row['mode']))
    return pending


def apply(path,expected):
    _require_install()
    with install.lock():
        directory=_dir()
        doc,raw=_document(path,expected,directory)
        if _build(doc['native'],doc['instructions'])!=doc:
            raise RegistryError('legacy inputs changed; create a new migration plan')
        pending=_prepared(doc)
        receipt=directory/('receipt-'+expected+'.json')
        if receipt.exists():
            raise RegistryError('migration already attempted; inspect receipt or roll back')
        install._write(receipt,raw)
        install._fsync_dir(directory)
        # Recovery intent is durable before the first native write.
        for row in pending:
            _replace(*row)
    return {'changed':len(pending),'receipt':str(receipt),'receiptSha256':expected,
            'blocked':doc['blocked'],'legacyDataMoved':False,'grantsChanged':False,
            'reloadRequired':[r['path'] for r in doc['changes'] if r['kind'].startswith('service:')],
            'restartHarnesses':True}


def rollback(path,expected):
    with install.lock():
        doc,_=_document(path,expected,_dir())
        pending=_prepared(doc,True)
        for row in pending:
            _replace(*row)
    return {'restored':len(pending),'grantsChanged':False,'restartHarnesses':True,
            'reloadRequired':[r['path'] for r in doc['changes'] if r['kind'].startswith('service:')]}


def main(argv):
    parser=argparse.ArgumentParser(prog='kib migrate')
    group=parser.add_mutually_exclusive_group()
    group.add_argument('--apply',metavar='PLAN')
    group.add_argument('--rollback',metavar='RECEIPT')
    parser.add_argument('--expected-sha256')
    parser.add_argument('--native',action='append',nargs=2,default=[],metavar=('FORMAT','PATH'))
    parser.add_argument('--instruction',action='append',default=[])
    parser.add_argument('--out')
    args=parser.parse_args(argv)
    if args.apply or args.rollback:
        if not args.expected_sha256 or args.native or args.instruction or args.out:
            parser.error('apply/rollback requires exact receipt hash and no new sources')
        result=(apply if args.apply else rollback)(args.apply or args.rollback,args.expected_sha256)
    else:
        result=plan(args.native,args.instruction,args.out)
    print(canonical(result),end='')
    return 0
