"""Opt-in file interoperability with Skill Reach and SkillOpt.

External engines run independently, with operator-selected sandbox, budget and
credentials. This module never launches a model, reads transcripts, applies
an optimizer's instructions, or changes the active skill library.
"""
import json
import math
import os
from pathlib import Path
import re
import shutil

from .core import RegistryError, canonical
from .importers import checked_path
from .managed import local_path
from .skill_package import (export_package, stage_package, _collect, _read_regular,
                            _sha, MAX_SKILL)
from .skills.skillq import metadata

MAX_SKILLS = 32
MAX_REPORT = 16 * 1024 * 1024


def _new_cache_path(path):
    path = local_path(path)
    if '.cache' not in path.parent.parts or path.exists() or not path.parent.is_dir():
        raise RegistryError('new review destination in an existing private .cache required')
    return path


def _write(path, data):
    with open(path, 'xb', opener=lambda p, f: os.open(p, f, 0o600)) as stream:
        stream.write(data)


def _json_write(path, doc):
    _write(path, canonical(doc).encode())
    return _sha(path.read_bytes())


def _read(path, bound):
    data, _ = _read_regular(checked_path(path), bound)
    return data


def _split(text):
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != '---':
        raise RegistryError('full Agent Skill frontmatter required')
    for i in range(1, len(lines)):
        if lines[i].strip() == '---' and lines[i].startswith('---'):
            return ''.join(lines[:i + 1]), ''.join(lines[i + 1:])
    raise RegistryError('unterminated skill frontmatter')


def _without_description(header):
    # A conservative text splice, not a YAML reserializer. Keep every other
    # top-level field and its exact bytes, and reject ambiguous description keys.
    lines = header.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if re.match(r'^description\s*:', line)]
    if len(starts) != 1:
        raise RegistryError('one ordinary top-level description key required')
    i = starts[0]
    end = i + 1
    while end < len(lines) - 1 and lines[end].startswith((' ', '\t')):
        end += 1
    return ''.join(lines[:i]), ''.join(lines[end:])


def _standard_skill(manifest):
    name = manifest['skillName']
    if (name != manifest['folder'] or len(name) > 64 or
            not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name)):
        raise RegistryError('repair skill name/folder mismatch before external evaluation')
    return name


def prepare(source, rivals, out):
    out = _new_cache_path(out)
    sources = [Path(checked_path(path)).expanduser() for path in [source, *rivals]]
    if not 1 <= len(sources) <= MAX_SKILLS:
        raise RegistryError('select at most 32 explicit skills for this learning workspace')
    if any(out.is_relative_to(path.resolve()) for path in sources):
        raise RegistryError('workspace cannot be inside a live skill')
    out.mkdir(mode=0o700)
    try:
        baseline = out / 'baseline' / 'skills'
        baseline.mkdir(parents=True, mode=0o700)
        (out / 'proposals').mkdir(mode=0o700)
        records = []
        for index, source_path in enumerate(sources):
            archive = out / f'baseline-{index}.zip'
            result = export_package(source_path, archive)
            manifest = result['manifest']
            name = _standard_skill(manifest)
            target = baseline / name
            if target.exists():
                raise RegistryError('duplicate skill name in selected evaluation corpus')
            stage = out / f'stage-{index}'
            stage_package(archive, result['sha256'], stage)
            (stage / name).rename(target)
            stage.rmdir()
            records.append({'source': str(source_path.resolve()), 'name': name,
                            'archiveSha256': result['sha256'], 'manifest': manifest})
        shutil.copytree(out / 'baseline', out / 'candidate')
        target = records[0]['name']
        original = (baseline / target / 'SKILL.md').read_bytes().decode('utf-8')
        _, body = _split(original)
        _write(out / 'seed.md', body.encode())
        doc = {'schemaVersion': 1, 'target': target, 'records': records,
               'modelCalls': 0, 'liveSkillEdits': False}
        sha = _json_write(out / 'workspace.json', doc)
    except BaseException:
        shutil.rmtree(out)
        raise
    return {'workspace': str(out), 'workspaceSha256': sha, 'target': target,
            'skills': len(records), 'skilloptSeed': str(out / 'seed.md'),
            'reachBaseline': str(out / 'baseline' / 'skills'),
            'reachCandidate': str(out / 'candidate' / 'skills'),
            'modelCalls': 0, 'liveSkillEdits': False}


