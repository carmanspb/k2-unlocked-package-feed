"""Build an unsigned APK v3 feed from verified release or candidate payloads."""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_tags import version_from_tag
from dependency_declarations import effective_requirements
from recipe_fingerprints import LEGACY, Recipe, reusable

OWNER = "carmanspb"
PLATFORM = "k2-unlocked-platform"
SERVICES = "k2-unlocked-platform-services"
PACKAGE_FEED = "k2-unlocked-package-feed"
ARCH = "armv7"
VERSION = re.compile(r"v?(\d+\.\d+\.\d+)(?:-(alpha|beta|pre|rc)\.?([0-9]+)?)?")


def valid_feed_schema(manifest):
    if not isinstance(manifest, dict):
        return False
    scope = manifest.get('repository_scope', 'major')
    if scope not in {'major', 'platform'}:
        return False
    scoped = scope == 'platform'
    return (manifest.get('schema_version') == (2 if scoped else 1)
            and (not scoped or manifest.get('candidate_channel') in {'alpha', 'beta'}))


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def apk_version(tag):
    match = VERSION.fullmatch(tag)
    if not match:
        raise ValueError(f"Unsupported APK source version: {tag}")
    base, suffix, number = match.groups()
    return base + (f"_{suffix}{number or ''}" if suffix else "")


def github_json(*args):
    return json.loads(run("gh", *args))


def releases(repo):
    return [
        json.loads(line) for line in
        run("gh", "api", "--paginate", f"repos/{repo}/releases", "--jq", ".[] | @json").splitlines()
    ]


def published(repo, tag=None, prefix=""):
    choices = [item for item in releases(repo) if not item["draft"] and (
        item["tag_name"] == tag if tag else
        item["tag_name"].startswith(prefix) and not item["prerelease"]
    )]
    if not choices:
        raise ValueError(f"No eligible published release for {repo}: {tag or prefix}")
    return max(choices, key=lambda item: item["published_at"])


def download(repo, release, name, directory, expected=None):
    asset = next((asset for asset in release["assets"] if asset["name"] == name), None)
    if not asset or Path(name).name != name:
        raise ValueError(f"Missing asset {name} in {repo}@{release['tag_name']}")
    directory.mkdir(parents=True, exist_ok=True)
    run("gh", "release", "download", release["tag_name"], "--repo", repo,
        "--pattern", name, "--dir", str(directory))
    path = directory / name
    actual = digest(path)
    if expected and actual != expected:
        raise ValueError(f"Manifest checksum mismatch: {name}")
    if asset.get("digest") and asset["digest"] != f"sha256:{actual}":
        raise ValueError(f"GitHub checksum mismatch: {name}")
    return path


def release_commit(repo, tag):
    return github_json("api", f"repos/{repo}/commits/{tag}")["sha"]


def published_payload(repo, service, directory, aggregate_tag=None):
    """Fetch a retained service through its verified published aggregate."""
    original = service["release_tag"]
    source = service["source_commit"]
    if release_commit(repo, original) != source:
        raise ValueError("Service source provenance differs from its original Git tag")
    if aggregate_tag and aggregate_tag != original:
        if repo != f"{OWNER}/{SERVICES}":
            raise ValueError("Only independently versioned Services use aggregate transport")
        aggregate = published(repo, aggregate_tag)
        aggregate_source = release_commit(repo, aggregate_tag)
        if not contains(repo, source, aggregate_source):
            raise ValueError("Original service source is not in the selected aggregate history")
        assets = [asset for asset in aggregate["assets"] if asset["name"] == service["asset"]]
        if len(assets) > 1:
            raise ValueError("Ambiguous service asset in the selected aggregate")
        if assets:
            # A selected aggregate's service manifest supplies the original
            # release identity and exact payload checksum. Transport via this
            # published release does not change either.
            return download(repo, aggregate, service["asset"], directory, service["sha256"])
    return download(repo, published(repo, original), service["asset"], directory, service["sha256"])


def prior_feed_release_source(previous):
    """Resolve the exact release-only feed baseline, including visible drafts."""
    repository = f"{OWNER}/{PACKAGE_FEED}"
    matches = [item for item in releases(repository) if item["tag_name"] == previous["release_tag"]]
    if len(matches) != 1:
        raise ValueError("Expected one exact previous feed release for recipe migration")
    release, = matches
    revision = release["target_commitish"] if release["draft"] else release_commit(repository, release["tag_name"])
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Previous feed recipe requires an exact source commit")
    return revision


def contains(repo, base, head):
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, head)):
        raise ValueError("Expected full source commits")
    return base == head or github_json("api", f"repos/{repo}/compare/{base}...{head}")["status"] in {
        "ahead", "identical"
    }


def merged_commit(repo, number):
    pr = github_json("api", f"repos/{repo}/pulls/{number}")
    if not pr["merged_at"]:
        raise ValueError(f"Required PR has not merged: {repo}#{number}")
    return pr["merge_commit_sha"]


def read_component(repo, release, path, project, *, historical=False):
    service_bundle = "services" in project
    manifest_name = "services-manifest.json" if service_bundle else "component-manifest.json"
    manifest = json.loads(download(repo, release, manifest_name, path).read_text())
    metadata = json.loads(download(repo, release, "release-metadata.json", path).read_text())
    source = release_commit(repo, release["tag_name"])
    if (manifest["schema_version"] != 1 or metadata["schema_version"] != 1
            or manifest["release_tag"] != release["tag_name"]
            or metadata["release_tag"] != release["tag_name"]
            or metadata["repository"] != repo
            or manifest["source_commit"] != source
            or not contains(repo, metadata["commit"], source)):
        raise ValueError(f"Release manifests do not match the published source: {repo}")
    packages = manifest["services" if service_bundle else "packages"]
    expected = set(project["services"] if service_bundle else [project["package"]])
    optional = set(project.get("historical_optional_services", [])) if historical and service_bundle else set()
    if set(packages) - expected or expected - set(packages) - optional:
        raise ValueError(f"Release package inventory differs from configuration: {repo}")
    for name, entry in packages.items():
        if not service_bundle and (entry["architecture"] != project["architecture"]
                                   or entry["source_commit"] != source
                                   or entry["release_tag"] != release["tag_name"]
                                   or apk_version(entry["version"]) != apk_version(version_from_tag(release["tag_name"], project))):
            raise ValueError(f"Component release details differ for {name}")
        entry["repository"] = repo
        entry["architecture"] = project.get("service_architectures", {}).get(name, project.get("architecture", ARCH))
        entry["license"] = project.get("license", "GPL-3.0-only")
    return packages, metadata["requires"]


def read_services(repo, release, path):
    # Compatibility with the original Platform Services release format.
    project = tomllib.loads((Path(__file__).resolve().parents[1] /
                             "config/projects.toml").read_text())["projects"][SERVICES]
    return read_component(repo, release, path, project, historical=True)


