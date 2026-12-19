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
from release_tags import release_family

TEMPLATE = Path(__file__).with_name("template.md")
CATEGORIES = {
    "breaking": "🚨 Breaking Changes",
    "feat": "✨ New Features",
    "perf": "⚡ Improvements",
    "fix": "🐛 Bug Fixes",
}
HEADING = re.compile(r"^## (.+?)\s*$")
COMMIT_HEADER = re.compile(r"^(?P<kind>[a-z]+)(?:\([^)\r\n]+\))?(?P<breaking>!)?:\s+(?P<title>.+)$")
INTERNAL_TYPES = {"ci", "docs", "test", "chore", "build", "style", "refactor", "repo", "maint", "deps", "revert"}
BREAKING_FOOTER = re.compile(r"^BREAKING[ -]CHANGE:", re.MULTILINE)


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


def previous_tag(repository, source, tag=""):
    releases = github_rows(f"repos/{repository}/releases?per_page=100")
    prefix = release_family(tag)
    # A stable promotion summarizes the whole cycle. Prerelease notes compare
    # against the preceding candidate on the same channel, including drafts.
    channel = re.search(r"-(alpha|beta)\.[0-9]+$", tag)
    for release in sorted(releases, key=lambda row: row.get("published_at") or row["created_at"], reverse=True):
        name = release["tag_name"]
        if name == tag or release_family(name) != prefix or not re.fullmatch(
                rf"{re.escape(prefix or 'v')}[0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta)\.[0-9]+)?", name):
            continue
        if release["prerelease"]:
            if not channel or not re.search(rf"-{channel[1]}\.[0-9]+$", name):
                continue
        elif release["draft"]:
            continue
        if release["draft"]:
            revision = release["target_commitish"]
            if not re.fullmatch(r"[0-9a-f]{40}", revision):
                continue
            # A draft can outlive the refs that made its source fetchable.
            available = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"],
                stdout=subprocess.DEVNULL,
                check=False,
            )
            if available.returncode == 1:
                continue
            available.check_returncode()
            baseline = baseline_commit(Path.cwd(), revision, source)
            if baseline:
                return baseline
        elif ancestor(name, source):
            return name
    return ""


def render(template, pulls, repository, tag, starting_tag, highlights=""):
    sections = {m.group(1): [] for line in template.splitlines() if (m := HEADING.match(line))}
    if set(sections) != {"Highlights", *CATEGORIES.values()}:
        raise ValueError("Release note template does not match its categories")
    if highlights.strip():
        sections["Highlights"].append(highlights.strip())
    for pr in sorted(pulls, key=lambda p: p["number"]):
        title = " ".join(pr["title"].splitlines())
        header = COMMIT_HEADER.fullmatch(title)
        breaking = BREAKING_FOOTER.search(pr.get("body") or "")
        if breaking or (header and header["breaking"]):
            kind = "breaking"
        elif header and header["kind"] in INTERNAL_TYPES:
            continue
        elif header and header["kind"] in CATEGORIES:
            kind = header["kind"]
        else:
            # Historical titles without a conventional category belong to Features.
            kind = "feat"
        text = header["title"] if header and (header["kind"] in CATEGORIES or kind == "breaking") else title
        sections[CATEGORIES[kind]].append("- " + text)
    parts = [(f"## {heading}\n\n" + "\n".join(lines)).rstrip()
             for heading, lines in sections.items()]
    base = f"https://github.com/{repository}"
    url = (f"{base}/compare/{quote(starting_tag, safe='')}...{quote(tag, safe='')}"
           if starting_tag else f"{base}/commits/{quote(tag, safe='')}")
    parts.extend(["---", f"**Full Changelog**: {url}"])
    return "\n\n".join(parts) + "\n"


MODEL_NOTES = {
    "failed-print-v": ("models/failed_print", "Failed-print monitoring checks chamber images during printing. "
                       "The model estimates the probability of a failure and does not identify its type. "
                       "Export checks cover K2 Plus sample images only. Detection accuracy on a printer remains unverified."),
    "bed-debris-v": ("models/bed_debris", "The bed-debris model checks for obstructions as the K2 Plus bed rises."),
}


def generate(repository, source, tag, starting_tag, highlights):
    if not re.fullmatch(r"[0-9a-f]{40}", source):
        raise ValueError("Expected exact source commit SHA")
    automatic = not starting_tag
    starting_tag = starting_tag or previous_tag(repository, source, tag)
    baseline = starting_tag
    if starting_tag and not (automatic and re.fullmatch(r"[0-9a-f]{40}", starting_tag)):
        if not ancestor(starting_tag, source):
            raise ValueError(f"Previous release {starting_tag} has no equivalent released baseline in the release source")
        baseline = f"refs/tags/{starting_tag}"
    revision = f"{baseline}..{source}" if baseline else source
    commits = set(run("git", "rev-list", revision).splitlines())
    pulls = [pr for pr in github_rows(f"repos/{repository}/pulls?state=closed&per_page=100")
             if pr["merged_at"] and pr["merge_commit_sha"] in commits]
    model = MODEL_NOTES.get(release_family(tag))
    if model:
        directory, summary = model
        if directory == "models/failed_print":
            path = "docs/failed-print-release-notes.md"
            if run("git", "ls-tree", "--name-only", source, "--", path):
                summary += f" [Known limitations and fixture results](https://github.com/{repository}/blob/{source}/{path}#known-limitation)"
        highlights = highlights or summary
        # Both models live in the same repository. Compare each merged change
        # with its first parent so unrelated model PRs cannot leak into notes.
        pulls = [pr for pr in pulls if run("git", "show", "--format=", "--diff-merges=first-parent",
                                           "--name-only",
                                           pr["merge_commit_sha"], "--", directory)]
    return render(TEMPLATE.read_text(), pulls, repository, tag, starting_tag, highlights)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repository", "source", "version"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--starting-tag", default="")
    parser.add_argument("--highlights", default="")
    args = parser.parse_args()
    print(generate(args.repository, args.source, args.version, args.starting_tag, args.highlights), end="")
