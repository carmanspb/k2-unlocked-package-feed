"""Probe and stage exact expired component and Platform baselines without builds."""

import argparse
import json
import os
from pathlib import Path
import tomllib

from build_feed import digest
from candidate_sources import CandidateUnavailable, validate_source
from handoff_candidate_feed import signed_manifest


def fallback_projects(selection, projects):
    if selection.get('schema_version') != 1 or set(selection['components']) != set(projects):
        raise ValueError('Component staging requires the complete explicit selection')
    result = {}
    for name, project in projects.items():
        source = selection['components'][name]
        if 'fallback_release_tag' in source:
            if ('release_tag' in source or source.get('repository') != project['repository']
                    or name != project['repository'].split('/')[1] + ('-' + project['model'] if 'model' in project else '')):
                raise ValueError('Invalid exact component fallback selection')
            result[name] = source
    return result



PLATFORM = 'k2-unlocked-platform'


def platform_source(selection):
    source = selection.get('platform', {}).get('source')
    if source is None or not selection.get('previous_feed'):
        return None
    if not isinstance(source, dict) or source.get('repository') != 'carmanspb/' + PLATFORM:
        raise ValueError('Platform fallback must use the configured repository')
    return source


def repository_names(selection, projects, names):
    return sorted({PLATFORM if name == PLATFORM else projects[name]['repository'].split('/')[1] for name in names})


def probe(selection, projects):
    expired = []
    for name, source in fallback_projects(selection, projects).items():
        try:
            validate_source(source, projects[name])
        except CandidateUnavailable:
            expired.append(name)
    source = platform_source(selection)
    if source is not None:
        try:
            validate_source(source, {'repository': 'carmanspb/' + PLATFORM})
        except CandidateUnavailable:
            expired.append(PLATFORM)
    return expired


def materialize(selection, projects, expired, previous_bundle, output):
    selected = fallback_projects(selection, projects)
    allowed = set(selected) | ({PLATFORM} if platform_source(selection) is not None else set())
    if len(set(expired)) != len(expired) or not set(expired) <= allowed:
        raise ValueError('Staging may read only selected expired component repositories')
    output.mkdir()
    if expired:
        previous = selection.get('previous_feed')
        if not previous or previous_bundle is None or digest(previous_bundle) != previous['sha256']:
            raise ValueError('Durable component reuse requires the exact prior signed Feed snapshot')
        snapshot = signed_manifest(previous_bundle)
        from materialize_component_baselines import materialize_component
        for name in expired:
            if name == PLATFORM:
                from materialize_platform_baseline import materialize_platform
                materialize_platform(selection['platform'], snapshot, output / 'platform')
                continue
            folder = output / name
            packages, requires = materialize_component(selected[name], projects[name], snapshot, folder, projects=projects)
            (folder / 'candidate-inputs.json').write_text(json.dumps({
                'schema_version': 1, 'source': selected[name], 'packages': packages, 'requires': requires,
            }, indent=2, sort_keys=True) + '\n')
    index = {'schema_version': 1, 'projects': sorted(set(expired) - {PLATFORM})}
    if PLATFORM in expired:
        index['platform'] = True
    (output / 'index.json').write_text(json.dumps(index) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['request', 'probe', 'materialize'])
    parser.add_argument('--selection', type=Path, required=True)
    parser.add_argument('--expired', type=Path)
    parser.add_argument('--previous-bundle', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    projects = tomllib.loads((Path(__file__).resolve().parents[1] / 'config/projects.toml').read_text())['projects']
    selection = json.loads(args.selection.read_text())
    selected = fallback_projects(selection, projects)
    if args.mode == 'request':
        names = set(selected) | ({PLATFORM} if platform_source(selection) is not None else set())
    elif args.mode == 'probe':
        names = probe(selection, projects)
        args.expired.write_text(json.dumps(names))
    else:
        materialize(selection, projects, json.loads(args.expired.read_text()), args.previous_bundle, args.output)
        names = []
    if os.environ.get('GITHUB_OUTPUT') and args.mode != 'materialize':
        repositories = repository_names(selection, projects, names)
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write('repositories=' + ','.join(repositories) + '\n')
