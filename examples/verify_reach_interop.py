"""Exercise the pinned upstream Reach keyword driver with synthetic skills only."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from capreg.learning import prepare, compare_reach, propose
from capreg.learning_queue import tick, status


def main():
    reach = shutil.which('reach')
    if not reach:
        raise RuntimeError('install the pinned Reach CLI separately')
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        cache = root / '.cache'
        cache.mkdir()
        live = root / 'pdf-tables'
        rival = root / 'markdown-editor'
        live.mkdir()
        rival.mkdir()
        original = '---\nname: pdf-tables\ndescription: Extract tabular data from PDF invoices.\n---\nRead the document and extract rows.\n'
        (live / 'SKILL.md').write_text(original)
        (rival / 'SKILL.md').write_text(
            '---\nname: markdown-editor\ndescription: Revise prose and headings in Markdown documents.\n---\nEdit Markdown prose.\n')
        workspace = cache / 'learning'
        info = prepare(live, [rival], workspace)
        queries = workspace / 'queries.json'
        queries.write_text(json.dumps({'catalog_id': 'all', 'queries': [
            {'query_id': 'one', 'text': 'Extract rows from a PDF invoice', 'expected_skill': 'pdf-tables'},
            {'query_id': 'two', 'text': 'Revise headings and prose', 'expected_skill': 'markdown-editor'}]}))
        candidate = workspace / 'candidate/skills/pdf-tables/SKILL.md'
        candidate.write_text(original.replace('Extract tabular data from PDF invoices.',
                                             'Extract invoice rows and tabular data from PDF documents.'))
        home = root / 'isolated-home'
        home.mkdir()
        env = {'PATH': os.environ['PATH'], 'HOME': str(home),
               'LANG': 'C.UTF-8', 'XDG_CACHE_HOME': str(home / '.cache')}
        for arm in ('baseline', 'candidate'):
            corpus = workspace / arm / 'skills'
            subprocess.run([reach, 'lint', str(corpus)], cwd=root, env=env, check=True, timeout=60)
            subprocess.run([reach, 'eval', '--skills', str(corpus), '--queries', str(queries),
                            '--catalog', 'all', '--mode', 'all', '--agent', 'keyword',
                            '--attempts', '1', '--yes', '--out', str(workspace / f'{arm}.jsonl')],
                           cwd=root, env=env, check=True, timeout=120)
        reports = [workspace / f'{arm}.jsonl.artifact.json' for arm in ('baseline', 'candidate')]
        result = compare_reach(*reports)
        assert result['metrics']['top1_accuracy']['baseline'] >= 0
        proposal = propose(workspace, info['workspaceSha256'], 'reach', candidate,
                           hashlib.sha256(candidate.read_bytes()).hexdigest(),
                           workspace / 'proposals/fixture', reports)
        assert proposal['evaluationVerified'] is False
        assert (live / 'SKILL.md').read_text() == original
        assert len(proposal['evidenceSha256']) == 2
        # Exercise actual queue execution with the pinned offline Reach CLI.
        state = cache / 'queue'
        state.mkdir(mode=0o700)
        schedule = root / 'schedule.json'
        executable = Path(reach).resolve()
        schedule.write_text(json.dumps({'schemaVersion':1,'jobs':[{
            'id':'pdf', 'engine':'reach','skill':str(live),'rivals':[str(rival)],
            'intervalSeconds':3600,'offlineReach':{
                'executable':str(executable),'executableSha256':hashlib.sha256(executable.read_bytes()).hexdigest(),
                'queries':str(queries),'queriesSha256':hashlib.sha256(queries.read_bytes()).hexdigest()}}]}))
        result = tick(schedule, hashlib.sha256(schedule.read_bytes()).hexdigest(), state)
        assert result['started'][0]['status'] == 'queued', status(state)
        offline = status(state)['jobs']['pdf']['offlineBaseline']
        assert offline['modelCallsRequested'] == 0
        print('Pinned Reach keyword CLI, artifact comparison, import and scheduled baseline passed.')


if __name__ == '__main__':
    main()
