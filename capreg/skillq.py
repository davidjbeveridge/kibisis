"""Skillq metadata exchange and opt-in pinned read-only subprocess adapter."""
from .core import RegistryError
from .importers import _id


def import_metadata(records):
    """Accept normalized output of Skillq metadata/search: id/title/locator/availability.

    Callers normalize their installed Skillq version outside this library. No speculative
    CLI invocation, no claim that Skillq is present on the current machine.
    """
    if not isinstance(records, list):
        raise RegistryError('Skillq exchange must be an array')
    caps = {}
    for index, record in enumerate(records):
        if not isinstance(record, dict) or not isinstance(record.get('id'), str):
            raise RegistryError('invalid Skillq metadata record')
        original = record['id']
        import re, hashlib
        if not re.fullmatch(r'[A-Za-z0-9_./-]{1,200}', original):
            raise RegistryError('invalid qualified Skillq ID')
        key = 'skill.' + _id(original.replace('/', '-'), f'unknown-{index}')
        if '/' in original: key += '-' + hashlib.sha256(original.encode()).hexdigest()[:8]
        # Do not accept arbitrary skill bodies or descriptions as registry metadata.
        locator = 'skillq:' + original
        caps[key] = {'kind': 'skill', 'title': key, 'portability': 'portable', 'locator': locator,
                     'availability': record.get('availability') if record.get('availability') in ('available', 'missing') else 'unknown',
                     'provenance': {'source': 'skillq', 'method': 'normalized-metadata-exchange'}}
    return {'schemaVersion': 1, 'layer': 'global', 'capabilities': caps}


def read_request(doc, ident):
    entry = doc['capabilities'].get(ident, {})
    if entry.get('kind') != 'skill' or not entry.get('locator', '').startswith('skillq:'):
        raise RegistryError('not a Skillq skill')
    return {'operation': 'read', 'skillId': entry['locator'][7:], 'execute': False,
            'requirement': 'Invoke installed Skillq read API using its verified CLI contract; no credential or skill-body storage here.'}


class SkillqAdapter:
    """Live read-only subprocess adapter with explicit, version-pinned CLI mapping.

    No guessed flags: the installed Skillq version's reviewed argv contract is
    supplied separately. A missing executable or changed executable fails closed.
    """
    def __init__(self, contract):
        import hashlib
        from pathlib import Path
        import re
        if not isinstance(contract, dict) or set(contract) != {'schemaVersion', 'adapter', 'executable', 'sha256', 'operations', 'output'}:
            raise RegistryError('invalid Skillq adapter contract')
        if contract['schemaVersion'] != 1 or contract['adapter'] != 'skillq-cli':
            raise RegistryError('unsupported Skillq adapter contract')
        executable = Path(contract['executable']).expanduser()
        if not executable.is_absolute() or not executable.is_file():
            raise RegistryError('Skillq executable missing; no automatic installation')
        if not re.fullmatch(r'[a-f0-9]{64}', contract['sha256']):
            raise RegistryError('Skillq executable digest is required')
        if hashlib.sha256(executable.read_bytes()).hexdigest() != contract['sha256']:
            raise RegistryError('Skillq executable changed; verify CLI contract again')
        ops = contract['operations']
        if not isinstance(ops, dict) or set(ops) != {'metadata', 'search', 'read'}:
            raise RegistryError('metadata/search/read mappings required')
        for operation, args in ops.items():
            if not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args):
                raise RegistryError('invalid Skillq argv mapping')
            if args[0] != operation:
                raise RegistryError('only metadata/search/read subcommands are permitted')
            placeholder = {'metadata': None, 'search': '{query}', 'read': '{id}'}[operation]
            for arg in args:
                if arg == placeholder:
                    continue
                # Fixed switches and command words only. No shell, URLs, inline credentials or paths.
                if not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', arg) or re.search(r'(?i)(token|secret|password|api[-_]?key)', arg):
                    raise RegistryError('unsafe fixed argument in Skillq mapping')
            if placeholder and args.count(placeholder) != 1:
                raise RegistryError('Skillq mapping needs one complete positional placeholder')
        output = contract['output']
        if not isinstance(output, dict) or set(output) != {'recordsPath', 'idField', 'bodyPath'}:
            raise RegistryError('explicit Skillq JSON normalization required')
        if not all(isinstance(v, str) and __import__('re').fullmatch(r'[A-Za-z0-9_.]*', v) for v in output.values()):
            raise RegistryError('invalid Skillq JSON field paths')
        self.contract = contract
        self.executable = executable

    @classmethod
    def load(cls, path):
        import json
        from .importers import checked_path
        try:
            contract = json.loads(checked_path(path).read_text())
            if contract.get('adapter') == 'skillq-bundled':
                from .bundled_skillq import BundledSkillqAdapter
                return BundledSkillqAdapter(contract)
            return NativeSkillqAdapter(contract) if contract.get('adapter') == 'skillq-native' else cls(contract)
        except (OSError, ValueError):
            raise RegistryError('cannot load verified Skillq contract') from None

    @staticmethod
    def _field(value, path):
        try:
            for part in path.split('.') if path else []:
                value = value[part]
            return value
        except (KeyError, TypeError):
            raise RegistryError('Skillq output does not match reviewed contract') from None

    def _run(self, operation, value=None):
        import hashlib
        import json
        import subprocess
        from .runtime import _minimal_env
        if hashlib.sha256(self.executable.read_bytes()).hexdigest() != self.contract['sha256']:
            raise RegistryError('Skillq executable changed since verification')
        if value is not None and (not isinstance(value, str) or not value or value.startswith('-') or len(value) > 200 or '\x00' in value):
            raise RegistryError('invalid Skillq positional value')
        if operation == 'read' and not __import__('re').fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,79}', value):
            raise RegistryError('invalid Skillq skill ID')
        args = [value if a in ('{query}', '{id}') else a for a in self.contract['operations'][operation]]
        try:
            result = subprocess.run([str(self.executable), *args], capture_output=True, text=True,
                                    timeout=20, env=_minimal_env())
            if result.returncode or len(result.stdout) > 2_000_000:
                raise RegistryError('Skillq command failed or exceeded output limit; raw output suppressed')
            return json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise RegistryError('Skillq invocation failed; raw output suppressed') from None

    def metadata(self):
        return self._metadata('metadata')

    def search(self, query):
        return self._metadata('search', query)

    def _metadata(self, operation, query=None):
        records = self._field(self._run(operation, query), self.contract['output']['recordsPath'])
        if not isinstance(records, list):
            raise RegistryError('Skillq metadata must normalize to an array')
        normalized = []
        for record in records:
            normalized.append({'id': self._field(record, self.contract['output']['idField']), 'availability': 'available'})
        return import_metadata(normalized)

    def read(self, ident):
        """Return only the requested skill body in memory; never cache or install it."""
        body = self._field(self._run('read', ident), self.contract['output']['bodyPath'])
        if not isinstance(body, str):
            raise RegistryError('Skillq read must normalize to text')
        # Fail closed on common credential-bearing material; never echo failed content.
        import re
        if re.search(r'(?i)(bearer\s+\S+|(?:api[_-]?key|password|access[_-]?token|secret)\s*[:=]\s*["\']?\S+|://[^\s/]+:[^\s/]+@|://\S+[?&](?:token|key|auth)=)', body):
            raise RegistryError('Skillq body may contain credentials; content suppressed')
        return {'id': ident, 'body': body, 'source': 'live-skillq', 'cached': False}


