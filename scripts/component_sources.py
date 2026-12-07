"""Validate selected component sources for centralized dependency collection."""

import argparse
import json
from pathlib import Path
import re
import tomllib

NUMBER = r"(?:0|[1-9][0-9]*)"
TAG = re.compile(rf"v{NUMBER}\.{NUMBER}\.{NUMBER}(?:-(?:alpha|beta|rc|pre)\.[1-9][0-9]*)?")


def matrix(sources, projects):
    if not isinstance(sources, dict) or not sources:
        raise ValueError("Select at least one component source")
    if not sources.keys() <= projects.keys():
        raise ValueError("Sources contain an unknown component")
    rows = []
    for name, source in sorted(sources.items()):
        if not isinstance(source, dict) or set(source) - {"commit", "tag", "starting_tag"}:
            raise ValueError(f"Invalid source fields for {name}")
        commit = source.get("commit", "")
        tag = source.get("tag", "")
        starting = source.get("starting_tag", "")
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError(f"Expected the build source SHA for {name}")
        if not isinstance(tag, str) or not TAG.fullmatch(tag):
            raise ValueError(f"Invalid proposed release tag for {name}")
        if not isinstance(starting, str) or starting and not TAG.fullmatch(starting):
            raise ValueError(f"Invalid previous release tag for {name}")
        rows.append({"component": name, "repository": projects[name]["repository"],
                     "source": commit, "tag": tag, "starting_tag": starting})
    return {"include": rows}


def combine(directory, sources, projects):
    expected = matrix(sources, projects)["include"]
    result = {}
    for row in expected:
        path = directory / f"component-metadata-{row['component']}" / "release-metadata.json"
        metadata = json.loads(path.read_text())
        if (metadata.get("schema_version") != 1
                or metadata.get("repository") != row["repository"]
                or metadata.get("commit") != row["source"]
                or metadata.get("release_tag") != row["tag"]):
            raise ValueError(f"Collected metadata differs from selected build for {row['component']}")
        result[row["component"]] = metadata
    return {"schema_version": 1, "components": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--collected", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    projects = tomllib.loads((root / "config/projects.toml").read_text())["projects"]
    sources = json.loads(args.sources.read_text())
    result = combine(args.collected, sources, projects) if args.collected else matrix(sources, projects)
    print(json.dumps(result, sort_keys=True))
