"""Start selected preparations once and poll their exact native workflow handles."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time
import tomllib

from workflow_dispatch import api, dispatch, observe


def requests(plan, projects):
    if plan.get('schema_version') != 1 or type(plan.get('request_id')) is not int or plan['request_id'] < 1:
        raise ValueError('Expected a versioned release request with its native workflow run ID')
    if plan.get('channel') not in {'alpha', 'beta', 'stable'}:
        raise ValueError('Select alpha, beta, or stable')
    if type(plan.get('force_rebuild')) is not bool or type(plan.get('platform')) is not bool:
        raise ValueError('Select explicit Platform and rebuild options')
    selected = plan['components']
    if (not isinstance(selected, list) or not all(isinstance(item, str) for item in selected)
            or len(selected) != len(set(selected)) or not set(selected) <= set(projects)):
        raise ValueError('Select configured components without duplicates')
    major = plan.get('approved_major_version', '')
    if not isinstance(major, str) or (major and not re.fullmatch(r'[1-9][0-9]*\.0\.0', major)):
        raise ValueError('Approve an exact new Platform major version such as 2.0.0')
    if major and not plan['platform']:
        raise ValueError('Select Platform before approving a Platform major version')
    result = []
    for name in sorted(selected):
        inputs = {'channel': plan['channel'], 'force-rebuild': plan['force_rebuild']}
        if name != 'k2-unlocked-platform-services':
            inputs['request_id'] = str(plan['request_id'])
        if 'model' in projects[name]:
            inputs['model'] = projects[name]['model']
        result.append({'repository': projects[name]['repository'], 'workflow': 'prepare-release.yml',
                       'ref': 'main' if plan['channel'] == 'stable' else 'develop', 'inputs': inputs})
    if plan['platform']:
        result.append({'repository': 'carmanspb/k2-unlocked-platform', 'workflow': 'prepare-release.yml',
                       'ref': 'main' if plan['channel'] == 'stable' else 'develop',
                       'inputs': {'channel': plan['channel'], 'approved-major-version': major,
                                  'force-rebuild': plan['force_rebuild']}})
    return result


def start(selected, allowed, destination, previous):
    """Keep a dispatch intent and returned handle before observing remote execution."""
    destination.mkdir(parents=True, exist_ok=False)
    saved_batches = list(previous.rglob('batch-request.json'))
    for path in saved_batches:
        if json.loads(path.read_text()) != selected:
            raise ValueError('The complete preparation selection differs from the original batch')
    if not saved_batches and (any(previous.rglob('*.intent.json')) or any(previous.rglob('*.receipt.json'))):
        raise ValueError('Checkpoint lacks the complete original batch selection; inspect it before resuming')
    (destination / 'batch-request.json').write_text(json.dumps(selected, indent=2, sort_keys=True) + '\n')
    all_receipts = {}
    for request in selected:
        repository = request['repository']
        if repository not in allowed:
            raise ValueError('Select a configured K2 Unlocked repository')
        key = repository
        if 'model' in request['inputs']:
            model = request['inputs']['model']
            if not re.fullmatch(r'[a-z][a-z0-9-]*', model):
                raise ValueError('Invalid model name')
            key += '-' + model
        name = key.split('/')[-1]
        matches = []
        attempted = False
        for path in previous.rglob(f'{name}.*.json'):
            record = json.loads(path.read_text())
            if path.name == f'{name}.intent.json':
                if record != request:
                    raise ValueError(f'Existing dispatch intent differs for {repository}')
                attempted = True
            elif path.name == f'{name}.receipt.json':
                matches.append(record)
        ids = {record.get('run_id') for record in matches}
        if len(ids) > 1:
            raise ValueError(f'Multiple preparation runs recorded for {repository}; reconcile them before resuming')
        if attempted and not matches:
            raise ValueError(f'Dispatch response for {repository} is unknown; inspect its workflow before repeating')
        intent = destination / f'{name}.intent.json'
        intent.write_text(json.dumps(request, indent=2, sort_keys=True) + '\n')
        receipt = dispatch(**request, allowed_repositories=allowed, previous=matches[0] if matches else None)
        saved = destination / f'{name}.receipt.json'
        saved.write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n')
        receipt = observe(receipt)
        saved.write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n')
        all_receipts[key] = receipt
    (destination / 'preparation-receipts.json').write_text(json.dumps(all_receipts, indent=2, sort_keys=True) + '\n')
    return all_receipts


def poll(receipts, *, deadline_seconds, interval_seconds=20, now=time.monotonic, sleep=time.sleep):
    deadline = now() + deadline_seconds
    pending = dict(receipts)
    while pending:
        failures = []
        for repository, receipt in list(pending.items()):
            try:
                run = api(receipt['repository'], f"actions/runs/{receipt['run_id']}")
                observe(receipt, run=run)
            except subprocess.CalledProcessError:
                # A failed observation does not mean the source build stopped.
                continue
            if run['status'] == 'completed':
                if run['conclusion'] != 'success':
                    failures.append(f"Preparation {run['conclusion']}: {receipt['url']}")
                del pending[repository]
        if failures:
            outstanding = [f"Still pending: {item['url']}" for item in pending.values()]
            raise ValueError('\n'.join(failures + outstanding))
        if not pending:
            return True
        remaining = deadline - now()
        if remaining <= 0:
            return False
        sleep(min(interval_seconds, remaining))
    return True


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='mode', required=True)
    begin = commands.add_parser('start')
    begin.add_argument('--plan', type=Path, required=True)
    begin.add_argument('--previous', type=Path, required=True)
    begin.add_argument('--output', type=Path, required=True)
    wait = commands.add_parser('wait')
    wait.add_argument('--receipts', type=Path, required=True)
    wait.add_argument('--seconds', type=int, default=2400)
    args = parser.parse_args()
    if args.mode == 'start':
        root = Path(__file__).resolve().parents[1]
        projects = tomllib.loads((root / 'config/projects.toml').read_text())['projects']
        plan = json.loads(args.plan.read_text())
        selected = requests(plan, projects)
        allowed = {project['repository'] for project in projects.values()} | {'carmanspb/k2-unlocked-platform'}
        start(selected, allowed, args.output, args.previous)
    else:
        ready = poll(json.loads(args.receipts.read_text()), deadline_seconds=args.seconds)
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write(f'ready={str(ready).lower()}\n')
