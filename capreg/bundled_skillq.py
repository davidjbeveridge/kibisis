"""Read-only bridge to the bundled Skillq source; no installer or native writes."""
import hashlib
import json
from pathlib import Path
import re

from .core import RegistryError
from .importers import checked_path
from .skills import skillq as engine

_SOURCE = Path(engine.__file__).resolve()
_MAX_BODY = 2_000_000


def _local_path(value, directory=False):
    if not isinstance(value, str) or not value:
        raise RegistryError('explicit local Skillq path required')
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise RegistryError('Skillq paths must be absolute')
    try:
        path = checked_path(path).resolve(strict=True)
        if not (path.is_dir() if directory else path.is_file()):
            raise RegistryError('Skillq local path has wrong type')
        return path
    except (OSError, ValueError):
        raise RegistryError('Skillq local path unavailable or outside scope') from None


def _source_hash():
    return hashlib.sha256(_SOURCE.read_bytes()).hexdigest()


def bundled_contract(config, cwd=None):
    """Generate a reviewable machine-local contract; does not write or approve."""
    config = _local_path(config)
    cwd = _local_path(cwd or str(Path.home()), directory=True)
    return {'schemaVersion': 1, 'adapter': 'skillq-bundled',
            'sha256': _source_hash(), 'config': str(config), 'cwd': str(cwd)}


class BundledSkillqAdapter:
    """Reuse the actual catalog and ranker, not a second skill inventory.

    The contract is explicit and local, and pins the bundled code revision.
    It authorizes neither installation nor native configuration changes.
    Project scope is fixed by the reviewed cwd (home means global-only).
    """
    def __init__(self, contract):
        if (not isinstance(contract, dict) or
                set(contract) != {'schemaVersion', 'adapter', 'sha256', 'config', 'cwd'} or
                contract['schemaVersion'] != 1 or contract['adapter'] != 'skillq-bundled' or
                not isinstance(contract['sha256'], str) or
                not re.fullmatch(r'[a-f0-9]{64}', contract['sha256'])):
            raise RegistryError('invalid bundled Skillq contract')
        self.contract = dict(contract)
        self.config = _local_path(contract['config'])
        self.cwd = _local_path(contract['cwd'], directory=True)
        self._check_pin()

    def _check_pin(self):
        if _source_hash() != self.contract['sha256']:
            raise RegistryError('bundled Skillq changed; review a new contract')

    def _catalog(self):
        self._check_pin()
        try:
            if _local_path(str(self.config)) != self.config:
                raise RegistryError('Skillq config target changed')
            if _local_path(str(self.cwd), directory=True) != self.cwd:
                raise RegistryError('Skillq scope target changed')
            config = json.loads(self.config.read_text(encoding='utf-8'))
            if not isinstance(config, dict) or not isinstance(config.get('roots'), list):
                raise RegistryError('invalid local Skillq configuration')
            entries, errors = engine.catalog(config, cwd=self.cwd)
            if errors:
                raise RegistryError('Skillq catalog has unreadable or malformed entries')
            return entries
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            raise RegistryError('bundled Skillq catalog unavailable; details suppressed') from None

    @staticmethod
    def _metadata(entries):
        from .skillq import import_metadata
        return import_metadata([{'id': e['id'], 'availability': 'available'} for e in entries])

    def descriptions(self, allowed_ids):
        """Return metadata only for exact locators already exposed by the caller."""
        return {entry['id']: (entry['name'], entry['description'])
                for entry in self._catalog() if entry['id'] in allowed_ids}

    def metadata(self):
        return self._metadata(self._catalog())

    def search(self, query):
        if not isinstance(query, str) or not query.strip() or len(query) > 200 or '\x00' in query:
            raise RegistryError('invalid Skillq query')
        return self._metadata(engine.ranked(self._catalog(), query)[:30])

    def read(self, ident):
        if (not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_./-]{1,200}', ident)
                or '..' in ident.split('/')):
            raise RegistryError('invalid qualified Skillq ID')
        # Require the exact registry locator, not fuzzy names or arbitrary paths.
        matches = [entry for entry in self._catalog() if entry['id'] == ident]
        if len(matches) != 1:
            raise RegistryError('Skillq ID not uniquely present in reviewed scope')
        entry = matches[0]
        try:
            path = Path(entry['path'])
            with path.open('rb') as stream:
                raw = stream.read(_MAX_BODY + 1)
            if len(raw) > _MAX_BODY:
                raise RegistryError('Skillq body exceeds output limit')
            # Catalog uses universal newline text, so reproduce that normalization.
            body = raw.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
            digest = hashlib.sha256(body.encode()).hexdigest()
            if digest != entry['sha256']:
                raise RegistryError('Skillq body changed during read; retry discovery')
            return {'id': ident, 'body': body, 'source': 'bundled-skillq',
                    'skillFile': str(path), 'sha256': digest, 'cached': False}
        except (OSError, UnicodeError):
            raise RegistryError('Skillq body unavailable; details suppressed') from None
