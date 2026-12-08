"""Render the common K2 Unlocked release notes from merged pull requests."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from release_history import baseline_commit

TEMPLATE = Path(__file__).with_name("template.md")
CATEGORIES = {
    "breaking-change": "🚨 Breaking Changes",
    "feature": "✨ New Features",
    "enhancement": "⚡ Improvements",
    "bug": "🐛 Bug Fixes",
}
EXCLUDED = {"documentation", "repository", "ci", "testing", "refactoring",
            "dependencies", "maintenance", "skip-changelog"}
HEADING = re.compile(r"^## (.+?)\s*$")
COMMIT_PREFIX = re.compile(r"^[a-z]+(?:\([^)\r\n]+\))?!?:\s+")


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def github_rows(endpoint):
    return [json.loads(line) for line in
            run("gh", "api", "--paginate", endpoint, "--jq", ".[] | @json").splitlines()]


def ancestor(tag, source):
    try:
        commit = run("git", "rev-parse", f"refs/tags/{tag}^{{commit}}")
    except subprocess.CalledProcessError:
        return False
    return baseline_commit(Path.cwd(), commit, source) is not None


def previous_tag(repository, source):
    releases = github_rows(f"repos/{repository}/releases?per_page=100")
    stable = [r for r in releases if not r["draft"] and not r["prerelease"]]
    for release in sorted(stable, key=lambda row: row["published_at"], reverse=True):
        if ancestor(release["tag_name"], source):
            return release["tag_name"]
    return ""


def render(template, pulls, repository, tag, starting_tag, highlights=""):
    sections = {m.group(1): [] for line in template.splitlines() if (m := HEADING.match(line))}
    if set(sections) != {"Highlights", *CATEGORIES.values()}:
        raise ValueError("Release note template does not match its categories")
    if highlights.strip():
        sections["Highlights"].append(highlights.strip())
    for pr in sorted(pulls, key=lambda p: p["number"]):
        labels = {label["name"] for label in pr["labels"]}
        if EXCLUDED & labels:
            continue
        for category, heading in CATEGORIES.items():
            if category in labels:
                title = " ".join(pr["title"].splitlines())
                sections[heading].append("- " + COMMIT_PREFIX.sub("", title, count=1))
                break
    parts = [f"## {heading}\n\n" + "\n".join(lines)
             for heading, lines in sections.items() if lines]
    base = f"https://github.com/{repository}"
    url = (f"{base}/compare/{quote(starting_tag, safe='')}...{quote(tag, safe='')}"
           if starting_tag else f"{base}/commits/{quote(tag, safe='')}")
    parts.extend(["---", f"**Full Changelog**: {url}"])
    return "\n\n".join(parts) + "\n"


def generate(repository, source, tag, starting_tag, highlights):
    if not re.fullmatch(r"[0-9a-f]{40}", source):
        raise ValueError("Expected exact source commit SHA")
    starting_tag = starting_tag or previous_tag(repository, source)
    if starting_tag and not ancestor(starting_tag, source):
        raise ValueError(f"Previous release {starting_tag} has no equivalent released baseline in the release source")
    revision = f"refs/tags/{starting_tag}..{source}" if starting_tag else source
    commits = set(run("git", "rev-list", revision).splitlines())
    pulls = [pr for pr in github_rows(f"repos/{repository}/pulls?state=closed&per_page=100")
             if pr["merged_at"] and pr["merge_commit_sha"] in commits]
    return render(TEMPLATE.read_text(), pulls, repository, tag, starting_tag, highlights)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repository", "source", "version"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--starting-tag", default="")
    parser.add_argument("--highlights", default="")
    args = parser.parse_args()
    print(generate(args.repository, args.source, args.version, args.starting_tag, args.highlights), end="")
