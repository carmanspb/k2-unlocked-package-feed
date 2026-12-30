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
