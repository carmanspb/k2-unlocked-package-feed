"""Resolve the complete package dependency map before APK generation."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from functools import cache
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


def requirement_groups(requirements, projects):
    groups = defaultdict(list)
    for row in feed.effective_requirements(requirements):
        repository, _, provider = row["provider"].partition("/")
        consumer_repo, _, service = row["consumer"].partition("/")
        consumer = feed.package_name(consumer_repo, service, projects)
        if repository not in {feed.PLATFORM, feed.PACKAGE_FEED} or provider:
            provider = feed.package_name(repository, provider, projects)
        groups[(repository, consumer, provider)].append(row)
    return groups


def continuity(provider, selected, prior_sources, contains):
    prior = prior_sources.get("packages", {}).get(provider, {})
    source = prior.get("source_commit", "")
    if (prior.get("repository") == selected["repository"] and SHA.fullmatch(source)
            and contains(selected["repository"], source, selected["source_commit"])):
        return prior
    return None


def retained_floor(consumer, provider, rows, previous_rows, manifest, selected, prior, compare):
    if not prior or not previous_rows:
        return "", rows
    if consumer in manifest["candidate_sources"].get("dependency_overrides", {}):
        return "", rows
    # The stored floor is the maximum for this edge, so all old PRs must
    # still apply before it can stand in for their individual checks.
    before = {row["pull_request"] for row in previous_rows}
    if not before <= {row["pull_request"] for row in rows}:
        return "", rows
    dependencies = manifest["packages"].get(consumer, {}).get("inputs", {}).get("dependencies", [])
    prefix = provider + ">="
    floors = [value.removeprefix(prefix) for value in dependencies if value.startswith(prefix)]
    if len(floors) != 1 or compare(floors[0], feed.apk_version(selected["version"]) + "-r0") == ">":
        return "", rows
    return floors[0], [row for row in rows if row["pull_request"] not in before]


def lowest_provider_version(provider, required_commit, selected, history, prior, contains, compare):
    repo = selected["repository"]
    version = feed.apk_version(selected["version"]) + "-r0"
    if prior:
        if contains(repo, required_commit, prior["source_commit"]):
            floor = feed.apk_version(prior["version"]) + "-r0"
            if compare(floor, version) != ">":
                return floor
        return version
    minimum = version
    for entry in history.get(provider, []):
        commit = entry.get("source_commit", "")
        if not SHA.fullmatch(commit):
            raise ValueError(f"Invalid historical source for {provider}")
        if contains(repo, required_commit, commit) and contains(repo, commit, selected["source_commit"]):
            floor = feed.apk_version(entry["version"]) + "-r0"
            if compare(floor, minimum) == "<":
                minimum = floor
    return minimum


def merge_floors(dependencies, rows, compare):
    for consumer, values in rows.items():
        existing = {}
        for value in dependencies[consumer]:
            provider, _, floor = value.partition(">=")
            existing[provider] = floor
        for value in values:
            provider, _, floor = value.partition(">=")
            previous = existing.get(provider, "")
            if not previous or (floor and compare(floor, previous) == ">"):
                existing[provider] = floor
        dependencies[consumer] = [f"{provider}>={floor}" if floor else provider
                                  for provider, floor in sorted(existing.items())]


def resolve_repository(groups, packages, sources, projects, manifest, previous, contains, compare):
    prior_sources = manifest.get("candidate_sources", {})
    pending = []
    retained = defaultdict(list)
    baselines = {}
    for key, rows in groups:
        _, consumer, provider = key
        if provider in packages and consumer in packages:
            selected = packages[provider]
            if provider not in baselines:
                baselines[provider] = continuity(provider, selected, prior_sources, contains)
            floor, rows = retained_floor(consumer, provider, rows, previous.get(key, []),
                                         manifest, selected, baselines[provider], compare)
            if floor:
                retained[consumer].append(f"{provider}>={floor}")
        pending.extend(rows)

    @cache
    def minimum(provider, required_commit):
        return lowest_provider_version(provider, required_commit, packages[provider],
                                       sources.get("history", {}), baselines.get(provider), contains, compare)

    resolved = feed.resolve_dependencies({}, packages, pending, sources["platform"]["source_commit"],
                                         minimum, compare, contains_source=contains, projects=projects)
    merge_floors(resolved, retained, compare)
    return resolved


def plan(sources, projects, defaults, compare, *, previous_manifest=None):
    packages = validate(sources, projects)
    manifest = previous_manifest or {}
    # Reject a changed root under an existing stable version before asking for approval.
    if manifest.get("platform_version") and sources.get("repository_scope") != "platform":
        selected = sources["platform"]
        version = selected["version"]
        prior = feed.platform_checksums(manifest)
        if version in prior:
            feed.verify_platform_bases({version: prior[version]}, {version: selected["sha256"]})
    previous = requirement_groups(manifest.get("candidate_sources", {}).get("requires", []), projects)
    repositories = defaultdict(list)
    for key, rows in requirement_groups(sources["requires"], projects).items():
        repositories[key[0]].append((key, rows))

    contains = cache(release_source_contains)
    compare = cache(compare)
    dependencies = feed.resolve_dependencies(defaults, packages, [], sources["platform"]["source_commit"],
                                             None, compare, projects=projects)
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = [workers.submit(resolve_repository, groups, packages, sources, projects, manifest,
                                  previous, contains, compare) for _, groups in sorted(repositories.items())]
        for result in results:
            merge_floors(dependencies, result.result(), compare)
    original = apply_overrides(dependencies, sources.get("dependency_overrides", {}), packages, compare)
    canonical = json.dumps(sources, sort_keys=True, separators=(",", ":")).encode()
    result = {"schema_version": 1, "sources_sha256": hashlib.sha256(canonical).hexdigest(),
              "sources": sources, "dependencies": dependencies}
    if sources.get('repository_scope') == 'platform':
        selected = sources['platform']
        result['platform_compatibility'] = {
            'repository_scope': 'platform',
            'supported_platforms': {selected['version']: selected['sha256']},
        }
        if manifest.get('platform_version') and manifest['platform_version'] != selected['version']:
            result['platform_compatibility']['previous_platform_version'] = manifest['platform_version']
            result['platform_compatibility']['firmware_upgrade_required'] = True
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


def read_baseline(sources, bundle):
    if bundle is None:
        return None
    from handoff_candidate_feed import signed_manifest
    if feed.digest(bundle) != sources.get("previous_feed", {}).get("sha256"):
        raise ValueError("Prior dependency feed differs from the approved baseline")
    return signed_manifest(bundle)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--builder-image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--previous-feed", type=Path)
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
        result = plan(sources, projects, defaults, compare,
                      previous_manifest=read_baseline(sources, args.previous_feed))
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(plan_digest(result))
