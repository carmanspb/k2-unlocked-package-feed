"""Separate exact repository release tags from numeric package versions."""

import re

VERSION = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-(?:alpha|beta|pre|rc)\.?[1-9][0-9]*)?')
PREFIX = re.compile(r'(?:v|[a-z][a-z0-9-]*v)')


def tag_prefix(project='v'):
    prefix = project.get('tag_prefix', 'v') if isinstance(project, dict) else project
    if not isinstance(prefix, str) or not PREFIX.fullmatch(prefix):
        raise ValueError('Invalid release tag prefix')
    return prefix


def version_from_tag(tag, project='v', *, allow_legacy=True):
    prefix = tag_prefix(project)
    prefixes = [prefix] + (['v'] if allow_legacy and prefix != 'v' else [])
    if isinstance(tag, str):
        for candidate in prefixes:
            if tag.startswith(candidate) and VERSION.fullmatch(tag[len(candidate):]):
                return tag[len(candidate):]
    raise ValueError('Release tag differs from its configured prefix or semantic version')


def package_version(value):
    # Legacy manifests sometimes stored a leading v in the package field.
    if not isinstance(value, str):
        raise ValueError('Expected a numeric package version')
    version = value.removeprefix('v')
    if not VERSION.fullmatch(version):
        raise ValueError('Expected a numeric package version')
    return version


def release_family(tag):
    """Limit prior releases to the same model when a repository owns multiple tags."""
    match = re.match(r'([a-z][a-z0-9-]*-v)(?=[0-9])', tag)
    return match[1] if match else ''
