"""Probe and stage exact expired component baselines without building payloads."""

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
                    or name != project['repository'].split('/')[1]):
                raise ValueError('Invalid exact component fallback selection')
            result[name] = source
    return result


def probe(selection, projects):
    expired = []
    for name, source in fallback_projects(selection, projects).items():
        try:
            validate_source(source, projects[name])
        except CandidateUnavailable:
            expired.append(name)
    return expired


def materialize(selection, projects, expired, previous_bundle, output):
    selected = fallback_projects(selection, projects)
    if len(set(expired)) != len(expired) or not set(expired) <= set(selected):
        raise ValueError('Staging may read only selected expired component repositories')
    output.mkdir()
    if expired:
        previous = selection.get('previous_feed')
        if not previous or previous_bundle is None or digest(previous_bundle) != previous['sha256']:
            raise ValueError('Durable component reuse requires the exact prior signed Feed snapshot')
        snapshot = signed_manifest(previous_bundle)
        from materialize_component_baselines import materialize_component
        for name in expired:
            folder = output / name
            packages, requires = materialize_component(selected[name], projects[name], snapshot, folder, projects=projects)
            (folder / 'candidate-inputs.json').write_text(json.dumps({
                'schema_version': 1, 'source': selected[name], 'packages': packages, 'requires': requires,
            }, indent=2, sort_keys=True) + '\n')
    (output / 'index.json').write_text(json.dumps({'schema_version': 1, 'projects': sorted(expired)}) + '\n')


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
        names = selected
    elif args.mode == 'probe':
        names = probe(selection, projects)
        args.expired.write_text(json.dumps(names))
    else:
        materialize(selection, projects, json.loads(args.expired.read_text()), args.previous_bundle, args.output)
        names = []
    if os.environ.get('GITHUB_OUTPUT') and args.mode != 'materialize':
        repositories = sorted({projects[name]['repository'].split('/')[1] for name in names})
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write('repositories=' + ','.join(repositories) + '\n')