def _workspace(path, expected):
    path = local_path(path)
    if '.cache' not in path.parent.parts:
        raise RegistryError('learning workspace must remain in ignored review cache')
    raw = _read(path / 'workspace.json', MAX_REPORT)
    if _sha(raw) != expected:
        raise RegistryError('review exact workspace manifest first')
    doc = json.loads(raw)
    if (doc.get('schemaVersion') != 1 or not isinstance(doc.get('records'), list) or
            not 1 <= len(doc['records']) <= MAX_SKILLS):
        raise RegistryError('invalid learning workspace')
    names = []
    for row in doc['records']:
        name = _standard_skill(row['manifest'])
        if row['name'] != name or name in names:
            raise RegistryError('workspace name mismatch')
        names.append(name)
        folder = path / 'baseline' / 'skills' / name
        if folder.is_symlink() or folder.resolve() != folder:
            raise RegistryError('baseline skill link refused')
        if _collect(folder)[0] != row['manifest']:
            raise RegistryError('baseline changed after workspace preparation')
    if names[0] != doc['target'] or set(p.name for p in (path / 'baseline' / 'skills').iterdir()) != set(names):
        raise RegistryError('baseline catalog changed')
    return path, doc


def propose(workspace, workspace_sha, engine, artifact, artifact_sha, out, evidence=()):
    """Import one external candidate into a portable, review-only proposal."""
    workspace, doc = _workspace(workspace, workspace_sha)
    out = _new_cache_path(out)
    if any(out.is_relative_to(workspace / arm) for arm in ('baseline', 'candidate')):
        raise RegistryError('proposal must not overwrite an evaluation arm')
    data = _read(artifact, MAX_SKILL)
    if _sha(data) != artifact_sha:
        raise RegistryError('candidate bytes differ from reviewed external artifact')
    raw = data.decode('utf-8')
    target = doc['target']
    source = workspace / 'baseline' / 'skills' / target
    original = (source / 'SKILL.md').read_bytes().decode('utf-8')
    header, body = _split(original)
    if engine == 'skillopt':
        # best_skill.md from a training run seeded with the exported body.
        # Complete Skill.md artifacts are supported only with identical header.
        if raw.lstrip().startswith('---'):
            candidate_header, candidate_body = _split(raw)
            if candidate_header != header:
                raise RegistryError('SkillOpt may not rewrite registry frontmatter')
        else:
            candidate_body = raw
        candidate = header + candidate_body
    elif engine == 'skillopt-sleep':
        candidate_header, candidate_body = _split(raw)
        if candidate_header != header:
            raise RegistryError('Sleep proposal must preserve existing frontmatter; route description edits through Reach')
        candidate = raw
    elif engine == 'reach':
        candidate_header, candidate_body = _split(raw)
        if (_without_description(candidate_header) != _without_description(header)
                or candidate_body != body):
            raise RegistryError('Reach proposal may change only the description')
        candidate = raw
    else:
        raise RegistryError('unsupported external optimizer')
    if candidate == original or not _split(candidate)[1].strip():
        raise RegistryError('unchanged or empty skill candidate')
    meta = metadata(candidate)
    if meta['name'] != target or not 1 <= len(meta['description']) <= 1024:
        raise RegistryError('candidate violates stable identity or description bounds')
    if len(candidate.encode()) > MAX_SKILL:
        raise RegistryError('candidate skill exceeds size bound')
    if len(evidence) > 16:
        raise RegistryError('too many evidence files')
    # Attach only content hashes, not transcript text, raw report contents,
    # executable commands, or credentials. The operator reviews the actual
    # evidence independently; hashes alone do not establish improvement.
    evidence_hashes = [_sha(_read(path, MAX_REPORT)) for path in evidence]
    out.mkdir(mode=0o700)
    try:
        candidate_root = out / target
        shutil.copytree(source, candidate_root)
        (candidate_root / 'SKILL.md').write_bytes(candidate.encode())
        package = export_package(candidate_root, out / 'candidate.zip')
        baseline_files = doc['records'][0]['manifest']['files']
        proposed_files = package['manifest']['files']
        if {k: v for k, v in baseline_files.items() if k != 'SKILL.md'} != {
                k: v for k, v in proposed_files.items() if k != 'SKILL.md'}:
            raise RegistryError('candidate changed non-skill resources')
        report = {'schemaVersion': 1, 'engine': engine, 'target': target,
                  'workspaceSha256': workspace_sha, 'sourceArtifactSha256': artifact_sha,
                  'baselineSha256': baseline_files['SKILL.md']['sha256'],
                  'candidateSha256': proposed_files['SKILL.md']['sha256'],
                  'candidatePackageSha256': package['sha256'], 'evidenceSha256': evidence_hashes,
                  'evaluationVerified': False, 'reviewRequired': True,
                  'liveSkillEdits': False, 'activationGranted': False}
        report_sha = _json_write(out / 'proposal.json', report)
    except BaseException:
        shutil.rmtree(out)
        raise
    return {**report, 'proposalSha256': report_sha, 'proposal': str(out)}