def install_payload(archive, destination, layout):
    """Map component payloads to the APK root, preserving permissions."""
    destination.mkdir()
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory)
        with tarfile.open(archive) as stream:
            members = stream.getmembers()
            for member in members:
                name = Path(member.name)
                if (name.is_absolute() or ".." in name.parts
                        or not (member.isfile() or member.isdir())
                        or member.mode & 0o7000):
                    raise ValueError(f"Unexpected payload path or mode: {member.name}")
            stream.extractall(source, filter="data")
        consumed = set()
        installed = set()
        for kind in ("files", "optional_files", "directories"):
            for relative, absolute in layout.get(kind, {}).items():
                src = Path(relative)
                target = Path(absolute)
                if (src.is_absolute() or ".." in src.parts or not target.is_absolute()
                        or ".." in target.parts or target == Path("/")):
                    raise ValueError(f"Invalid installation mapping: {relative} -> {absolute}")
                dst = destination / target.relative_to("/")
                origin = source / src
                if kind == "optional_files" and not origin.exists():
                    continue
                if kind in {"files", "optional_files"} and origin.is_file():
                    pairs = [(origin, dst)]
                elif kind == "directories" and origin.is_dir():
                    pairs = [(item, dst / item.relative_to(origin))
                             for item in origin.rglob("*") if item.is_file()]
                    dst.mkdir(parents=True, exist_ok=True)
                    for subdirectory in sorted(item for item in origin.rglob("*") if item.is_dir()):
                        (dst / subdirectory.relative_to(origin)).mkdir(parents=True, exist_ok=True)
                else:
                    raise ValueError(f"Missing mapped payload {relative}")
                for item, output in pairs:
                    if item in consumed or output in installed:
                        raise ValueError(f"Overlapping installation mapping: {item.relative_to(source)}")
                    consumed.add(item)
                    installed.add(output)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, output)
        unmapped = {item.relative_to(source) for item in source.rglob("*")
                    if item.is_file() and item not in consumed}
        if unmapped:
            raise ValueError(f"Unmapped payload files: {', '.join(map(str, sorted(unmapped)))}")


