"""Isolate throwaway Git repositories from the invoking checkout and config."""

import os
from unittest.mock import patch


def fixture_git_env(environ=None):
    # Git's -C/cwd do not override inherited repository, index, object or
    # config selectors. Keep ordinary test environment, but no Git override.
    env = {key: value for key, value in (os.environ if environ is None else environ).items()
           if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_SYSTEM=os.devnull)
    return env


def isolate_git_fixture(test):
    # Some tests invoke the real release helpers/actions, which themselves
    # spawn Git. Scope the environment to the whole fixture and restore it
    # even on setup failure; do not change the production helper's behavior.
    isolation = patch.dict(os.environ, fixture_git_env(), clear=True)
    isolation.start()
    test.addCleanup(isolation.stop)
