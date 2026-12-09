"""Reviewed skill promotion and crash-recoverable rollback.

The registry checks exact bytes, resource trees, and paired reported scores.
It never runs a model or treats external evidence as independently verified.
Only an explicitly reviewed, existing, standalone skill document is changed.
"""
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile

from .core import RegistryError, canonical
from .importers import checked_path
from .learning import (_workspace, _new_cache_path, _read, _split,
                       _without_description, MAX_REPORT)
from .managed import local_path
from .skill_package import _collect, _load, _sha, MAX_SKILL
from .skills import skillq as engine


def _sha_format(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _pinned_json(path, expected):
    raw = _read(path, MAX_REPORT)
    if not _sha_format(expected) or _sha(raw) != expected:
        raise RegistryError('review exact artifact digest first')
    doc = json.loads(raw)
    if not isinstance(doc, dict):
        raise RegistryError('JSON object required')
    return doc


def _write_new(path, data):
    with open(path, 'xb', opener=lambda p, f: os.open(p, f, 0o600)) as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _target(path):
    root = checked_path(path)
    if (not root.is_absolute() or root.resolve(strict=True) != root or
            not root.is_dir() or root.stat().st_uid != os.getuid()):
        raise RegistryError('real user-owned standalone skill directory required')
    if any(part.casefold() in ('.cache', '.system', 'node_modules', 'plugins',
                               '.skillopt-sleep', '.trash') for part in root.parts):
        raise RegistryError('managed plugin/system/cache skills cannot be promoted')
    file = root / 'SKILL.md'
    info = file.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        raise RegistryError('user-owned unlinked ordinary skill file required')
    return root


def _evaluate(doc, baseline, candidate, evidence, optimizer):
    required = {'schemaVersion', 'metric', 'datasetSha256', 'baselineSha256',
                'candidateSha256', 'evidenceSha256', 'tasks'}
    if (set(doc) != required or doc['schemaVersion'] != 1 or
            doc['metric'] != ('routing' if optimizer == 'reach' else 'execution') or
            not _sha_format(doc['datasetSha256']) or doc['baselineSha256'] != baseline or
            doc['candidateSha256'] != candidate or not evidence or
            sorted(doc['evidenceSha256']) != sorted(evidence) or
            not all(_sha_format(d) for d in evidence)):
        raise RegistryError('paired reviewed evidence for these exact skill versions required')
    tasks = doc['tasks']
    if not isinstance(tasks, list) or not 2 <= len(tasks) <= 10000:
        raise RegistryError('at least two paired held-out task scores required')
    seen, before, after = set(), [], []
    for row in tasks:
        if (not isinstance(row, dict) or set(row) != {'id', 'baseline', 'candidate'} or
                not isinstance(row['id'], str) or not row['id'] or len(row['id']) > 200 or
                row['id'] in seen):
            raise RegistryError('unique paired held-out task IDs required')
        seen.add(row['id'])
        a, b = row['baseline'], row['candidate']
        if any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1
               for v in (a, b)):
            raise RegistryError('normalized finite scores in [0,1] required')
        if b < a:
            raise RegistryError('held-out task regression; promotion blocked')
        before.append(a)
        after.append(b)
    a, b = math.fsum(before) / len(before), math.fsum(after) / len(after)
    if b <= a:
        raise RegistryError('strict held-out improvement required')
    return {'metric': doc['metric'], 'tasks': len(tasks), 'baseline': a, 'candidate': b,
            'delta': b-a, 'datasetSha256': doc['datasetSha256'],
            'evidenceExternallyReviewed': True, 'independentlyVerified': False}


