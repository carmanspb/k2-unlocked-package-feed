"""Resolve and verify the selected release source independently of the workflow."""

import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import zipfile


class PromotionUnavailable(ValueError):
    """No develop promotion proof exists for this historical commit."""


def api(repository, endpoint):
    return json.loads(subprocess.check_output(
        ['gh', 'api', f'repos/{repository}/{endpoint}'], text=True))


def require_ancestor(repository, older, newer, request):
    comparison = request(repository, f'compare/{older}...{newer}')
    if comparison['status'] not in {'ahead', 'identical'}:
        raise ValueError('Release source must remain reachable from the current branch')


def promotion_source(repository, workflow, request):
    main = request(repository, 'git/ref/heads/main')['object']['sha']
    develop = request(repository, 'git/ref/heads/develop')['object']['sha']
    commit = request(repository, f'commits/{workflow}')
    pulls = request(repository, f'commits/{workflow}/pulls?per_page=100')
    declared = [pr for pr in pulls if (pr.get('merged_at') and pr.get('merge_commit_sha') == workflow
                and pr['base']['ref'] == 'main' and pr['head']['ref'] == 'develop')]
    if not declared:
        if workflow == main == develop:
            return workflow
        raise PromotionUnavailable('Stable source requires a verified develop-to-main promotion')
    parents = commit['parents']
    if len(parents) != 2:
        raise ValueError('Stable releases require a two-parent promotion merge')
    source = parents[1]['sha']
    promotions = [pr for pr in declared if (
        pr['base']['repo']['full_name'] == repository
        and (pr['head'].get('repo') or {}).get('full_name') == repository
        and pr['head']['sha'] == source)]
    if len(promotions) != 1:
        raise ValueError('Stable source requires one merged same-repository develop-to-main PR')
    promoted = request(repository, f'commits/{source}')
    if commit['commit']['tree']['sha'] != promoted['commit']['tree']['sha']:
        raise ValueError('Promotion merge must preserve the complete develop tree')
    require_ancestor(repository, workflow, main, request)
    require_ancestor(repository, source, develop, request)
    return source


def resolve_legacy(repository, workflow, channel, ref, request=api):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        raise ValueError('Invalid repository')
    if not re.fullmatch(r'[0-9a-f]{40}', workflow):
        raise ValueError('Workflow source must be a full commit SHA')
    if channel not in {'stable', 'alpha', 'beta'}:
        raise ValueError('Select stable, alpha, or beta')
    branch = 'main' if channel == 'stable' else 'develop'
    if ref != f'refs/heads/{branch}':
        raise ValueError(f'{channel} releases must execute on {branch}')
    source = promotion_source(repository, workflow, request) if channel == 'stable' else workflow
    return {'source-sha': source, 'workflow-sha': workflow}


def branch_head(repository, branch, request):
    sha = request(repository, f'git/ref/heads/{branch}')['object']['sha']
    if not re.fullmatch(r'[0-9a-f]{40}', sha):
        raise ValueError('Selected branch must identify an exact commit')
    return sha


def ci_only_parent(repository, commit, request):
    allowed = json.loads(Path(__file__).with_name('ci-only-paths.json').read_text()).get(repository, [])
    record = request(repository, f'commits/{commit}')
    parents = record['parents']
    if len(parents) not in (1, 2) or not allowed:
        raise PromotionUnavailable('Stable source has no approved CI-only promotion path')
    parent = parents[0]['sha']
    pulls = request(repository, f'commits/{commit}/pulls?per_page=100')
    merged = [pr for pr in pulls if (pr.get('merged_at') and pr.get('merge_commit_sha') == commit
              and pr['base']['ref'] == 'main' and pr['base']['repo']['full_name'] == repository
              and re.fullmatch(r'repo/ci-only-[a-z0-9][a-z0-9-]*', pr['head']['ref'])
              and (pr['head'].get('repo') or {}).get('full_name') == repository)]
    if len(merged) != 1:
        raise PromotionUnavailable('CI-only main change must be an exact same-repository merged PR')
    reviewed = request(repository, f"commits/{merged[0]['head']['sha']}")
    if record['commit']['tree']['sha'] != reviewed['commit']['tree']['sha']:
        raise PromotionUnavailable('CI-only main commit must preserve the exact reviewed PR tree')
    comparison = request(repository, f'compare/{parent}...{commit}')
    files = comparison['files']
    if comparison['status'] != 'ahead' or not files or len(files) >= 300:
        raise PromotionUnavailable('Cannot prove the complete CI-only main change')
    for item in files:
        if any(name not in allowed for name in (item['filename'], item.get('previous_filename', item['filename']))):
            raise PromotionUnavailable('Main change includes a path outside the approved CI-only files')
    return parent


def verified_main_promotion(repository, workflow, request=api):
    # Canonical stable release identity stays reachable from develop. Only
    # specifically approved, reviewed CI-only main changes may follow the
    # exact equal-tree develop-to-main promotion.
    if not re.fullmatch(r'[0-9a-f]{40}', workflow):
        raise ValueError('Expected an exact main promotion lookup commit')
    require_ancestor(repository, workflow, branch_head(repository, 'main', request), request)
    cursor = workflow
    for _ in range(32):
        try:
            return cursor, promotion_source(repository, cursor, request)
        except PromotionUnavailable:
            cursor = ci_only_parent(repository, cursor, request)
    raise PromotionUnavailable('Cannot locate a verified promotion beneath CI-only changes')


