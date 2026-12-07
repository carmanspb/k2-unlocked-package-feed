"""Collect dependency declarations from merged GitHub pull requests."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_history import baseline_commit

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


def collect(checkout, repository, commit, previous=None, start_commit=None):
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
    return [
        {"consumer": consumer, "provider": provider, "pull_request": pr}
        for consumer, provider, pr in sorted(active)
    ]


def release_baseline(checkout, repository, commit, starting_tag, target_tag):
    response = subprocess.check_output(
        ["gh", "api", "--paginate", f"repos/{repository}/releases", "--jq", ".[] | @json"],
        text=True,
    )
    releases = [
        release for line in response.splitlines()
        if not (release := json.loads(line))["draft"]
    ]
    if any(release["tag_name"] == target_tag for release in releases):
        raise ValueError(f"Release {target_tag} is already published")
    if starting_tag:
        releases = [release for release in releases if release["tag_name"] == starting_tag]
        if not releases:
            raise ValueError(f"{starting_tag} is not a published release")
    else:
        releases = [release for release in releases if not release["prerelease"]]
    for release in sorted(releases, key=lambda item: item["published_at"], reverse=True):
        tag = release["tag_name"]
        base = subprocess.check_output(
            ["git", "-C", str(checkout), "rev-parse", f"refs/tags/{tag}^{{commit}}"], text=True
        ).strip()
        released = base
        base = baseline_commit(checkout, released, commit)
        if base is None:
            if starting_tag:
                raise ValueError(f"{tag} has no equivalent released baseline in {commit}")
            continue
        previous = None
        if any(asset["name"] == "release-metadata.json" for asset in release["assets"]):
            previous = json.loads(subprocess.check_output(
                ["gh", "release", "download", tag, "--repo", repository,
                 "--pattern", "release-metadata.json", "--output", "-"], text=True
            ))
            if previous["release_tag"] != tag:
                raise ValueError(f"Invalid prior metadata for {tag}")
            subprocess.run(
                ["git", "-C", str(checkout), "merge-base", "--is-ancestor", previous["commit"], released],
                check=True,
            )
        return tag, base, previous
    return "", None, None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--release-tag", required=True)
    parser.add_argument("--starting-tag", default="")
    args = parser.parse_args()
    tag, base, previous = release_baseline(
        args.checkout, args.repository, args.commit, args.starting_tag, args.release_tag
    )
    # A legacy release has no reviewed dependency list. Reconstruct it once.
    args.output.write_text(json.dumps({
        "schema_version": 1,
        "repository": args.repository,
        "release_tag": args.release_tag,
        "starting_tag": tag,
        "commit": args.commit,
        "requires": collect(args.checkout, args.repository, args.commit, previous, base if previous else None),
    }, indent=2) + "\n")