def _plan(workspace, workspace_sha, proposal, proposal_sha, evaluation, evaluation_sha):
    workspace, ws = _workspace(workspace, workspace_sha)
    proposal = local_path(proposal)
    if '.cache' not in proposal.parent.parts:
        raise RegistryError('proposal must be private review data')
    report = _pinned_json(proposal / 'proposal.json', proposal_sha)
    optimizer = report['engine']
    if (report['schemaVersion'] != 1 or report['workspaceSha256'] != workspace_sha or
            report['target'] != ws['target'] or optimizer not in ('reach', 'skillopt', 'skillopt-sleep')):
        raise RegistryError('proposal does not belong to reviewed workspace')
    _, candidate, files = _load(proposal / 'candidate.zip', report['candidatePackageSha256'])
    original = ws['records'][0]['manifest']
    if (candidate['folder'] != original['folder'] or candidate['skillName'] != original['skillName'] or
            {k: v for k, v in original['files'].items() if k != 'SKILL.md'} !=
            {k: v for k, v in candidate['files'].items() if k != 'SKILL.md'}):
        raise RegistryError('optimizer cannot change identity or resources')
    old, new = original['files']['SKILL.md'], candidate['files']['SKILL.md']
    if (old['sha256'] != report['baselineSha256'] or new['sha256'] != report['candidateSha256'] or
            old['sha256'] == new['sha256'] or old['mode'] != new['mode']):
        raise RegistryError('proposal version or mode mismatch')
    baseline_data = _read(workspace / 'baseline' / 'skills' / ws['target'] / 'SKILL.md', MAX_SKILL)
    candidate_data = files['SKILL.md'][0]
    h1, b1 = _split(baseline_data.decode('utf-8'))
    h2, b2 = _split(candidate_data.decode('utf-8'))
    if not b2.strip():
        raise RegistryError('empty skill candidate')
    if optimizer == 'reach':
        if b1 != b2 or _without_description(h1) != _without_description(h2):
            raise RegistryError('Reach may change only the skill description')
    elif h1 != h2:
        raise RegistryError('body optimizer may not change skill metadata')
    target = _target(ws['records'][0]['source'])
    if _collect(target)[0] != original:
        raise RegistryError('live baseline or resources changed since preparation')
    scores = _pinned_json(evaluation, evaluation_sha)
    gate = _evaluate(scores, old['sha256'], new['sha256'], report['evidenceSha256'], optimizer)
    return {'schemaVersion': 1, 'workspace': str(workspace), 'workspaceSha256': workspace_sha,
            'proposal': str(proposal), 'proposalSha256': proposal_sha,
            'evaluation': str(Path(evaluation).expanduser().resolve()), 'evaluationSha256': evaluation_sha,
            'target': str(target), 'engine': optimizer, 'before': original, 'after': candidate,
            'gate': gate, 'approvalGranted': False}, baseline_data, candidate_data


def promotion_plan(workspace, workspace_sha, proposal, proposal_sha, evaluation, evaluation_sha, out):
    out = local_path(out)
    if '.cache' not in out.parent.parts or not out.parent.is_dir():
        raise RegistryError('write promotion plan in private review cache')
    plan, _, _ = _plan(workspace, workspace_sha, proposal, proposal_sha, evaluation, evaluation_sha)
    data = canonical(plan).encode()
    _write_new(out, data)
    return {'plan': str(out), 'sha256': _sha(data), 'gate': plan['gate'],
            'target': plan['target'], 'liveSkillEdits': False}


def _replace(target, before, after, data):
    """Serialize with the Skillq watcher; detect non-cooperating edits before replace."""
    target = _target(target)
    if _collect(target)[0] != before:
        raise RegistryError('live skill changed; recovery data preserved')
    fd, temporary = tempfile.mkstemp(prefix='.capreg-learn-', dir=target)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            os.fchmod(stream.fileno(), after['files']['SKILL.md']['mode'])
            stream.flush()
            os.fsync(stream.fileno())
        # Temporary file is inside the skill directory and therefore would
        # appear in _collect. Check the original file and all prior resources
        # using a complete inventory minus just our exact temporary file.
        current, _ = _collect(target)
        current['files'].pop(Path(temporary).name, None)
        if current != before or _target(target) != target:
            raise RegistryError('concurrent skill edit; recovery data preserved')
        os.replace(temporary, target / 'SKILL.md')
        _fsync_dir(target)
        if _collect(target)[0] != after:
            raise RegistryError('post-write verification failed; inspect durable receipt')
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def promote(plan_path, expected, receipt_dir):
    plan = _pinned_json(plan_path, expected)
    receipt_dir = _new_cache_path(receipt_dir)
    with engine.state_lock():
        recomputed, before, after = _plan(plan['workspace'], plan['workspaceSha256'],
            plan['proposal'], plan['proposalSha256'], plan['evaluation'], plan['evaluationSha256'])
        if recomputed != plan:
            raise RegistryError('promotion plan changed or stale')
        target = _target(plan['target'])
        if receipt_dir.is_relative_to(target):
            raise RegistryError('recovery data must remain outside the live skill')
        receipt_dir.mkdir(mode=0o700)
        # Persist the exact backup and immutable intent before changing any live byte.
        _write_new(receipt_dir / 'before.md', before)
        _write_new(receipt_dir / 'after.md', after)
        receipt = {'schemaVersion': 1, 'planSha256': expected, 'target': str(target),
                   'before': plan['before'], 'after': plan['after'], 'gate': plan['gate'],
                   'approvalGranted': False}
        raw = canonical(receipt).encode()
        _write_new(receipt_dir / 'receipt.json', raw)
        _fsync_dir(receipt_dir)
        _fsync_dir(receipt_dir.parent)
        _replace(target, plan['before'], plan['after'], after)
    return {'receipt': str(receipt_dir), 'receiptSha256': _sha(raw), 'promoted': True,
            'target': str(target), 'machineApprovalsChanged': False,
            'existingArtifactApprovalsMayBeStale': True}


