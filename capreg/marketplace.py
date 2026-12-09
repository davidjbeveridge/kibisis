"""Codex-native marketplace packaging for approved skills and pinned resource trees.

Registration and installation happen only in a generated independent CODEX_HOME.
No app grants, authentication, public directory or native user settings are changed.
"""
import json
import hashlib
import os
from pathlib import Path
import re
import subprocess

from .core import RegistryError, canonical, load, resolve
from .managed import approved_entries, local_path, machine_state
from .operations import digest


def build(setup, install=False):
    setup = local_path(setup)
    manifest = json.loads((setup / 'manifest.json').read_text())
    if manifest['client'] != 'codex' or digest(manifest['executable']) != manifest['executableSha256']:
        raise RegistryError('reviewed isolated Codex setup required')
    doc = resolve([load(p) for p in manifest['configs']])
    caps = approved_entries(doc, manifest['ledger'], 'codex')
    source = setup / 'marketplace'
    if source.exists():
        raise RegistryError('marketplace already generated; create a fresh setup for upgrades')
    skills = {}; blocked = []; seen_sources = {};source_ids=[];source_approvals={}
    ledger=machine_state(manifest['ledger'])
    for ident, entry in caps.items():
        if entry['kind'] != 'skill': continue
        original = Path(entry['locator'][5:]).expanduser();path=original.resolve()
        if str(path) in seen_sources:
            blocked.append({'id':ident,'reason':'same installed source already packaged as '+seen_sources[str(path)]})
            continue
        receipt=ledger['approvals'][ident]; resources={}
        for resource in path.parent.rglob('*'):
            if not resource.is_file():continue
            relative=str(resource.relative_to(path.parent))
            if relative=='SKILL.md':continue
            if (resource.is_symlink() or str(resource) not in receipt['files']
                    or str(path.parent) not in receipt.get('trees',{})):
                resources=None;break
            data=resource.read_bytes()
            if hashlib.sha256(data).hexdigest()!=receipt['files'][str(resource)]:
                raise RegistryError('reviewed resource changed during packaging')
            resources[relative]={'bytes':data,'mode':resource.stat().st_mode & 0o777}
        if resources is None:
            blocked.append({'id':ident,'reason':'resource-bearing skill needs a reviewed complete package; MCP skill_read remains available'})
            continue
        name = re.sub('[^a-z0-9-]', '-', ident.lower()).strip('-')
        if not name or name in skills:
            raise RegistryError('skill package name collision')
        raw=path.read_bytes()
        expected=receipt['files'].get(str(original),receipt['files'].get(str(path)))
        if hashlib.sha256(raw).hexdigest()!=expected:
            raise RegistryError('reviewed skill changed during packaging')
        body = raw.decode('utf8').replace('\r\n','\n').replace('\r','\n')
        # Preserve existing frontmatter when present; provide it for plain instruction files.
        if not body.startswith('---\n'):
            body = '---\nname: ' + name + '\ndescription: Approved registry shared instructions.\n---\n\n' + body
        skills[name] = {'body':body,'resources':resources}
        seen_sources[str(path)]=ident;source_ids.append(ident)
        source_approvals[ident]=receipt
    if not skills:
        raise RegistryError('no approved single-file skills available for native packaging')
    plugin = source / 'plugins/registry-shared-skills'
    (source / '.agents/plugins').mkdir(parents=True, mode=0o700)
    (plugin / '.codex-plugin').mkdir(parents=True)
    (plugin / '.codex-plugin/plugin.json').write_text(canonical({
        'name':'registry-shared-skills','description':'Locally approved shared registry skills',
        'version':'1.0.0','skills':'./skills/','author':{'name':'Kibisis'}}))
    for name, skill in skills.items():
        directory = plugin / 'skills' / name; directory.mkdir(parents=True)
        (directory / 'SKILL.md').write_text(skill['body'])
        for relative,resource in skill['resources'].items():
            target=directory/relative;target.parent.mkdir(parents=True,exist_ok=True)
            target.write_bytes(resource['bytes']);target.chmod(resource['mode'])
    (source / '.agents/plugins/marketplace.json').write_text(canonical({
        'name':'capreg-local','interface':{'displayName':'Approved local registry'},
        'plugins':[{'name':'registry-shared-skills',
                    'source':{'source':'local','path':'./plugins/registry-shared-skills'},
                    'policy':{'installation':'AVAILABLE','authentication':'ON_INSTALL'},'category':'Productivity'}]}))
    pins = {str(p.relative_to(source)):digest(p) for p in source.rglob('*') if p.is_file()}
    home = setup / 'plugin-home'; home.mkdir(mode=0o700)
    commands = [[manifest['executable'],'plugin','marketplace','add',str(source),'--json'],
                [manifest['executable'],'plugin','add','registry-shared-skills@capreg-local','--json']]
    result = {'source':str(source),'codexHome':str(home),'skills':sorted(skills),'blocked':blocked,
              'sourceSha256':pins,'commands':commands,'registered':False,'installed':False,
              'authentication':'separate sign-in required for model execution; never copied',
              'nativeConfigEdits':False}
    if install:
        env = os.environ.copy(); env['CODEX_HOME'] = str(home)
        for index, command in enumerate(commands):
            current_ledger=machine_state(manifest['ledger'])
            if any(current_ledger['approvals'].get(ident)!=receipt for ident,receipt in source_approvals.items()):
                raise RegistryError('source approval changed during native installation')
            if not set(source_ids)<=set(approved_entries(doc,manifest['ledger'],'codex')):
                raise RegistryError('source approval changed before native installation')
            if (any(p.is_symlink() for p in source.rglob('*')) or
                    {str(p.relative_to(source)) for p in source.rglob('*') if p.is_file()} != set(pins)):
                raise RegistryError('generated package file set changed before native installation')
            if any(digest(source / name) != value for name,value in pins.items()):
                raise RegistryError('generated package changed before native installation')
            completed = subprocess.run(command, env=env, cwd=setup/'workspace',
                                       capture_output=True, text=True, timeout=60)
            result['registered' if index == 0 else 'installed'] = completed.returncode == 0
            if completed.returncode:
                result['blocker'] = 'installed Codex rejected native marketplace action; raw diagnostics suppressed'
                break
    (setup / 'marketplace-proof.json').write_text(canonical(result))
    return result
