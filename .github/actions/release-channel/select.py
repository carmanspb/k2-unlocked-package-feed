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


def platform_base(base, previous, initial, platform, manual, planned):
    prior_major = int((previous or initial or base or '0.0.0').split('.')[0])
    if initial and previous:
        raise ValueError("Initial version requires a repository without a stable baseline")
    if not previous and not initial and not manual and not planned:
        raise ValueError("Select the initial version before the first release")
    base = stable_version(initial or base or manual or planned)
    if previous:
        stable_version(previous)
        if tuple(map(int, base.split('.'))) < tuple(map(int, previous.split('.'))):
            raise ValueError("Version is older than the stable baseline")
    if (manual or planned) and not platform:
        raise ValueError("Manual or planned major selection applies only to Platform")
    if planned:
        planned = stable_version(planned)
        base = max((base, planned), key=lambda value: tuple(map(int, value.split('.'))))
    if manual:
        manual = stable_version(manual)
        if int(manual.split('.')[0]) <= prior_major:
            raise ValueError("Select a new Platform major version")
        return manual
    major = bool(previous and int(base.split('.')[0]) > int(previous.split('.')[0]))
    if platform and major and (not planned or int(planned.split('.')[0]) != int(base.split('.')[0])):
        raise ValueError("Platform major release requires explicit manual version selection")
    return base


def select(base, channel, tags, releases, *, namespace="", previous="", initial="",
           platform=False, manual="", planned="", tag_prefix="v"):
    if not isinstance(tag_prefix, str) or not re.fullmatch(r"[a-z][a-z0-9-]*v", tag_prefix) and tag_prefix != "v":
        raise ValueError("Invalid release tag prefix")
    if channel not in {"alpha", "beta", "stable"}:
        raise ValueError("Select alpha, beta, or stable")
    if namespace and not NAMESPACE.fullmatch(namespace):
        raise ValueError("Invalid service namespace")
    base = platform_base(base, previous, initial, platform, manual, planned)
    names = set(tags)
    release_names = {release['tag_name'] for release in releases}
    names.update(release_names)
    suffix = f'-{namespace}' if namespace else ''
    version = base
    if channel != 'stable':
        pattern = re.compile(rf"{re.escape(tag_prefix)}{re.escape(base)}-{channel}\.([1-9][0-9]*){re.escape(suffix)}")
        numbers = [int(match[1]) for name in names if (match := pattern.fullmatch(name))]
        if tag_prefix != 'v':
            legacy = re.compile(rf"v{re.escape(base)}-{channel}\.([1-9][0-9]*){re.escape(suffix)}")
            numbers.extend(int(match[1]) for name in release_names if (match := legacy.fullmatch(name)))
        version = f"{base}-{channel}.{max(numbers, default=0) + 1}"
    tag = f'{tag_prefix}{version}{suffix}'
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
        manual=os.environ.get('MANUAL_PLATFORM_VERSION', ''),
        planned=os.environ.get('PLANNED_PLATFORM_VERSION', ''),
        tag_prefix=os.environ.get('TAG_PREFIX', 'v'))
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        for key, value in result.items():
            output.write(f'{key}={json.dumps(value) if isinstance(value, bool) else value}\n')
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
