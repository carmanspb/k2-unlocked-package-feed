"""Validate PR metadata without checking out or running PR code."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from collect_release_requirements import requirements

FLUIDD = "carmanspb/k2-unlocked-fluidd"
TITLE = re.compile(
    r"(?P<type>feat|fix|perf|build|refactor|chore|ci|docs|test|style|repo|maint|deps|revert|types|i18n)"
    r"(?:\([a-zA-Z0-9][a-zA-Z0-9._/-]*\))?!?: \S.*"
)
CONTEXT = "PR metadata"
PROJECTS = Path(__file__).resolve().parents[1] / "config/projects.toml"


def github(*args):
    return subprocess.check_output(["gh", "api", *args], text=True)


def validate(repository, pr, projects, provider):
    title = TITLE.fullmatch(pr["title"])
    if not title or (title["type"] in {"i18n", "types"} and repository != FLUIDD):
        raise ValueError("Use a conventional PR title such as fix(wizard): Restore Wi-Fi progress.")

    for consumer, dependency, number in requirements(repository, pr["number"], pr["body"]):
        for endpoint in (consumer, dependency):
            project, _, package = endpoint.partition("/")
            if project not in projects:
                raise ValueError(f"Unknown APK project in requirement: {project}")
            config = projects[project]
            services = config.get("services", [])
            if services and package not in services:
                raise ValueError(f"Name a package for {project}. Valid packages: {', '.join(services)}.")
            if not services and package and not any(
                    row["repository"] == config["repository"] and row.get("package") == package
                    for row in projects.values()):
                raise ValueError(f"Unknown APK package: {endpoint}")
        upstream = projects[dependency.split("/")[0]]["repository"]
        try:
            provider(upstream, number)
        except subprocess.CalledProcessError as error:
            raise ValueError(f"Could not verify required PR {upstream}#{number}.") from error


def status(repository, head, state, description):
    # Read-only PR jobs report their own conclusion on GitHub's merge ref.
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        return
    github(
        "--method", "POST", f"repos/{repository}/statuses/{head}",
        "-f", f"context={CONTEXT}", "-f", f"state={state}",
        "-f", f"description={description}",
        "-f", f"target_url={os.environ['GITHUB_SERVER_URL']}/{repository}/actions/runs/{os.environ['GITHUB_RUN_ID']}",
    )


def main():
    repository = os.environ["GITHUB_REPOSITORY"]
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    endpoint = f"repos/{repository}/pulls/{int(event['number'])}"
    pr = json.loads(github(endpoint))
    if pr["state"] != "open":
        return 0

    head = pr["head"]["sha"]
    status(repository, head, "pending", "Validating PR title and release requirements")
    projects = tomllib.loads(PROJECTS.read_text())["projects"]
    try:
        validate(repository, pr, projects, lambda repo, number: github(f"repos/{repo}/pulls/{number}"))
    except ValueError as error:
        print(error, file=sys.stderr)
        status(repository, head, "failure", str(error)[:140])
        return 1

    status(repository, head, "success", "PR title and release requirements are valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
