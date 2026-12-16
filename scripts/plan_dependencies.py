"""Resolve the complete package dependency map before APK generation."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile
import tomllib

import build_feed as feed
from candidate_sources import release_source_contains

SHA = re.compile(r"[0-9a-f]{40}")
HASH = re.compile(r"[0-9a-f]{64}")


def inventory(projects):
    return {name: project["repository"]
            for project in projects.values()
            for name in project.get("services", [project.get("package")])}


def validate(sources, projects, *, historical=False):
    if sources.get("schema_version") != 1:
        raise ValueError("Unsupported package sources schema")
    packages = sources["packages"]
    expected = inventory(projects)
    optional = {project["package"] for project in projects.values()
                if historical and project.get("historical_optional")}
    if not set(expected) - optional <= set(packages) <= set(expected):
        raise ValueError("Dependency review requires the complete configured package inventory")
    platform = sources["platform"]
    if not SHA.fullmatch(platform.get("source_commit", "")):
        raise ValueError("Expected the selected Platform source commit")
    if not HASH.fullmatch(platform.get("sha256", "")):
        raise ValueError("Expected the selected Platform rootfs checksum")
    feed.apk_version(platform["version"])
    for name, entry in packages.items():
        if entry.get("repository") != expected[name]:
            raise ValueError(f"Package repository differs from configuration: {name}")
        if not SHA.fullmatch(entry.get("source_commit", "")) or not HASH.fullmatch(entry.get("sha256", "")):
            raise ValueError(f"Missing package source identity: {name}")
        feed.apk_version(entry["version"])
    return packages


def apply_overrides(dependencies, overrides, packages, compare):
    """Replace only the package rows explicitly selected for owner review."""
    if not isinstance(overrides, dict):
        raise ValueError("Dependency overrides must be a JSON object")
    original = {}
    for consumer, values in overrides.items():
        if consumer not in packages or not isinstance(values, list):
            raise ValueError(f"Unknown consumer or invalid dependency list: {consumer}")
        providers = set()
        for value in values:
            if not isinstance(value, str):
                raise ValueError(f"Invalid dependency for {consumer}")
            provider, separator, floor = value.partition(">=")
            if provider not in packages or provider == consumer or provider in providers:
                raise ValueError(f"Unknown, self, or duplicate dependency for {consumer}: {value}")
            providers.add(provider)
            if separator:
                if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:_(?:alpha|beta|pre|rc)[0-9]*)?-r[0-9]+", floor):
                    raise ValueError(f"Invalid minimum APK version: {value}")
                selected = feed.apk_version(packages[provider]["version"]) + "-r0"
                if compare(floor, selected) == ">":
                    raise ValueError(f"Dependency exceeds selected provider version: {value}")
        original[consumer] = dependencies[consumer]
        dependencies[consumer] = sorted(values)
    return original


def plan(sources, projects, defaults, compare):
    packages = validate(sources, projects)
    history = sources.get("history", {})

    def minimum_version(provider, required_commit):
        selected = packages[provider]
        repo = selected["repository"]
        versions = {feed.apk_version(selected["version"]) + "-r0"}
        for entry in history.get(provider, []):
            commit = entry.get("source_commit", "")
            if not SHA.fullmatch(commit):
                raise ValueError(f"Invalid historical source for {provider}")
            if (release_source_contains(repo, required_commit, commit)
                    and release_source_contains(repo, commit, selected["source_commit"])):
                versions.add(feed.apk_version(entry["version"]) + "-r0")
        ordered = sorted(versions)
        minimum = ordered[0]
        for version in ordered[1:]:
            if compare(version, minimum) == "<":
                minimum = version
        return minimum

    dependencies = feed.resolve_dependencies(
        defaults, packages, sources["requires"], sources["platform"]["source_commit"],
        minimum_version, compare, contains_source=release_source_contains, projects=projects,
    )
    original = apply_overrides(dependencies, sources.get("dependency_overrides", {}), packages, compare)
    canonical = json.dumps(sources, sort_keys=True, separators=(",", ":")).encode()
    result = {"schema_version": 1, "sources_sha256": hashlib.sha256(canonical).hexdigest(),
              "sources": sources, "dependencies": dependencies}
    if original:
        result["original_dependencies"] = original
    groups = feed.dependency_groups(dependencies)
    if groups:
        result["coordinated_dependency_groups"] = groups
    return result


def plan_digest(plan_record):
    canonical = json.dumps(plan_record, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(canonical).hexdigest()


def verify(plan_record, sources, approved_digest):
    canonical = json.dumps(sources, sort_keys=True, separators=(",", ":")).encode()
    if (plan_digest(plan_record) != approved_digest
            or plan_record.get("schema_version") != 1 or plan_record.get("sources") != sources
            or plan_record.get("sources_sha256") != hashlib.sha256(canonical).hexdigest()):
        raise ValueError("Dependency approval does not match the selected build inputs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--builder-image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"(?:docker.io/library/)?alpine@sha256:[0-9a-f]{64}", args.builder_image):
        parser.error("Use the pinned Alpine builder image selected for this feed")
    root = Path(__file__).resolve().parents[1]
    projects = tomllib.loads((root / "config/projects.toml").read_text())["projects"]
    defaults = tomllib.loads((root / "config/dependencies/defaults.toml").read_text())["requires"]
    sources = json.loads(args.sources.read_text())
    with tempfile.TemporaryDirectory() as directory:
        def compare(left, right):
            return feed.docker(Path(directory), args.builder_image, "apk", "version", "--test", left, right)
        result = plan(sources, projects, defaults, compare)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(plan_digest(result))