def compare_reach(baseline, candidate):
    """Summarize two compatible Reach artifact JSON reports. No promotion gate."""
    raw = [_read(path, MAX_REPORT) for path in (baseline, candidate)]
    a, b = [json.loads(data) for data in raw]
    if (not isinstance(a, dict) or not isinstance(b, dict) or
            a.get('schema_version') != b.get('schema_version') or not a.get('schema_version')):
        raise RegistryError('matching Reach artifact schema versions required')
    for key in ('catalog_id', 'catalog_mode', 'catalog_size', 'catalog_target'):
        if a.get(key) != b.get(key):
            raise RegistryError('Reach catalog settings differ')
    for key in ('runtime', 'model', 'resolved_model', 'attempts'):
        if a['provenance'].get(key) != b['provenance'].get(key):
            raise RegistryError('Reach runtime/model/attempt settings differ')
    if (not a['digests'].get('queries_digest') or a['digests']['queries_digest'] !=
            b['digests'].get('queries_digest') or
            not a['digests'].get('corpus_digest') or not b['digests'].get('corpus_digest')):
        raise RegistryError('same labeled query set and recorded corpus digests required')
    def query_counts(doc):
        counts = {}
        for row in doc['queries']:
            count = row['probes']
            if (type(count) is not int or count <= 0 or row['query_id'] in counts):
                raise RegistryError('missing or duplicate Reach query observations')
            counts[row['query_id']] = (row['expected_skill'], count, _sha(row['text'].encode()))
        if not counts or doc.get('errors') != 0 or doc['scores']['scored'] <= 0:
            raise RegistryError('complete error-free evaluation reports required')
        return counts
    if query_counts(a) != query_counts(b) or a['scores']['scored'] != b['scores']['scored']:
        raise RegistryError('Reach observations are not paired')
    metrics = {}
    for metric in ('top1_accuracy', 'entrypoint_accuracy', 'trajectory_reachability',
                   'step_efficiency', 'skill_f1', 'redundancy'):
        values = [doc['scores'].get(metric) for doc in (a, b)]
        if values == [None, None]:
            continue
        if any(type(v) not in (float, int) or not math.isfinite(v) or v < 0
               or (metric != 'redundancy' and v > 1) for v in values):
            raise RegistryError('invalid or missing comparable Reach metric')
        metrics[metric] = {'baseline': values[0], 'candidate': values[1],
                           'delta': values[1] - values[0]}
    if 'top1_accuracy' not in metrics or 'trajectory_reachability' not in metrics:
        raise RegistryError('missing required Reach metrics')
    return {'baselineReportSha256': _sha(raw[0]), 'candidateReportSha256': _sha(raw[1]),
            'queriesDigest': a['digests']['queries_digest'], 'metrics': metrics,
            'verifiedByRegistry': False, 'reviewRequired': True, 'activationGranted': False}
