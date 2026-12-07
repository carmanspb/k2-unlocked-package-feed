"""Allocate the next feed snapshot number for a Platform major version."""

import argparse
import re
import subprocess

PLATFORM_VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-(?:alpha|beta|pre|rc)\.?[0-9]*)?"


def next_feed_tag(platform_version, tags):
    if not re.fullmatch(PLATFORM_VERSION, platform_version):
        raise ValueError(f"Invalid Platform version: {platform_version}")
    major = platform_version.split(".", 1)[0]
    pattern = re.compile(rf"platform-({PLATFORM_VERSION})-feed-([1-9][0-9]*)")
    numbers = []
    for tag in tags:
        match = pattern.fullmatch(tag)
        if match and match.group(1).split(".", 1)[0] == major:
            numbers.append(int(match.group(2)))
    return f"platform-{platform_version}-feed-{max(numbers, default=0) + 1}"


def remote_tags():
    response = subprocess.check_output(
        ["git", "ls-remote", "--tags", "--refs", "origin"], text=True
    )
    return [line.split("\t", 1)[1].removeprefix("refs/tags/")
            for line in response.splitlines()]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("platform_version")
    args = parser.parse_args()
    print(next_feed_tag(args.platform_version, remote_tags()))