def main_release_source(repository, workflow, request=api):
    return verified_main_promotion(repository, workflow, request)[1]


def resolve(repository, workflow, channel, ref, request=api, selected=None):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        raise ValueError('Invalid repository')
    if not re.fullmatch(r'[0-9a-f]{40}', workflow):
        raise ValueError('Workflow source must be a full commit SHA')
    if channel not in {'stable', 'alpha', 'beta'}:
        raise ValueError('Select stable, alpha, or beta')
    if ref != 'refs/heads/main':
        raise ValueError('All release preparations must execute on main')
    require_ancestor(repository, workflow, branch_head(repository, 'main', request), request)
    branch = 'main' if channel == 'stable' else 'develop'
    head = workflow if channel == 'stable' else branch_head(repository, branch, request)
    if selected is not None:
        if not re.fullmatch(r'[0-9a-f]{40}', selected):
            raise ValueError('Expected exact saved release source')
        if channel == 'stable' and selected != workflow:
            raise ValueError('Stable selected source differs from the exact main workflow commit')
        require_ancestor(repository, selected, head, request)
    source = selected or head
    release = main_release_source(repository, source, request) if channel == 'stable' else source
    return {'source-sha': source, 'release-sha': release, 'source-branch': branch,
            'workflow-sha': workflow, 'workflow-ref': 'main'}


def receipt(repository, run_id, channel, result):
    return {'schema_version': 1, 'repository': repository, 'run_id': run_id, 'channel': channel,
            'source_branch': result['source-branch'], 'source_commit': result['release-sha'],
            'selected_source_commit': result['source-sha'], 'workflow_commit': result['workflow-sha'],
            'workflow_ref': result['workflow-ref']}


def verify_receipt(record, request=api):
    if (record.get('schema_version') != 1 or type(record.get('run_id')) is not int
            or record['run_id'] < 1 or record.get('workflow_ref') != 'main'):
        raise ValueError('Invalid release source receipt')
    result = resolve(record['repository'], record['workflow_commit'], record['channel'],
                     'refs/heads/main', request, selected=record['selected_source_commit'])
    if receipt(record['repository'], record['run_id'], record['channel'], result) != record:
        raise ValueError('Release source receipt differs from the verified selected and canonical sources')
    return result


def restore_checkpoint(repository, workflow, run_id, request=api, download=None, *, with_id=False):
    artifacts = request(repository, f'actions/runs/{run_id}/artifacts?name=release-source')
    matches = [item for item in artifacts['artifacts'] if item['name'] == 'release-source']
    if not matches:
        return (None, None) if with_id else None
    if len(matches) != 1:
        raise ValueError('Multiple source checkpoints exist for this release run')
    artifact, = matches
    if (artifact.get('expired') or artifact['workflow_run']['id'] != run_id
            or artifact['workflow_run']['head_sha'] != workflow
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', artifact.get('digest', ''))):
        raise ValueError('Release source checkpoint differs from the exact workflow')
    if download is None:
        download = lambda endpoint: subprocess.check_output(['gh', 'api', endpoint])
    data = download(f'repos/{repository}/actions/artifacts/{artifact["id"]}/zip')
    if 'sha256:' + hashlib.sha256(data).hexdigest() != artifact['digest']:
        raise ValueError('Release source checkpoint checksum mismatch')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if archive.namelist() != ['release-source.json'] or archive.getinfo('release-source.json').file_size > 4096:
            raise ValueError('Unexpected source checkpoint inventory')
        record = json.loads(archive.read('release-source.json'))
        return (record, artifact['id']) if with_id else record


def verify_requested_channel(event, channel):
    if event.get('inputs', {}).get('channel') != channel:
        raise ValueError('Release channel differs from the explicit workflow dispatch request')


def main():
    repository, workflow, channel, ref = (os.environ[name] for name in
        ('GITHUB_REPOSITORY', 'GITHUB_SHA', 'RELEASE_CHANNEL', 'GITHUB_REF'))
    if os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch':
        raise ValueError('Release preparation requires an explicit workflow dispatch')
    verify_requested_channel(json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text()), channel)
    run_id = int(os.environ['GITHUB_RUN_ID'])
    previous, checkpoint_id = restore_checkpoint(repository, workflow, run_id, with_id=True)
    result = resolve(repository, workflow, channel, ref,
                     selected=previous['selected_source_commit'] if previous is not None else None)
    current = receipt(repository, run_id, channel, result)
    if previous is not None and current != previous:
        raise ValueError('Release source checkpoint differs from the current request')
    path = Path(os.environ['RUNNER_TEMP']) / 'release-source.json'
    path.write_text(json.dumps(current, indent=2, sort_keys=True) + '\n')
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        for key, value in result.items():
            output.write(f'{key}={value}\n')
        output.write(f'source-receipt={path}\nrestored={str(previous is not None).lower()}\n')
        if checkpoint_id is not None:
            output.write(f'source-artifact-id={checkpoint_id}\n')


if __name__ == '__main__':
    main()
