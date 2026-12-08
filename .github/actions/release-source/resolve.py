"""Resolve an exact common branch head or verified promotion source."""

import json
import os
import re
import subprocess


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


def resolve(repository, workflow, channel, ref, request=api):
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


def main():
    result = resolve(os.environ['GITHUB_REPOSITORY'], os.environ['GITHUB_SHA'],
                     os.environ['RELEASE_CHANNEL'], os.environ['GITHUB_REF'])
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        for key, value in result.items():
            output.write(f'{key}={value}\n')


if __name__ == '__main__':
    main()
