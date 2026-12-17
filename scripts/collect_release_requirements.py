"""Collect dependency declarations from merged GitHub pull requests."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_history import baseline_commit
from release_tags import release_family
from dependency_declarations import effective_requirements

NAME = r"k2-unlocked(?:-[a-z0-9]+)*"
PACKAGE = r"[a-z0-9]+(?:-[a-z0-9]+)*"
DECLARATION = re.compile(
    rf"Requires: (?P<consumer>{NAME}(?:/{PACKAGE})?) -> "
    rf"(?P<provider>{NAME}(?:/{PACKAGE})?)#(?P<pull_request>[1-9][0-9]*)"
)


def requirements(repository, number, body):
    for line in (body or "").splitlines():
        line = line.strip()
        if not line.startswith("Requires:"):
            continue
        match = DECLARATION.fullmatch(line)
        if not match or match["consumer"].split("/")[0] != repository.split("/")[-1]:
            raise ValueError(f"{repository}#{number}: invalid requirement: {line}")
        yield match["consumer"], match["provider"], int(match["pull_request"])


def collect(checkout, repository, commit, previous=None, start_commit=None, *, refresh=False):
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Provide the full source commit SHA")
    active = set()
    revision = commit
    base = start_commit or (previous["commit"] if previous else None)
    if previous:
        if (
            previous["schema_version"] != 1
            or previous["repository"] != repository
        ):
            raise ValueError("Previous metadata does not match this repository or schema")
        active.update(
            (item["consumer"], item["provider"], item["pull_request"])
            for item in previous["requires"]
        )
    if base:
        if not re.fullmatch(r"[0-9a-f]{40}", base):
            raise ValueError("Invalid starting commit")
        subprocess.run(
            ["git", "-C", str(checkout), "merge-base", "--is-ancestor", base, commit],
            check=True,
        )
        if not refresh:
            revision = f"{base}..{commit}"
    commits = set(subprocess.check_output(
        ["git", "-C", str(checkout), "rev-list", revision],
        text=True,
    ).splitlines())
    response = subprocess.check_output(
        ["gh", "api", "--paginate", f"repos/{repository}/pulls?state=closed&per_page=100",
         "--jq", ".[] | @json"], text=True,
    )
    for line in response.splitlines():
        pr = json.loads(line)
        if pr["merged_at"] and pr["merge_commit_sha"] in commits:
            active.update(requirements(repository, pr["number"], pr["body"]))
    return effective_requirements([
        {"consumer": consumer, "provider": provider, "pull_request": pr}
        for consumer, provider, pr in sorted(active)
    ])


def scoped_requirements(repository, tag, rows):
    if repository != "carmanspb/k2-unlocked-print-watch":
        return rows
    model = release_family(tag).removesuffix("-v")
    consumer = "k2-unlocked-print-watch"
    allowed = {f"{consumer}/k2-print-watch-model-{model}"}
    if model in ("", "bed-debris"):
        allowed.add(consumer)  # Historical declarations selected bed debris.
    return [row for row in rows if row["consumer"] in allowed]


def baseline_releases(records, starting_tag, target_tag, allow_existing_version):
    prefix = release_family(target_tag)
    published = [release for release in records if not release['draft'] and release['tag_name'].startswith(prefix)]
    existing = [release for release in records if release['tag_name'] == target_tag]
    if allow_existing_version and existing:
        if len(existing) != 1 or (starting_tag and starting_tag != target_tag):
            raise ValueError('Existing version requires its one exact target metadata baseline')
        return existing, True
    if any(release['tag_name'] == target_tag for release in published):
        raise ValueError(f'Release {target_tag} is already published')
    if starting_tag:
        published = [release for release in published if release['tag_name'] == starting_tag]
        if not published:
            raise ValueError(f'{starting_tag} is not a published release')
    else:
        published = [release for release in published if not release['prerelease']]
    return sorted(published, key=lambda item: item['published_at'], reverse=True), bool(starting_tag)


def released_source(checkout, release):
    if release['draft']:
        source = release['target_commitish']
        if not isinstance(source, str) or not re.fullmatch(r'[0-9a-f]{40}', source):
            raise ValueError('Existing draft requires an exact immutable source commit')
        subprocess.run(['git', '-C', str(checkout), 'cat-file', '-e', source + '^{commit}'], check=True)
        return source
    return subprocess.check_output(
        ['git', '-C', str(checkout), 'rev-parse', f"refs/tags/{release['tag_name']}^{{commit}}"], text=True
    ).strip()


def prior_metadata(checkout, repository, release, released):
    if not any(asset['name'] == 'release-metadata.json' for asset in release['assets']):
        return None
    previous = json.loads(subprocess.check_output(
        ['gh', 'release', 'download', release['tag_name'], '--repo', repository,
         '--pattern', 'release-metadata.json', '--output', '-'], text=True))
    if (previous.get('schema_version') != 1 or previous.get('repository') != repository
            or previous.get('release_tag') != release['tag_name']
            or not re.fullmatch(r'[0-9a-f]{40}', previous.get('commit', ''))
            or not isinstance(previous.get('requires'), list)):
        raise ValueError(f"Invalid prior metadata for {release['tag_name']}")
    if baseline_commit(checkout, previous['commit'], released) is None:
        raise ValueError('Prior metadata source differs from its verified release history')
    return previous


def release_baseline(checkout, repository, commit, starting_tag, target_tag, *, allow_existing_version=False):
    response = subprocess.check_output(
        ['gh', 'api', '--paginate', f'repos/{repository}/releases', '--jq', '.[] | @json'], text=True)
    records = [json.loads(line) for line in response.splitlines()]
    selected, strict = baseline_releases(records, starting_tag, target_tag, allow_existing_version)
    for release in selected:
        released = released_source(checkout, release)
        base = baseline_commit(checkout, released, commit)
        if base is None:
            if strict:
                raise ValueError(f"{release['tag_name']} has no equivalent released baseline in {commit}")
            continue
        return release['tag_name'], base, prior_metadata(checkout, repository, release, released)
    return '', None, None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--release-tag", required=True)
    parser.add_argument("--starting-tag", default="")
    parser.add_argument("--allow-existing-version", action="store_true",
                        help="Read the exact existing version baseline without publishing or changing it")
    args = parser.parse_args()
    tag, base, previous = release_baseline(
        args.checkout, args.repository, args.commit, args.starting_tag, args.release_tag,
        allow_existing_version=args.allow_existing_version
    )
    # A legacy release has no reviewed dependency list. Reconstruct it once.
    metadata = {
        "schema_version": 1,
        "repository": args.repository,
        "release_tag": args.release_tag,
        "starting_tag": tag,
        "commit": args.commit,
        "requires": collect(args.checkout, args.repository, args.commit, previous, base if previous else None, refresh=True),
    }
    metadata["requires"] = scoped_requirements(args.repository, args.release_tag, metadata["requires"])
    if previous:
        metadata.update(source_metadata_commit=previous["commit"], source_metadata_requires=previous["requires"])
    args.output.write_text(json.dumps(metadata, indent=2) + "\n")