def write_component_version(payload, layout, name, component_version, package_version):
    """Bind the release version to this installed APK, including revision-only updates."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise ValueError(f"Invalid version marker package name: {name}")
    directory = payload / "usr/share/k2-unlocked/versions"
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f"{name}.json").open("x") as marker:
        json.dump({"component_version": component_version, "apk_version": package_version}, marker)
        marker.write("\n")

    # Preserve the existing Alpine-formatted marker for settings provisioning.
    if "version_file" not in layout:
        return
    path = Path(layout["version_file"])
    if not path.is_absolute() or ".." in path.parts or path == Path("/"):
        raise ValueError(f"Invalid version file path: {path}")
    output = payload / path.relative_to("/")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x") as marker:
        marker.write(apk_version(component_version) + "\n")


def write_settings_manifest(payload, layout):
    """Derive one package-owned provisioning manifest from the actual mapped defaults."""
    scope = layout.get("settings_scope")
    if not scope:
        return
    if not re.fullmatch(r"[a-z][a-z0-9-]*", scope):
        raise ValueError(f"Invalid settings scope: {scope}")
    prefix = "klipper" if scope == "printer" else scope
    defaults = payload / "etc/k2-unlocked/defaults"
    directory = defaults / prefix
    sources = {path.relative_to(defaults).as_posix() for path in directory.rglob("*") if path.is_file()}
    mappings = dict(layout.get("settings_models", {}))
    for source, target in mappings.items():
        if (not source.startswith(prefix + "/") or "{model}" not in source
                or not target or (scope in ("printer", "moonraker")
                                  and ("/" in target or not target.endswith(".cfg")))
                or (scope not in ("printer", "moonraker") and not target.startswith("k2-unlocked-services/"))):
            raise ValueError(f"Invalid model settings mapping: {source}")
        for model in ("K2Plus", "K2Pro"):
            selected = source.replace("{model}", model)
            if selected not in sources:
                raise ValueError(f"Missing model setting default: {selected}")
            sources.remove(selected)
    for source, target in layout.get("settings_targets", {}).items():
        if (source not in sources or not target.startswith("k2-unlocked-services/")
                or "/" in target.removeprefix("k2-unlocked-services/")):
            raise ValueError(f"Invalid service settings mapping: {source}")
        mappings[source] = target
        sources.remove(source)
    mappings.update({source: source.removeprefix(prefix + "/")
                     if scope in ("printer", "moonraker") else source for source in sources})
    if not mappings or len(set(mappings.values())) != len(mappings):
        raise ValueError(f"Missing or duplicate settings targets: {scope}")
    output = defaults / "manifests" / (scope + ".json")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x") as stream:
        json.dump([{"source": source, "target": target} for source, target in sorted(mappings.items())],
                  stream, indent=2)
        stream.write("\n")


def platform_database(archive, destination, version):
    """Copy only APK state and read the actual Platform build identity."""
    destination.mkdir()
    with tarfile.open(archive) as stream:
        for member in stream:
            path_name = Path(member.name)
            if path_name.is_absolute() or ".." in path_name.parts:
                raise ValueError(f"Unsafe Platform archive path: {member.name}")
            name = str(path_name)
            if name not in {"usr/lib/os-release", "etc/apk/arch", "etc/apk/world"} and not name.startswith("lib/apk/db/"):
                continue
            if not member.isfile():
                continue
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with stream.extractfile(member) as source, path.open("wb") as target:
                shutil.copyfileobj(source, target)
    values = dict(
        line.split("=", 1) for line in (destination / "usr/lib/os-release").read_text().splitlines()
        if "=" in line
    )
    if values.get("K2_PLATFORM_VERSION", "").strip('"') != version:
        raise ValueError("Platform rootfs version does not match requested feed")
    if (destination / "etc/apk/arch").read_text().strip() != ARCH:
        raise ValueError("Unexpected Platform architecture")
    if not (destination / "lib/apk/db/installed").is_file():
        raise ValueError("Platform release has no APK installed database")
    alpine = values["VERSION_ID"].strip('"')
    if not re.fullmatch(r"3\.\d+\.\d+", alpine):
        raise ValueError(f"Unsupported Alpine version {alpine}")
    return alpine


def docker(work, image, *args):
    return run("docker", "run", "--rm", "--network", "none",
               "-v", f"{work}:/work", image, *args)


def smoke_dependency_defaults(defaults, services, *, test_only):
    """Published pre-transport smoke artifacts have neither bus package.

    Production and a partially selected integrated pair use strict defaults.
    """
    pair = {"k2-hardware-bus", "k2-unlocked-hardware-bus"}
    if not test_only or pair & services.keys():
        return defaults
    selected = dict(defaults)
    selected["k2-unlocked-klipper"] = [
        provider for provider in defaults.get("k2-unlocked-klipper", [])
        if provider not in pair]
    return selected


def transport_activation_layouts(layouts, services):
    """Defer Config hot restart for integrated UART-owner selections.

    Owners can skip feeds; prior feed inventory cannot prove installed state.
    Non-integrated historical selections retain the ordinary Config layout.
    The existing package scope still provisions settings. Integrated Config
    updates remain reboot-required until coordinated triggers are verified.
    """
    pair = {"k2-unlocked-hardware-bus", "k2-hardware-bus"}
    if not pair <= services.keys() or "k2-unlocked-config" not in services:
        return layouts
    selected = dict(layouts)
    config = dict(selected["k2-unlocked-config"])
    config.pop("restart_services", None)
    config["reboot_required"] = True
    selected["k2-unlocked-config"] = config
    return selected


def validate_update_policy(layouts):
    protected = {'networking', 'k2-network', 'k2-dev-wifi'}
    for name, layout in layouts.items():
        if name == 'k2-network' and layout.get('reboot_required') is not True:
            raise ValueError('k2-network updates must declare reboot_required')
        services = set(layout.get('restart_services', []))
        if services & protected:
            raise ValueError(f'{name}: automatic network restarts are not allowed')
        if layout.get('reboot_required', False) and services:
            raise ValueError(f'{name}: reboot-required packages cannot restart services automatically')


def restart_hook(work, name, version, payload, services, *, fail_fast=True, settings_scope=None):
    """Watch a package-private directory so its restart runs after the transaction."""
    if not services and not settings_scope:
        return []
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise ValueError(f"Invalid restart package name: {name}")
    for service in services:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", service):
            raise ValueError(f"Invalid OpenRC service name: {service}")
    if settings_scope and not re.fullmatch(r"[a-z][a-z0-9-]*", settings_scope):
        raise ValueError(f"Invalid settings scope: {settings_scope}")
    provision = (f'k2-application-settings -scope {settings_scope} || exit $?\n'
                 if settings_scope else "")
    marker = Path("usr/share/k2-unlocked/apk-restart") / name
    (payload / marker).mkdir(parents=True)
    (payload / marker / "version").write_text(version + "\n")
    hook = work / "restart-hooks" / name
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        + provision
        + ("command -v rc-service >/dev/null 2>&1 || exit 1\n" if services else "")
        + "status=0\n"
        + "".join(f'rc-service --ifstarted {service} restart || '
                  + ('exit 1\n' if fail_fast else 'status=1\n')
                  for service in services)
        + "exit $status\n"
    )
    return ["--trigger", f"/{marker}", "--script",
            f"trigger:/work/{hook.relative_to(work)}"]


def build_package(work, image, name, version, payload, dependencies, output, services=(),
                  *, architecture=None, license="GPL-3.0-only", origin=SERVICES, fail_fast=True, replaces=(), settings_scope=None):
    args = ["apk", "mkpkg", "--compat", "3.0.0",
            "--info", f"name:{name}", "--info", f"version:{version}",
            "--info", f"arch:{architecture or ARCH}", "--info", f"license:{license}",
            "--info", f"description:K2 Unlocked {name}",
            "--info", f"origin:{origin}", "--files", "/tmp/payload",
            "--output", f"/work/{output.relative_to(work)}"]
    if dependencies:
        args += ["--info", f"depends:{' '.join(dependencies)}"]
    if replaces:
        args += ["--info", f"replaces:{' '.join(replaces)}"]
    args += restart_hook(work, name, version, payload, services, fail_fast=fail_fast, settings_scope=settings_scope)
    # Copy into the container so matching root ownership is encoded in the APK,
    # independently of the CI user's UID. Preserve executable and data modes.
    docker(work, image, "sh", "-ec", """
        mkdir /tmp/payload
        cp -a "$1/." /tmp/payload/
        chown -R 0:0 /tmp/payload
        shift
        exec "$@"
    """, "package", f"/work/{payload.relative_to(work)}", *args)


def index_packages(work, image, folder):
    assets = sorted(folder.glob("*.apk"))
    docker(work, image, "apk", "--allow-untrusted", "mkndx",
           "-o", f"/work/{folder.relative_to(work)}/Packages.adb",
           *(f"/work/{path.relative_to(work)}" for path in assets))

def index_and_validate(work, image, folder, packages, prior_folder=None, *, database=None, reindex=True):
    if reindex:
        index_packages(work, image, folder)
    index = f"/work/{folder.relative_to(work)}/Packages.adb"
    previous = f"/work/{prior_folder.relative_to(work)}/Packages.adb" if prior_folder else ""
    database = database or work / "platform-db"
    expected = database.with_name(database.name + "-expected-packages.txt")
    expected.write_text("".join(f"{name}-{entry['version']}\n" for name, entry in sorted(packages.items())))
    # Only supply our candidate repository and compare the base package inventory.
    docker(work, image, "sh", "-ec", """
        cp -a "$1" /tmp/root
        shift
        apk --root /tmp/root --arch armv7 --repositories-file /dev/null list --installed > /tmp/before
        index="$1"
        previous="$2"
        expected="$3"
        shift 3
        if [ -n "$previous" ]; then
            apk --root /tmp/root --arch armv7 --repositories-file /dev/null \
                --repository "$previous" --allow-untrusted --no-network add --no-scripts $(cat /work/prior-names.txt)
            apk --root /tmp/root --arch armv7 --repositories-file /dev/null \
                --repository "$index" --allow-untrusted --no-network upgrade --no-scripts
            apk --root /tmp/root --arch armv7 --repositories-file /dev/null \
                --repository "$index" --allow-untrusted --no-network add --no-scripts "$@"
        else
            apk --root /tmp/root --arch armv7 --repositories-file /dev/null \
                --repository "$index" --allow-untrusted --no-network add --no-scripts "$@"
        fi
        apk --root /tmp/root --arch armv7 --repositories-file /dev/null list --installed > /tmp/after
        while IFS= read -r line; do
            grep -Fxq "$line" /tmp/after || { echo "Base package changed: $line"; exit 1; }
        done < /tmp/before
        cut -d' ' -f1 /tmp/after | sort > /tmp/after-names
        cut -d' ' -f1 /tmp/before | sort > /tmp/before-names
        comm -13 /tmp/before-names /tmp/after-names > /tmp/new
        diff "$expected" /tmp/new
        for package in "$@"; do
            paths=$(apk --root /tmp/root --arch armv7 --repositories-file /dev/null info -L "$package")
            printf '%s\n' "$paths" | sed '1d; /^$/d' | while IFS= read -r path; do
                owner=$(stat -c '%u:%g' "/tmp/root/$path")
                test "$owner" = 0:0 || { echo "Incorrect APK ownership: $package/$path ($owner)"; exit 1; }
            done
        done
    """, "validate", f"/work/{database.relative_to(work)}", index, previous,
           f"/work/{expected.relative_to(work)}", *sorted(packages))


def package_name(project, service, projects):
    if project == SERVICES:
        if not service:
            raise ValueError("Platform Services dependencies must name a service")
        return service
    if service:
        if any(entry.get("repository") == f"{OWNER}/{project}" and entry.get("package") == service
               for entry in projects.values()):
            return service
        raise ValueError(f"Single-package project cannot name a subpackage: {project}/{service}")
    return projects.get(project, {}).get("package", project)


def resolve_dependencies(config, services, requirements, platform_commit, provider_versions, compare, *,
                         unresolved_platform=None, contains_source=None, projects=None):
    projects = projects or {}
    ancestry = contains_source or contains
    result = {name: {provider: "" for provider in config.get(name, [])} for name in services}
    for requirement in effective_requirements(requirements):
        consumer_repo, _, consumer_tail = requirement["consumer"].partition("/")
        consumer = package_name(consumer_repo, consumer_tail, projects)
        if consumer not in services:
            if consumer_repo == SERVICES and consumer == "k2-dev-wifi":
                continue  # Developer-only service is not part of the production feed.
            raise ValueError(f"Required consumer is absent: {requirement}")
        provider_repo, _, provider = requirement["provider"].partition("/")
        repo = f"{OWNER}/{provider_repo}"
        commit = merged_commit(repo, requirement["pull_request"])
        if provider_repo == PACKAGE_FEED and not provider:
            # Older reviewed metadata used Requires: for Feed deployment prerequisites.
            # Verify the merged prerequisite is present in this tooling revision;
            # the Feed repository itself has no installable APK.
            feed_commit = run("git", "-C", str(Path(__file__).resolve().parents[1]), "rev-parse", "HEAD")
            if not contains(repo, commit, feed_commit):
                raise ValueError(f"{consumer} requires Package Feed PR #{requirement['pull_request']}")
            continue
        if provider_repo == PLATFORM and not provider:
            if unresolved_platform is not None:
                unresolved_platform.append(requirement)
                continue
            if not ancestry(repo, commit, platform_commit):
                raise ValueError(f"{consumer} requires Platform PR #{requirement['pull_request']}")
            continue
        provider = package_name(provider_repo, provider, projects)
        if provider not in services:
            raise ValueError(f"Required provider is absent: {requirement}")
        if not ancestry(repo, commit, services[provider]["source_commit"]):
            raise ValueError(f"{consumer} requires missing service change: {requirement}")
        minimum = provider_versions(provider, commit)
        current = result[consumer].get(provider, "")
        if not current or compare(minimum, current) == ">":
            result[consumer][provider] = minimum
    for name, dependencies in result.items():
        for dependency in dependencies:
            if dependency not in services:
                raise ValueError(f"{name} depends on absent package {dependency}")
    return {
        name: [f"{provider}>={version}" if version else provider
               for provider, version in sorted(dependencies.items())]
        for name, dependencies in result.items()
    }


def dependency_groups(dependencies):
    """Identify mutually dependent packages without deleting their requirements."""
    graph = {name: {value.split(">=", 1)[0] for value in values}
             for name, values in dependencies.items()}

    def reachable(start):
        visited, pending = set(), [start]
        while pending:
            node = pending.pop()
            if node not in visited:
                visited.add(node)
                pending.extend(graph[node] - visited)
        return visited

    reach = {name: reachable(name) for name in graph}
    groups, remaining = [], set(graph)
    while remaining:
        start = min(remaining)
        group = sorted(name for name in reach[start] if start in reach[name])
        remaining.difference_update(group)
        if len(group) > 1 or start in graph[start]:
            groups.append(group)
    return groups


def validate_dependency_groups(work, image, folder, dependencies, database):
    """Prove the APK solver installs every member when one group member is requested."""
    index = f"/work/{folder.relative_to(work)}/Packages.adb"
    for group in dependency_groups(dependencies):
        print(f"Validate coordinated APK group: {', '.join(group)}", flush=True)
        docker(work, image, "sh", "-ec", """
            cp -a "$1" /tmp/root
            index="$2"
            shift 2
            apk --root /tmp/root --arch armv7 --repositories-file /dev/null \
                --repository "$index" --allow-untrusted --no-network add --no-scripts "$1"
            for package in "$@"; do
                apk --root /tmp/root --arch armv7 --repositories-file /dev/null info --exists "$package"
            done
        """, "group", f"/work/{database.relative_to(work)}", index, *group)


def platform_checksums(manifest):
    return manifest.get("compatible_platforms", {
        manifest["platform_version"]: manifest["platform_rootfs_sha256"]
    })


def verify_platform_bases(expected, actual):
    errors = []
    for version, checksum in sorted(expected.items()):
        if version not in actual:
            errors.append(f"Platform {version} is missing (expected {checksum} for rootfs.tar)")
        elif actual[version] != checksum:
            errors.append(f"Platform {version} rootfs SHA-256 changed "
                          f"(expected {checksum}, actual {actual[version]})")
    if errors:
        raise ValueError("Previously validated Platform bases differ from the signed feed.\n" + "\n".join(errors))


def compatible_platforms(releases, platform_version, selected, previous_versions=()):
    major = platform_version.split(".", 1)[0]
    compatible = {
        item["tag_name"][1:]: item for item in releases
        if not item["draft"] and (not item["prerelease"] or item["tag_name"][1:] in previous_versions)
        and item["tag_name"].startswith(f"v{major}.")
        and VERSION.fullmatch(item["tag_name"])
        and any(asset["name"] == "rootfs.tar" for asset in item["assets"])
    }
    compatible[platform_version] = selected
    return compatible


def candidate_platform(selection, work, component_baselines=None):
    from candidate_sources import download_candidate, members, read_json
    import zipfile

    platform = selection['platform']
    version = platform['version']
    repo = f'{OWNER}/{PLATFORM}'
    folder = work / 'platform'
    if 'source' not in platform:
        if platform.get('release_tag') != f'v{version}':
            raise ValueError('Select the exact published Platform tag')
        release = published(repo, platform['release_tag'])
        if release['prerelease'] and selection['channel'] == 'stable':
            raise ValueError('Stable feed Platform baseline must be stable')
        archive = download(repo, release, 'rootfs.tar', folder)
        return release, release_commit(repo, release['tag_name']), archive
    source = platform['source']
    branch = source.get('source_branch', source['branch'])
    if (branch not in {'main', 'develop'} or (selection['channel'] == 'stable' and branch != 'main')):
        raise ValueError('Platform candidate branch differs from the release channel')
    if (selection['channel'] == 'stable' or branch == 'main') and '-' in version:
        raise ValueError('Main Platform candidate baseline must be stable')
    if component_baselines is not None:
        index = json.loads((component_baselines / 'index.json').read_text())
        if index.get('platform') is True:
            from materialize_platform_baseline import load_staged_platform
            load_staged_platform(platform, component_baselines / 'platform', folder)
            return {'tag_name': f'v{version}', 'prerelease': '-' in version}, source['source_commit'], folder / 'rootfs.tar'
    folder.mkdir(parents=True)
    downloaded = download_candidate(source, {'repository': repo}, work / 'platform.zip')
    with zipfile.ZipFile(downloaded) as bundle:
        files = members(bundle)
        from candidate_sources import check_archive_source
        check_archive_source(source, bundle, files)
        manifest = read_json(bundle, files, 'distribution-assets.json')
        if (manifest['schema'] != 1 or manifest['platform_version'] != version
                or manifest['source_revision'] != source['source_commit']):
            raise ValueError('Platform candidate manifest differs from the selection')
        archive = folder / 'rootfs.tar'
        with bundle.open(files['rootfs.tar']) as incoming, archive.open('xb') as output:
            shutil.copyfileobj(incoming, output)
        if digest(archive) != manifest['files']['rootfs.tar']:
            raise ValueError('Platform candidate rootfs checksum mismatch')
    return {'tag_name': f'v{version}', 'prerelease': '-' in version}, source['source_commit'], archive


def candidate_components(selection, projects, work, component_baselines=None):
    from candidate_sources import load_component

    services, requirements, component_releases, payloads = {}, [], {}, {}
    staged = set()
    if component_baselines is not None:
        from component_baseline_inputs import load_staged_component, staged_projects
        staged = staged_projects(component_baselines)
        if not staged <= set(projects):
            raise ValueError('Unknown staged component project')
    for project_name, project in projects.items():
        selected = selection['components'][project_name]
        folder = work / 'component' / project_name
        repo = project['repository']
        if 'release_tag' in selected:
            release = published(repo, selected['release_tag'])
            if release['prerelease'] and selection['channel'] == 'stable':
                raise ValueError('Stable feed component baseline must be stable')
            entries, requires = read_component(repo, release, folder, project)
            tag = release['tag_name']
        else:
            branch = selected.get('source_branch', selected['branch'])
            if (branch not in {'main', 'develop'} or (selection['channel'] == 'stable' and branch != 'main')):
                raise ValueError('Component candidate branch differs from the release channel')
            if project_name in staged:
                entries, requires = load_staged_component(selected, project, component_baselines / project_name, folder)
            else:
                entries, requires = load_component(selected, project, folder)
            manifest_name = 'services-manifest.json' if 'services' in project else 'component-manifest.json'
            tag = json.loads((folder / manifest_name).read_text())['release_tag']
            if branch == 'main' and ('-' in version_from_tag(tag, project)
                                     or any('-' in entry['version'] for entry in entries.values())):
                raise ValueError('Main component candidate baseline must contain stable versions')
            payloads.update({name: folder / entry['asset'] for name, entry in entries.items()})
        if entries.keys() & services.keys():
            raise ValueError('Duplicate candidate package name')
        services.update(entries)
        requirements.extend(requires)
        component_releases[project_name] = tag
    if selection['channel'] == 'stable' and any('-' in entry['version'] for entry in services.values()):
        raise ValueError('Stable feed cannot contain prerelease packages')
    return services, requirements, component_releases, payloads


def configured_requirements(services, config=None):
    """Expand shared package lifecycle requirements into reviewed PR requirements."""
    if config is None:
        path = Path(__file__).resolve().parents[1] / "config/dependencies/defaults.toml"
        config = tomllib.loads(path.read_text())
    return [
        {"consumer": consumer, "provider": provider, "pull_request": row["pull_request"]}
        for row in config.get("required_changes", [])
        for consumer in row["consumers"] if consumer in services
        for provider in row["providers"]
    ]


def validate_required_sources(services, rules, ancestry=contains):
    """Reject component releases predating the flat config path changes."""
    for rule in rules:
        package = rule["package"]
        if package not in services:
            raise ValueError(f"Required component package is absent: {package}")
        source = services[package]
        repo = source["repository"]
        commit = merged_commit(repo, rule["pull_request"])
        if not ancestry(repo, commit, source["source_commit"]):
            raise ValueError(f"{package} requires source PR #{rule['pull_request']}")


def prepare_candidate_inputs(selection, projects, work, component_baselines=None):
    if selection.get('schema_version') != 1 or selection.get('channel') not in {'alpha', 'beta', 'stable'}:
        raise ValueError('Select a valid candidate channel and schema')
    if set(selection['components']) != set(projects):
        raise ValueError('Candidate requires an explicit complete component selection')
    version = selection['platform']['version']
    if not VERSION.fullmatch(version) or version.startswith('v'):
        raise ValueError('Select a valid Platform version')
    if selection['channel'] == 'stable' and '-' in version:
        raise ValueError('Stable feed requires a stable Platform version')
    platform, platform_commit, archive = (candidate_platform(selection, work, component_baselines)
                                          if component_baselines is not None else candidate_platform(selection, work))
    services, requirements, component_releases, payloads = candidate_components(selection, projects, work, component_baselines)
    requirements = requirements + configured_requirements(services)
    sources = {'schema_version': 1,
               'platform': {'version': version, 'source_commit': platform_commit, 'sha256': digest(archive)},
               'packages': services, 'requires': requirements}
    platform_source = selection['platform'].get('source', {})
    if 'source_branch' in platform_source:
        sources['platform']['candidate_source'] = dict(platform_source)
    if selection['channel'] in {'alpha', 'beta'}:
        sources['repository_scope'] = 'platform'
    for key in ('history', 'previous_feed', 'dependency_overrides'):
        if key in selection:
            sources[key] = selection[key]
    return {'platform': platform, 'archive': archive, 'sources': sources,
            'component_releases': component_releases, 'payloads': payloads}


def approved_candidate_dependencies(plan_record, sources, approved_digest):
    if not isinstance(plan_record, dict) or not isinstance(plan_record.get('dependencies'), dict):
        raise ValueError('Expected a complete approved dependency plan')
    canonical = json.dumps(plan_record, sort_keys=True, separators=(',', ':')).encode()
    source_bytes = json.dumps(sources, sort_keys=True, separators=(',', ':')).encode()
    if (not re.fullmatch(r'[0-9a-f]{64}', approved_digest or '')
            or hashlib.sha256(canonical).hexdigest() != approved_digest
            or plan_record.get('schema_version') != 1 or plan_record.get('sources') != sources
            or plan_record.get('sources_sha256') != hashlib.sha256(source_bytes).hexdigest()):
        raise ValueError('Dependency approval differs from the selected candidate inputs')
    dependencies = plan_record['dependencies']
    if set(dependencies) != set(sources['packages']) or any(
            not isinstance(values, list) or any(not isinstance(value, str) for value in values)
            for values in dependencies.values()):
        raise ValueError('Approved dependency inventory differs from candidate packages')
    return dependencies


def validate_component_tags(tags, projects):
    for name, tag in tags.items():
        if name not in projects:
            raise ValueError(f'Unknown component project: {name}')
        version_from_tag(tag, projects[name])


def build_feed(platform_version, service_tag, output, previous_bundle=None, *, test_alpine=None,
               component_tags=None, selected_projects=None, candidate_selection=None,
               approved_plan=None, approved_digest=None, builder_image=None, component_baselines=None,
               previous_source_commit=None):
    candidate = candidate_selection is not None
    if candidate and (test_alpine or service_tag or component_tags or selected_projects):
        raise ValueError('Candidate mode uses the complete explicit selection and its approved baseline')
    if candidate and previous_bundle and not candidate_selection.get('previous_feed'):
        raise ValueError('A local candidate baseline must be part of the approved selection')
    if component_baselines is not None and not candidate:
        raise ValueError('Staged component inputs require candidate mode')
    if not candidate and (approved_plan is not None or approved_digest):
        raise ValueError('Dependency approval options require candidate mode')
    if candidate and (approved_plan is None or not approved_digest):
        raise ValueError('Candidate APK preparation requires dependency approval')
    if builder_image and not re.fullmatch(r'(?:docker.io/library/)?alpine@sha256:[0-9a-f]{64}', builder_image):
        raise ValueError('Select a pinned Alpine builder image')
    test_only = test_alpine is not None
    if test_only:
        if platform_version or previous_bundle or not re.fullmatch(r"3\.\d+\.\d+", test_alpine):
            raise ValueError("Test-only mode needs an Alpine version and no Platform or prior feed")
    elif not platform_version or not VERSION.fullmatch(platform_version) or platform_version.startswith("v"):
        raise ValueError("Platform version must match K2_PLATFORM_VERSION")
    root = Path(__file__).resolve().parents[1]
    projects = tomllib.loads((root / "config/projects.toml").read_text())["projects"]
    if component_tags is not None and not isinstance(component_tags, dict):
        raise ValueError("Component tags must be a project-to-tag JSON object")
    component_tags = dict(component_tags or {})
    validate_component_tags(component_tags, projects)
    if service_tag:
        component_tags[SERVICES] = service_tag
    if selected_projects is None:
        selected_projects = [SERVICES] if test_only and not component_tags.keys() - {SERVICES} else list(projects)
    if not test_only and set(selected_projects) != set(projects):
        raise ValueError("Production feed requires all configured projects")
    if (SERVICES not in selected_projects or not set(selected_projects) <= projects.keys()
            or not component_tags.keys() <= set(selected_projects)):
        raise ValueError("Unknown or unselected component project")
    dependency_config = tomllib.loads((root / "config/dependencies/defaults.toml").read_text())
    defaults = dependency_config["requires"]
    layouts = tomllib.loads((root / "config/package-layouts.toml").read_text())["packages"]
    validate_update_policy(layouts)
    platform_repo = f"{OWNER}/{PLATFORM}"
    platform = None if test_only or candidate else published(platform_repo, f"v{platform_version}")
    major = None if test_only else platform_version.split(".", 1)[0]
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as directory, ThreadPoolExecutor(max_workers=2) as workers:
        work = Path(directory)
        prepared = None
        candidate_dependencies = None
        if candidate:
            if candidate_selection['platform']['version'] != platform_version:
                raise ValueError('Candidate Platform version differs from the request')
            options = {'component_baselines': component_baselines} if component_baselines is not None else {}
            prepared = prepare_candidate_inputs(candidate_selection, projects, work, **options)
            platform = prepared['platform']
            candidate_dependencies = approved_candidate_dependencies(
                approved_plan, prepared['sources'], approved_digest)
        if test_only:
            alpine = test_alpine
        elif candidate:
            archive = prepared['archive']
            alpine = platform_database(archive, work / 'platform-db', platform_version)
        else:
            archive = download(platform_repo, platform, "rootfs.tar", work / "platform")
            alpine = platform_database(archive, work / "platform-db", platform_version)
        platforms = {} if test_only else {
            platform_version: {"database": work / "platform-db", "rootfs_sha256": digest(archive)}
        }
        image = builder_image or f"alpine:{alpine}"
        run("docker", "pull", image)
        image = run("docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", image)
        if not re.fullmatch(r"(?:docker.io/library/)?alpine@sha256:[0-9a-f]{64}", image):
            raise ValueError("Unable to pin Alpine builder image")
        if test_only:
            (work / "platform-db").mkdir()
            docker(work, image, "sh", "-ec", """
                mkdir /tmp/root
                apk --root /tmp/root --arch armv7 --initdb --repositories-file /dev/null add --no-scripts
                cp -a /tmp/root/lib /tmp/root/etc /work/platform-db/
                chown -R "$1:$2" /work/platform-db
            """, "test-root", str(os.getuid()), str(os.getgid()))
        services = {}
        requirements = []
        history = {}
        component_releases = {}
        if candidate:
            services = prepared['sources']['packages']
            requirements = prepared['sources']['requires']
            component_releases = prepared['component_releases']
            history = {entry['repository']: [services] for entry in services.values()}
        for project_name in ([] if candidate else selected_projects):
            project = projects[project_name]
            repo = project["repository"]
            manifest_name = "services-manifest.json" if "services" in project else "component-manifest.json"
            prefix = project.get("tag_prefix", "")
            component = published(repo, component_tags.get(project_name), prefix=prefix)
            component_releases[project_name] = component["tag_name"]
            entries, current_requirements = read_component(repo, component, work / "component" / project_name, project,
                                                           historical=test_only)
            if entries.keys() & services.keys():
                raise ValueError(f"Duplicate package name in {project_name}")
            services.update(entries)
            requirements.extend(current_requirements)
            # Reviewed metadata is cumulative. Earlier manifests identify the
            # minimum provider version, but cannot override an intentional edit
            # to the currently reviewed requirement list.
            selected_source = release_commit(repo, component["tag_name"])
            history.setdefault(repo, []).append(entries)
            for prior in releases(repo):
                if (prior["draft"] or prior["prerelease"] or not prior["tag_name"].startswith(prefix)
                        or prior["tag_name"] == component["tag_name"]
                        or not any(item["name"] == manifest_name for item in prior["assets"])):
                    continue
                tag = prior["tag_name"]
                if not contains(repo, release_commit(repo, tag), selected_source):
                    continue
                prior_entries, _ = read_component(
                    repo, prior, work / "history" / project_name / tag, project, historical=True)
                history[repo].append(prior_entries)
        if not candidate:
            requirements.extend(configured_requirements(services))
        if not set(services) <= layouts.keys():
            raise ValueError("Missing package installation layout")

        def compare(left, right):
            return docker(work, image, "apk", "version", "--test", left, right)

        candidate_ancestry = None
        if candidate:
            from candidate_sources import release_source_contains
            candidate_ancestry = release_source_contains
        if not test_only:
            validate_required_sources(services, dependency_config.get("required_sources", []),
                                      candidate_ancestry if candidate else contains)

        def provider_versions(provider, commit):
            repo = services[provider]["repository"]
            candidates = {
                apk_version(item[provider]["version"]) + "-r0"
                for item in history[repo] if provider in item
                and (candidate_ancestry or contains)(repo, commit, item[provider]["source_commit"])
            }
            if not candidates:
                raise ValueError(f"No published provider version for {provider}")
            ordered = sorted(candidates)
            minimum = ordered[0]
            for version in ordered[1:]:
                if compare(version, minimum) == "<":
                    minimum = version
            return minimum

        unresolved_platform = [] if test_only else None
        platform_commit = (prepared["sources"]["platform"]["source_commit"] if candidate else
                           None if test_only else release_commit(platform_repo, platform["tag_name"]))
        selected_defaults = smoke_dependency_defaults(defaults, services, test_only=test_only)
        dependencies = candidate_dependencies if candidate else resolve_dependencies(selected_defaults, services, requirements,
                                            platform_commit, provider_versions, compare,
                                            unresolved_platform=unresolved_platform, projects=projects)
        if candidate and candidate_selection.get('previous_feed'):
            previous = candidate_selection['previous_feed']
            if previous_bundle is None:
                from read_previous_feed import read_previous
                previous_bundle = read_previous(previous, work / 'previous/apk-feed.tar.gz')
            elif digest(previous_bundle) != previous['sha256']:
                raise ValueError('Local prior feed checksum differs from the approved baseline')
        prior_release = None
        if not test_only and not candidate and previous_bundle is None:
            feed_repo = f"{OWNER}/k2-unlocked-package-feed"
            pattern = re.compile(rf"platform-{major}\.[0-9]+\.[0-9]+(?:-[a-z]+\.?[0-9]*)?-feed-([1-9][0-9]*)")
            prior_releases = [item for item in releases(feed_repo)
                              if not item["draft"] and pattern.fullmatch(item["tag_name"])]
            if prior_releases:
                prior_release = max(prior_releases, key=lambda item: int(pattern.fullmatch(item["tag_name"])[1]))
                previous_bundle = download(feed_repo, prior_release, "apk-feed.tar.gz", work / "previous")
        prior_manifest = None
        prior_compatible = {}
        prior_same_major = True
        if previous_bundle:
            with tarfile.open(previous_bundle) as stream:
                stream.extractall(work / "prior", filter="data")
            prior_manifest = json.loads((work / "prior/manifest.json").read_text())
            if not prior_manifest.get("signed") or prior_manifest.get("test_only"):
                raise ValueError("Expected a previously signed production feed")
            prior_same_major = prior_manifest["platform_version"].split(".", 1)[0] == major
            if prior_same_major:
                prior_compatible = platform_checksums(prior_manifest)
        scoped_platform = candidate and prepared['sources'].get('repository_scope') == 'platform'
        compatible = {} if test_only or scoped_platform else compatible_platforms(
            releases(platform_repo), platform_version, platform, prior_compatible)
        # A previous stable or prerelease base may still be a draft, hidden from
        # the read-only build token. Recheck staged bytes against the approved feed.
        if candidate and not scoped_platform and component_baselines is not None:
            staged_root = component_baselines / 'platform-compatibility'
            if staged_root.is_dir():
                from materialize_prior_platforms import staged_base
                for version, checksum in prior_compatible.items():
                    if version == platform_version or not (staged_root / version).is_dir():
                        continue
                    archive, commit = staged_base(staged_root, version, checksum)
                    resolve_dependencies(defaults, services, requirements, commit,
                                         provider_versions, compare,
                                         contains_source=candidate_ancestry, projects=projects)
                    database = work / 'platform-dbs' / version
                    database.parent.mkdir(exist_ok=True)
                    platform_database(archive, database, version)
                    platforms[version] = {'database': database, 'rootfs_sha256': digest(archive)}
        for version, release in compatible.items():
            if version in platforms:
                continue
            # A major-channel update is installable on every supported published base.
            resolve_dependencies(defaults, services, requirements,
                                 release_commit(platform_repo, release["tag_name"]),
                                 provider_versions, compare,
                                 contains_source=candidate_ancestry, projects=projects)
            other = download(platform_repo, release, "rootfs.tar", work / "platforms" / version)
            database = work / "platform-dbs" / version
            database.parent.mkdir(exist_ok=True)
            platform_database(other, database, version)
            platforms[version] = {"database": database, "rootfs_sha256": digest(other)}
        folder = work / "bundle" / ARCH
        folder.mkdir(parents=True)
        packages = {}
        prior_packages = {}
        prior_folder = None
        if prior_manifest is not None:
            if not scoped_platform:
                verify_platform_bases(prior_compatible, {v: base["rootfs_sha256"] for v, base in platforms.items()})
            prior_packages = prior_manifest["packages"]
            prior_folder = work / "prior" / ARCH
            if digest(prior_folder / "Packages.adb") != prior_manifest["index_sha256"]:
                raise ValueError("Previous feed index checksum mismatch")
            if prior_same_major and not set(prior_packages) <= set(services):
                raise ValueError("Candidate cannot remove previously published packages")
            (work / "prior-names.txt").write_text(" ".join(sorted(prior_packages)))
            for entry in prior_packages.values():
                if Path(entry["asset"]).name != entry["asset"] or digest(prior_folder / entry["asset"]) != entry["sha256"]:
                    raise ValueError("Previous feed package checksum mismatch")
        layouts = transport_activation_layouts(layouts, services)
        validate_update_policy(layouts)
        (work / "payload").mkdir()

        def package(name, service, package_version, inputs):
            repo = service["repository"]
            asset = f"{name}-{package_version}.apk"
            if candidate and name in prepared['payloads']:
                archive = prepared['payloads'][name]
            else:
                aggregate_tag = component_releases.get(SERVICES) if repo == f"{OWNER}/{SERVICES}" else None
                archive = published_payload(repo, service, work / "sources" / name, aggregate_tag)
            payload = work / "payload" / name
            install_payload(archive, payload, layouts[name])
            write_component_version(payload, layouts[name], name, service["version"], package_version)
            write_settings_manifest(payload, layouts[name])
            build_package(work, image, name, package_version, payload, dependencies[name], folder / asset,
                          layouts[name].get("restart_services", []),
                          architecture=service["architecture"], license=service["license"],
                          origin=repo.split("/")[-1],
                          fail_fast=layouts[name].get("restart_fail_fast", True),
                          settings_scope=layouts[name].get("settings_scope"),
                          replaces=layouts[name].get("replaces", []))
            return {"version": package_version, "asset": asset,
                    "sha256": digest(folder / asset), "inputs": inputs,
                    "source_repository": repo, "source_release": service["release_tag"],
                    "source_commit": service["source_commit"],
                    "reboot_required": layouts[name].get("reboot_required", False)}

        builds = {}
        current_recipe = Recipe(Path(__file__).read_bytes())
        legacy_recipe = None
        legacy_checked = False
        for name, service in services.items():
            version = apk_version(service["version"])
            repo = service["repository"]
            inputs = {"source_sha256": service["sha256"], "dependencies": dependencies[name],
                      "architecture": service["architecture"], "license": service["license"],
                      "source_repository": repo, "component_version": service["version"],
                      "version": version, "recipe": current_recipe.fingerprint(layouts[name]), "builder": image,
                      "layout": layouts[name]}
            prior = prior_packages.get(name, {})
            old_inputs = prior.get("inputs", {})
            if (not legacy_checked and LEGACY.fullmatch(old_inputs.get("recipe", ""))
                    and old_inputs.get("recipe") != current_recipe.digest
                    and all(old_inputs.get(key) == inputs.get(key)
                            for key in (set(old_inputs) | set(inputs)) - {"recipe"})):
                legacy_checked = True
                prior_source = ((candidate_selection or {}).get("previous_feed") or {}).get("source", {})
                revision = (prior_source.get("source_commit")
                            if prior_source.get("repository") == f"{OWNER}/{PACKAGE_FEED}" else None)
                previous_selection = (candidate_selection or {}).get("previous_feed")
                if not revision and previous_selection and not prior_source:
                    # The trusted previous-feed retrieval job can see untagged drafts.
                    # Direct callers can resolve a release-only baseline themselves.
                    revision = previous_source_commit or prior_feed_release_source(previous_selection)
                if not revision and prior_release:
                    revision = release_commit(f"{OWNER}/{PACKAGE_FEED}", prior_release["tag_name"])
                if revision:
                    if not re.fullmatch(r"[0-9a-f]{40}", revision):
                        raise ValueError("Previous feed recipe requires an exact source commit")
                    record = github_json("api", f"repos/{OWNER}/{PACKAGE_FEED}/contents/scripts/build_feed.py?ref={revision}")
                    if record.get("encoding") != "base64":
                        raise ValueError("Previous feed recipe is unavailable at the approved source")
                    legacy_recipe = Recipe(base64.b64decode(record["content"]))
            if reusable(prior, inputs, current_recipe, legacy_recipe):
                asset = prior["asset"]
                source = work / "prior" / ARCH / asset
                if digest(source) != prior["sha256"]:
                    raise ValueError(f"Prior APK checksum mismatch: {asset}")
                shutil.copyfile(source, folder / asset)
                packages[name] = {**prior, "inputs": inputs}
                continue
            revision = 0
            if prior:
                previous_version = prior["version"]
                if docker(work, image, "apk", "version", "--test", version + "-r0", previous_version) == "<":
                    if prior["inputs"]["version"] != version:
                        raise ValueError(f"Refusing to downgrade {name} from {previous_version}")
                if prior["inputs"]["version"] == version:
                    revision = int(previous_version.rsplit("-r", 1)[1]) + 1
            package_version = f"{version}-r{revision}"
            builds[name] = workers.submit(package, name, service, package_version, inputs)
        for name, build in builds.items():
            packages[name] = build.result()
        index_packages(work, image, folder)

        def validate_base(database):
            print(f"Validate APK feed against {database.relative_to(work)}", flush=True)
            index_and_validate(work, image, folder, packages, database=database, reindex=False)
            validate_dependency_groups(work, image, folder, dependencies, database)
            if prior_folder and prior_same_major:
                index_and_validate(work, image, folder, packages, prior_folder, database=database, reindex=False)

        databases = [entry["database"] for entry in platforms.values()] or [work / "platform-db"]
        for _ in workers.map(validate_base, databases):
            pass
        manifest = {"schema_version": 1, "platform_version": platform_version, "architecture": ARCH,
                    "alpine_version": alpine, "builder_image": image,
                    "component_releases": component_releases, "component_release": component_releases[SERVICES],
                    "packages": packages,
                    "index_sha256": digest(folder / "Packages.adb")}
        if test_only:
            for name, entry in sorted(packages.items()):
                required = [dependency.split(">=")[0] for dependency in entry["inputs"]["dependencies"]]
                if not required:
                    continue
                docker(work, image, "sh", "-ec", """
                    mkdir /tmp/root
                    apk --root /tmp/root --arch armv7 --initdb --repositories-file /dev/null \
                        --repository /work/bundle/armv7/Packages.adb --allow-untrusted \
                        --no-network add --no-scripts "$1"
                    shift
                    for dependency in "$@"; do
                        apk --root /tmp/root --arch armv7 --repositories-file /dev/null info --exists "$dependency"
                    done
                """, "dependency-check", name, *required)
            manifest.update(test_only=True, unresolved_platform_requirements=unresolved_platform)
            print(f"Test-only feed: {len(packages)} APKs installed; Platform compatibility not evaluated.", flush=True)
        else:
            manifest.update(platform_release=platform["tag_name"],
                            platform_rootfs_sha256=digest(work / "platform/rootfs.tar"),
                            platform_major=int(major),
                            compatible_platforms={version: entry["rootfs_sha256"]
                                                  for version, entry in platforms.items()})
        if scoped_platform:
            manifest.update(schema_version=2, repository_scope='platform')
        if candidate:
            manifest.update(candidate_channel=candidate_selection['channel'],
                            approved_dependencies_sha256=approved_digest,
                            candidate_sources=prepared['sources'])
        (work / "bundle/manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
        with tarfile.open(output, "w:gz") as stream:
            stream.add(work / "bundle/manifest.json", arcname="manifest.json")
            stream.add(folder, arcname=ARCH)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--platform-version")
    mode.add_argument("--test-alpine", help="Build a test-only bundle using an isolated empty APK database")
    parser.add_argument("--service-tag")
    parser.add_argument("--component-tags", type=json.loads, default={}, help="JSON project-to-tag overrides")
    parser.add_argument("--projects", nargs="+", help="Test-only project inventory")
    parser.add_argument("--previous-bundle", type=Path)
    parser.add_argument("--previous-source-commit", help="Exact verified legacy feed release source")
    parser.add_argument('--candidate-selection', type=Path)
    parser.add_argument('--approved-plan', type=Path)
    parser.add_argument('--approved-digest')
    parser.add_argument('--component-baselines', type=Path)
    parser.add_argument('--builder-image', help='Pinned Alpine image selected before dependency review')
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build_feed(args.platform_version, args.service_tag, args.output, args.previous_bundle,
               test_alpine=args.test_alpine, component_tags=args.component_tags, selected_projects=args.projects,
               candidate_selection=json.loads(args.candidate_selection.read_text()) if args.candidate_selection else None,
               approved_plan=json.loads(args.approved_plan.read_text()) if args.approved_plan else None,
               approved_digest=args.approved_digest, builder_image=args.builder_image, component_baselines=args.component_baselines,
               previous_source_commit=args.previous_source_commit)