def live_status():
    """Names/paths only. No config/credentials or arbitrary executable invoked."""
    import shutil
    from pathlib import Path
    binary = shutil.which('skillq')
    if not binary:
        candidate = Path.home() / '.local/bin/skillq'
        binary = str(candidate) if candidate.is_file() else None
    return {'available': bool(binary), 'executable': binary,
            'contractVerified': False,
            'blocker': None if binary else 'Skillq executable missing from PATH and ~/.local/bin/skillq; no live metadata/search/read possible.',
            'nextStep': 'Provide a verified local Skillq installation and reviewed CLI/JSON contract; no automatic installation or remote access.'}


class NativeSkillqAdapter:
    """Verified actual Skillq contract: catalog API, search JSON, read plain text.

    Only read-only commands are exposed. No installation/policy/watch operations.
    """
    def __init__(self, contract):
        from pathlib import Path
        import hashlib
        if set(contract) != {'schemaVersion','adapter','executable','sha256','config'} or contract['schemaVersion']!=1 or contract['adapter']!='skillq-native':
            raise RegistryError('invalid native Skillq contract')
        self.contract=contract
        self.executable=Path(contract['executable']).expanduser().resolve()
        self.config=Path(contract['config']).expanduser().resolve()
        if not self.executable.is_file() or not self.config.is_file() or hashlib.sha256(self.executable.read_bytes()).hexdigest()!=contract['sha256']:
            raise RegistryError('native Skillq source changed or config missing')

    def _run(self, operation, value=None):
        import hashlib,json,os,subprocess,sys
        from pathlib import Path
        from .runtime import _minimal_env
        if hashlib.sha256(self.executable.read_bytes()).hexdigest()!=self.contract['sha256']:
            raise RegistryError('native Skillq changed')
        env=_minimal_env();env['SKILLQ_CONFIG']=str(self.config)
        if operation=='metadata':
            command=[sys.executable,str(Path(__file__).with_name('skillq_worker.py')),str(self.executable),str(self.config)]
        else:
            if value is not None and (not isinstance(value,str) or not value or len(value)>200 or value.startswith('-') or '\x00' in value):
                raise RegistryError('invalid Skillq value')
            command=[sys.executable,str(self.executable),operation]
            if value is not None:command.append(value)
            if operation=='search':command+=['--json','--limit','30']
        try:
            r=subprocess.run(command,env=env,capture_output=True,text=True,timeout=30)
            if r.returncode or len(r.stdout)>2_000_000:raise RegistryError('native Skillq operation failed; diagnostics suppressed')
            return r.stdout
        except (OSError,subprocess.SubprocessError):
            raise RegistryError('native Skillq operation unavailable') from None

    def metadata(self):
        import json
        return import_metadata(json.loads(self._run('metadata')))

    def search(self,query):
        import json
        return import_metadata([{'id':e['id'],'availability':'available'} for e in json.loads(self._run('search',query))])

    def read(self,ident):
        import re
        if not isinstance(ident,str) or not re.fullmatch(r'[A-Za-z0-9_./-]{1,200}',ident) or '..' in ident.split('/'):
            raise RegistryError('invalid qualified Skillq ID')
        raw=self._run('read',ident)
        header,separator,body=raw.partition('\n\n')
        if not separator or not header.startswith('Skill file: ') or '\nResolve relative resources from: ' not in header:
            raise RegistryError('native Skillq read format changed')
        import hashlib
        return {'id':ident,'body':body,'source':'live-skillq-native','skillFile':header.splitlines()[0][12:],
                'sha256':hashlib.sha256(body.encode()).hexdigest(),'cached':False}
