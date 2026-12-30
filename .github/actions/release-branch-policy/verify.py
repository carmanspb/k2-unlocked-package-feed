"""Permit reviewed CI-only main promotions without changing release branch protection."""
import json
import os
from pathlib import Path
import re
import urllib.request
import sys


def api(repo, endpoint):
    url = f"{os.environ['GITHUB_API_URL']}/repos/{repo}/{endpoint}"
    request = urllib.request.Request(url, headers={
        'Authorization': 'Bearer ' + os.environ['GH_TOKEN'],
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'k2-unlocked-release-branch-policy',
    })
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


PLATFORM = 'carmanspb/k2-unlocked-platform'


def verify_platform_source(repo, head_commit, files, request):
    """Require each selectively promoted blob to match one built develop snapshot."""
    source_tags = re.findall(r'^Promotion-Source: ([0-9a-f]{40})$', head_commit['commit'].get('message', ''), re.M)
    if len(source_tags) != 1:
        raise ValueError('Platform promotion requires one exact Promotion-Source commit trailer')
    source = source_tags[0]
    develop = request(repo, 'git/ref/heads/develop')['object']['sha']
    if not re.fullmatch(r'[0-9a-f]{40}', develop):
        raise ValueError('Invalid current develop revision')
    if request(repo, f'compare/{source}...{develop}')['status'] not in ('ahead', 'identical'):
        raise ValueError('Platform promotion source is not part of reviewed develop')
    source_commit = request(repo, f'commits/{source}')
    statuses = request(repo, f'commits/{source}/status')['statuses']
    status = next((row for row in statuses if row['context'] == 'platform/develop-build-verified'), {})
    if status.get('state') != 'success':
        raise ValueError('Platform promotion source has no successful develop build')
    run_url = re.fullmatch(r'https://github.com/' + re.escape(repo) + r'/actions/runs/([0-9]+)', status.get('target_url') or '')
    if not run_url:
        raise ValueError('Platform promotion source build provenance is unavailable')
    run = request(repo, f'actions/runs/{run_url[1]}')
    if (run.get('head_sha') != source or run.get('head_branch') != 'develop'
            or run.get('path') != '.github/workflows/develop-build.yml'
            or run.get('event') not in ('push', 'workflow_dispatch') or run.get('conclusion') != 'success'):
        raise ValueError('Platform promotion source build does not match the verified develop workflow')
    source_tree = tree_entries(repo, source_commit, request)
    head_tree = tree_entries(repo, head_commit, request)
    for file in files:
        path = file['filename']
        if file.get('previous_filename') or path not in source_tree or path not in head_tree:
            raise ValueError('Platform promotion only accepts existing reviewed develop files')
        if source_tree[path] != head_tree[path] or source_tree[path][:2] not in (('blob', '100644'), ('blob', '100755')):
            raise ValueError('Platform promotion content must exactly match reviewed develop')
    return source


def tree_entries(repo, commit, request):
    tree = request(repo, f"git/trees/{commit['commit']['tree']['sha']}?recursive=1")
    if tree.get('truncated'):
        raise ValueError('Cannot verify complete Platform source tree')
    return {entry['path']: (entry['type'], entry['mode'], entry['sha']) for entry in tree['tree']}


def verify(event, repo, allowed, request=api, merge_sha=None):
    pull = event['pull_request']
    base, head = pull['base'], pull['head']
    if base['ref'] == 'develop':
        return False, 'Ordinary develop review'
    if (base['ref'] != 'main' or base['repo']['full_name'] != repo
            or (head.get('repo') or {}).get('full_name') != repo):
        raise ValueError('Main promotion requires the same repository')
    if head['ref'] == 'develop':
        return False, 'Ordinary develop-to-main promotion'
    if not re.fullmatch(r'repo/ci-only-[a-z0-9][a-z0-9-]*', head['ref']) or not allowed.get(repo):
        raise ValueError('Main requires develop or an approved CI-only promotion')
    number = pull['number']
    if type(number) is not int or number < 1:
        raise ValueError('Invalid PR identity')
    endpoint = f'pulls/{number}'
    current = request(repo, endpoint)
    for side in ('base', 'head'):
        if (current[side]['ref'] != pull[side]['ref'] or current[side]['sha'] != pull[side]['sha']
                or current[side]['repo']['full_name'] != repo):
            raise ValueError('PR source or target moved; rerun the exact current check')
    if current.get('state') != 'open':
        raise ValueError('CI-only validation requires the current open PR')
    count = current['changed_files']
    if type(count) is not int or not 0 < count < 3000:
        raise ValueError('Cannot prove the complete CI-only changed-file set')
    files = []
    for page in range(1, (count + 99) // 100 + 1):
        files.extend(request(repo, f'{endpoint}/files?per_page=100&page={page}'))
    if len(files) != count or len({item['filename'] for item in files}) != count:
        raise ValueError('Incomplete or duplicate PR changed-file listing')
    for item in files:
        names = (item['filename'], item.get('previous_filename', item['filename']))
        if any(name not in allowed[repo] for name in names):
            raise ValueError('PR includes a path outside the exact approved CI-only set')
    base_sha, head_sha = current['base']['sha'], current['head']['sha']
    for revision in (base_sha, head_sha, merge_sha):
        if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40}', revision):
            raise ValueError('CI-only promotion requires exact base, head, and merge commit SHAs')
    comparison = request(repo, f'compare/{base_sha}...{head_sha}')
    if comparison['status'] != 'ahead':
        raise ValueError('CI-only promotion must descend from current main; refresh the reviewed branch')
    merge = request(repo, f'commits/{merge_sha}')
    head_commit = request(repo, f'commits/{head_sha}')
    if ([parent['sha'] for parent in merge['parents']] != [base_sha, head_sha]
            or merge['commit']['tree']['sha'] != head_commit['commit']['tree']['sha']):
        raise ValueError('CI-only merge must preserve the exact reviewed head tree and parents')
    if repo == PLATFORM:
        verify_platform_source(repo, head_commit, files, request)
    latest = request(repo, endpoint)
    if any(latest[side]['sha'] != current[side]['sha'] for side in ('base', 'head')):
        raise ValueError('PR changed during inspection; rerun the exact current check')
    return True, 'CI-only promotion: exact changed paths approved; ordinary required review/check gates still apply'


if __name__ == '__main__':
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    ci_only, message = verify(event, os.environ['GITHUB_REPOSITORY'],
                              json.loads(Path(sys.argv[1]).read_text()), merge_sha=os.environ['GITHUB_SHA'])
    print(message)
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        output.write(f'ci-only={str(ci_only).lower()}\n')