def rollback(receipt_dir, expected):
    receipt_dir = local_path(receipt_dir)
    if '.cache' not in receipt_dir.parent.parts:
        raise RegistryError('review receipt must remain in private cache')
    receipt = _pinned_json(receipt_dir / 'receipt.json', expected)
    if receipt.get('schemaVersion') != 1:
        raise RegistryError('invalid promotion receipt')
    before = _read(receipt_dir / 'before.md', MAX_SKILL)
    after = _read(receipt_dir / 'after.md', MAX_SKILL)
    if (_sha(before) != receipt['before']['files']['SKILL.md']['sha256'] or
            _sha(after) != receipt['after']['files']['SKILL.md']['sha256']):
        raise RegistryError('recovery artifact changed')
    with engine.state_lock():
        target = _target(receipt['target'])
        current = _collect(target)[0]
        if current == receipt['before']:
            return {'rolledBack': True, 'changed': False, 'machineApprovalsChanged': False}
        if current != receipt['after']:
            raise RegistryError('live skill changed after promotion; refusing to overwrite')
        _replace(target, receipt['after'], receipt['before'], before)
    return {'rolledBack': True, 'changed': True, 'machineApprovalsChanged': False}

def reach_evaluation(proposal, proposal_sha, baseline_report, candidate_report, out):
    """Normalize paired Reach query hits into a reviewable gate input.

    This validates reported pairing and scores, not the evaluator's truthfulness
    or a cryptographic binding from Reach's corpus digest to our full package.
    The operator must independently review those before approving promotion.
    """
    from .learning import compare_reach
    proposal = local_path(proposal)
    report = _pinned_json(proposal / 'proposal.json', proposal_sha)
    if report.get('engine') != 'reach':
        raise RegistryError('Reach evaluation requires a description-only proposal')
    comparison = compare_reach(baseline_report, candidate_report)
    hashes = [comparison['baselineReportSha256'], comparison['candidateReportSha256']]
    if sorted(report['evidenceSha256']) != sorted(hashes):
        raise RegistryError('proposal must pin both exact Reach reports')
    for metric, values in comparison['metrics'].items():
        if (values['candidate'] > values['baseline'] if metric == 'redundancy'
                else values['candidate'] < values['baseline']):
            raise RegistryError('reported routing metric regressed')
    baseline = _pinned_json(baseline_report, hashes[0])
    candidate = _pinned_json(candidate_report, hashes[1])
    def observations(doc):
        rows = {}
        for row in doc['queries']:
            hits, probes = row['hits'], row['probes']
            if (type(hits) is not int or type(probes) is not int or
                    not 0 <= hits <= probes or probes <= 0 or row['query_id'] in rows):
                raise RegistryError('invalid paired Reach query observations')
            rows[row['query_id']] = (row['text'], row['expected_skill'], probes, hits)
        return rows
    before, after = observations(baseline), observations(candidate)
    if before.keys() != after.keys() or any(before[k][:3] != after[k][:3] for k in before):
        raise RegistryError('Reach query observations not paired')
    # Full SHA-256 over the paired observed query identities, expectations and
    # text hashes. Reach itself exposes a shorter query digest; do not pretend
    # this is the SHA of the original labeled dataset file.
    dataset = [{'id': k, 'textSha256': _sha(before[k][0].encode()),
                'expected': before[k][1], 'probes': before[k][2]} for k in sorted(before)]
    doc = {'schemaVersion': 1, 'metric': 'routing',
           'datasetSha256': _sha(canonical(dataset).encode()),
           'baselineSha256': report['baselineSha256'],
           'candidateSha256': report['candidateSha256'], 'evidenceSha256': hashes,
           'tasks': [{'id': k, 'baseline': before[k][3] / before[k][2],
                      'candidate': after[k][3] / after[k][2]} for k in sorted(before)]}
    gate = _evaluate(doc, doc['baselineSha256'], doc['candidateSha256'], hashes, 'reach')
    out = local_path(out)
    if '.cache' not in out.parent.parts or not out.parent.is_dir():
        raise RegistryError('write evaluation in private review cache')
    raw = canonical(doc).encode()
    _write_new(out, raw)
    return {'evaluation': str(out), 'sha256': _sha(raw), 'gate': gate,
            'reviewRequired': True, 'activationGranted': False}
