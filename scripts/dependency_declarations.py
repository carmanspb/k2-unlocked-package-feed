"""Resolve explicitly corrected legacy collection dependency declarations."""

import re

SERVICES = 'k2-unlocked-platform-services'
SERVICE = re.compile(re.escape(SERVICES) + r'/[a-z0-9]+(?:-[a-z0-9]+)*')


def effective_requirements(requirements):
    """Discard a bare Services declaration only when its exact correction exists.

    Preserve all well-formed requirements and unresolved malformed declarations.
    The resolver must still validate the corrected package, PR, and source.
    """
    def matches(old, new):
        return old == new or (old == SERVICES and SERVICE.fullmatch(new))

    def superseded(row):
        if SERVICES not in (row['consumer'], row['provider']):
            return False
        return any(
            other['pull_request'] == row['pull_request']
            and SERVICES not in (other['consumer'], other['provider'])
            and matches(row['consumer'], other['consumer'])
            and matches(row['provider'], other['provider'])
            for other in requirements
        )

    return [row for row in requirements if not superseded(row)]
