"""Dispatch a source workflow and retain its exact native GitHub run identity."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tomllib

API_VERSION = '2026-03-10'


def api(repository, endpoint, payload=None):
    args = ['gh', 'api', '-H', f'X-GitHub-Api-Version: {API_VERSION}',
            f'repos/{repository}/{endpoint}']
    if payload is not None:
        args += ['--method', 'POST', '--input', '-']
    try:
        response = subprocess.check_output(args, input=json.dumps(payload, allow_nan=False) if payload is not None else None,
                                           text=True, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as error:
        if error.stderr:
            print(error.stderr.rstrip(), file=sys.stderr)
        raise
    return json.loads(response)


def dispatch(repository, workflow, ref, inputs, allowed_repositories, previous=None):
    if repository not in allowed_repositories:
        raise ValueError('Select a configured K2 Unlocked repository')
    if not re.fullmatch(r'[A-Za-z0-9_-]+\.ya?ml', workflow):
        raise ValueError('Use a workflow filename')
    if ref not in {'main', 'develop'}:
        raise ValueError('Select main or develop as the source workflow branch')
    if not isinstance(inputs, dict) or not all(isinstance(key, str) for key in inputs):
        raise ValueError('Workflow inputs must be a JSON object')
    request = {'schema_version': 1, 'repository': repository, 'workflow': workflow,
               'ref': ref, 'inputs': inputs}
    if previous is None:
        result = api(repository, f'actions/workflows/{workflow}/dispatches', {'ref': ref, 'inputs': inputs})
        run_id = result.get('workflow_run_id')
        if type(run_id) is not int or run_id < 1:
            raise ValueError('GitHub did not return a run ID; inspect the dispatch before retrying')
    else:
        if not isinstance(previous, dict) or any(previous.get(key) != value for key, value in request.items()):
            raise ValueError('Dispatch receipt does not match the requested workflow inputs')
        run_id = previous.get('run_id')
        if type(run_id) is not int or run_id < 1:
            raise ValueError('Invalid existing workflow run ID')
        request = dict(previous)
    return {**request, 'run_id': run_id,
            'url': f'https://github.com/{repository}/actions/runs/{run_id}'}


def observe(receipt, *, run=None):
    repository, workflow, ref, run_id = (receipt[key] for key in ('repository', 'workflow', 'ref', 'run_id'))
    if run is None:
        # The dispatch response can precede visibility of its exact run in the API.
        # Retry only the read of the accepted handle, never the dispatch POST.
        delays = (1, 2, 4, 8, 16)
        for attempt in range(len(delays) + 1):
            try:
                run = api(repository, f'actions/runs/{run_id}')
                break
            except subprocess.CalledProcessError as error:
                if 'HTTP 404' not in (error.stderr or '') or attempt == len(delays):
                    raise
                time.sleep(delays[attempt])
    if (run['event'] != 'workflow_dispatch' or run['head_branch'] != ref
            or run['head_repository']['full_name'] != repository
            or run['path'] != f'.github/workflows/{workflow}'
            or not re.fullmatch(r'[0-9a-f]{40}', run['head_sha'])
            or receipt.get('workflow_commit', run['head_sha']) != run['head_sha']):
        raise ValueError('Workflow run differs from the requested source workflow')
    return {**receipt, 'workflow_commit': run['head_sha']}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', required=True)
    parser.add_argument('--workflow', required=True)
    parser.add_argument('--ref', required=True)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--existing-receipt', type=Path)
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    projects = tomllib.loads((root / 'config/projects.toml').read_text())['projects']
    allowed = {project['repository'] for project in projects.values()} | {
        'carmanspb/k2-unlocked', 'carmanspb/k2-unlocked-platform', 'carmanspb/k2-unlocked-package-feed'}
    receipt = dispatch(args.repository, args.workflow, args.ref,
                       json.loads(args.inputs.read_text()), allowed,
                       json.loads(args.existing_receipt.read_text()) if args.existing_receipt else None)
    with args.receipt.open('x') as output:
        json.dump(receipt, output, indent=2, sort_keys=True)
        output.write('\n')
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        output.write(f"run-id={receipt['run_id']}\nurl={receipt['url']}\n")
    # Preserve the accepted native run ID before observing remote execution.
    receipt = observe(receipt)
    args.receipt.write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n')


if __name__ == '__main__':
    main()
