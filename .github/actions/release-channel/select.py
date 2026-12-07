"""Select a release channel version without creating a tag or release."""

import json
import os
from pathlib import Path
import re
import subprocess

VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
NAMESPACE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def stable_version(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ValueError("Expected a stable version without the v prefix")
    return value


def select(base, channel, tags, releases, *, namespace="", previous="", initial="",
           platform=False, manual=""):
    if channel not in {"alpha", "beta", "stable"}:
        raise ValueError("Select alpha, beta, or stable")
    if namespace and not NAMESPACE.fullmatch(namespace):
        raise ValueError("Invalid service namespace")
    if initial:
        if previous:
            raise ValueError("Initial version requires a repository without a stable baseline")
        base = stable_version(initial)
    elif not previous:
        raise ValueError("Select the initial version before the first release")
    base = stable_version(base)
    if previous:
        stable_version(previous)
        if tuple(map(int, base.split('.'))) < tuple(map(int, previous.split('.'))):
            raise ValueError("Version is older than the stable baseline")
    major = bool(previous and int(base.split('.')[0]) > int(previous.split('.')[0]))
    if manual:
        if not platform or not major:
            raise ValueError("Manual major selection applies to Platform major changes")
        base = stable_version(manual)
        if int(base.split('.')[0]) <= int(previous.split('.')[0]):
            raise ValueError("Select a new Platform major version")
    elif platform and major:
        raise ValueError("Platform major release requires explicit manual version selection")
    names = set(tags)
    for release in releases:
        names.add(release['tag_name'])
    suffix = f'-{namespace}' if namespace else ''
    version = base
    if channel != 'stable':
        pattern = re.compile(rf"v{re.escape(base)}-{channel}\.([1-9][0-9]*){re.escape(suffix)}")
        numbers = [int(match[1]) for name in names if (match := pattern.fullmatch(name))]
        version = f"{base}-{channel}.{max(numbers, default=0) + 1}"
    tag = f'v{version}{suffix}'
    return {'version': version, 'tag': tag, 'base-version': base,
            'draft': channel != 'stable', 'prerelease': channel != 'stable',
            'exists': tag in names}


def github_releases(repository):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Expected repository owner/name")
    response = subprocess.check_output(
        ['gh', 'api', '--paginate', f'repos/{repository}/releases?per_page=100',
         '--jq', '.[] | @json'], text=True)
    return [json.loads(line) for line in response.splitlines() if line]


def main():
    tags = subprocess.check_output(['git', 'tag', '--list'], text=True).splitlines()
    result = select(
        os.environ['BASE_VERSION'], os.environ['RELEASE_CHANNEL'], tags,
        github_releases(os.environ['RELEASE_REPOSITORY']),
        namespace=os.environ.get('SERVICE_NAMESPACE', ''),
        previous=os.environ.get('PREVIOUS_VERSION', ''),
        initial=os.environ.get('INITIAL_VERSION', ''),
        platform=os.environ.get('PLATFORM_RELEASE') == 'true',
        manual=os.environ.get('MANUAL_PLATFORM_VERSION', ''))
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        for key, value in result.items():
            output.write(f'{key}={json.dumps(value) if isinstance(value, bool) else value}\n')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
