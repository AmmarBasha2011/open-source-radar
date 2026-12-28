"""Post the week's freshest beginner issues as a Discussion.

Run every Monday by .github/workflows/weekly-digest.yml, after the morning refresh. Picks up to PICKS
beginner issues opened in the last week, at most one per project, from projects that merge outside
pull requests, and posts them in the Announcements category so people watching the repository get them.

    GITHUB_TOKEN=... python3 scripts/weekly_digest.py [--dry-run]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re

from radar import ISSUES_PATH, SITE_URL, GitHub

PICKS = 10
MAX_COMMENTS = 2
MIN_MERGE_RATE = 0.3
REPO = os.environ.get("GITHUB_REPOSITORY", "TanbirRamim/open-source-radar")  # the repository this runs in
CATEGORY = "Announcements"
# Titles bots and empty templates leave behind; they make a poor first impression in a digest.
BOT_TITLES = re.compile(r"link checker report|dependency dashboard|renovate|broken links?", re.IGNORECASE)


def readable_title(title: str) -> bool:
    # Collapse the gaps tags leave mid-title, or "Fix [a] [b] [c] [d] typo" would pass on spaces alone.
    words = " ".join(re.sub(r"\[[^\]]*\]", " ", title).split())
    return len(words) >= 12 and not BOT_TITLES.search(title)


MAX_TITLE = 90


def shorten(title: str) -> str:
    # A 170-character title wraps over three lines and buries the project name. Cut at a word
    # boundary; the link still opens the full issue.
    title = " ".join(title.split())
    if len(title) <= MAX_TITLE:
        return title
    cut = title[: MAX_TITLE - 1]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,;:-(") + "…"


def escape(title: str) -> str:
    # Backslashes first so the ones added below aren't doubled. A backtick would open a code span
    # that swallows the closing bracket, so it gets escaped along with the brackets. A "<" would
    # start raw HTML that GitHub strips, so "Support <details> tags" would lose a word.
    escaped = title.replace("\\", "\\\\")
    return re.sub(r"([\[\]`<])", r"\\\1", escaped)


def merges_outside_prs(repo: dict) -> bool:
    stats = repo.get("external_prs") or {}
    rate = stats.get("merge_rate")
    # Unknown (search failed or no data) is fine; a project that merges almost none is not.
    return rate is None or rate >= MIN_MERGE_RATE


def pick(payload: dict, today: dt.date) -> list[dict]:
    since = (today - dt.timedelta(days=7)).isoformat()
    repositories = payload["repositories"]
    candidates = [
        issue
        for issue in payload["issues"]
        if issue["level"] == "beginner"
        and issue["created"] >= since
        and issue["comments"] <= MAX_COMMENTS
        and not issue.get("closed_pr")
        and readable_title(issue["title"])
        and merges_outside_prs(repositories[issue["repo"]])
    ]
    candidates.sort(
        key=lambda issue: (
            -repositories[issue["repo"]]["stars"],
            issue["repo"],
            -dt.date.fromisoformat(issue["created"]).toordinal(),
            # Same day: the higher number was opened later.
            -issue["number"],
        )
    )
    picks, seen = [], set()
    for issue in candidates:
        if issue["repo"] in seen:
            continue
        seen.add(issue["repo"])
        picks.append(issue)
        if len(picks) == PICKS:
            break
    return picks


def render(picks: list[dict], payload: dict, today: dt.date) -> tuple[str, str]:
    title = f"Fresh beginner issues, week of {today.isoformat()}"
    lines = [
        "New this week, labeled for beginners, few comments so far, from projects that merge pull requests "
        "from outside contributors:",
        "",
    ]
    for issue in picks:
        repo = payload["repositories"][issue["repo"]]
        label = escape(shorten(issue["title"]))
        lines.append(
            f"- [{label}]({issue['url']}) in **{issue['repo']}** ({repo['language'] or 'mixed'}, "
            f"{repo['stars']:,} stars)"
        )
    lines += [
        "",
        f"Check the issue is still free before you start. More on the [website]({SITE_URL}), filtered by "
        "language and topic. Watch this repository (Custom → Discussions) to get this list every Monday.",
    ]
    return title, "\n".join(lines)


def discussion_target(github: GitHub) -> tuple[str, str]:
    """Return the repository id and the category id the digest posts into.

    Both ids belong to one repository, so they are read from the repository this runs in rather than
    hard-coded: a fork that kept the upstream ids asked GitHub to post into a repository it has no
    write access to, and the mutation came back null with no explanation.
    """
    owner, _, name = REPO.partition("/")
    query = (
        "query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) {"
        " id hasDiscussionsEnabled discussionCategories(first: 20) { nodes { id name } } } }"
    )
    result = github._request(
        "POST", "https://api.github.com/graphql", {"query": query, "variables": {"owner": owner, "name": name}}
    )
    repository = (result.get("data") or {}).get("repository") or {}
    if not repository:
        raise SystemExit(f"{REPO} was not found, so the digest has nowhere to post: {result.get('errors')}")
    if not repository.get("hasDiscussionsEnabled"):
        raise SystemExit(f"Discussions are disabled on {REPO}, so the digest has no category to post in.")
    categories = (repository.get("discussionCategories") or {}).get("nodes") or []
    for node in categories:
        if (node.get("name") or "").lower() == CATEGORY.lower():
            return repository["id"], node["id"]
    names = ", ".join(node.get("name") or "?" for node in categories) or "none"
    raise SystemExit(f"{REPO} has no {CATEGORY} discussion category (found: {names}).")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print the post instead of creating it")
    args = parser.parse_args(argv)
    payload = json.loads(ISSUES_PATH.read_text(encoding="utf-8"))
    today = dt.date.today()
    picks = pick(payload, today)
    if not picks:
        print("no fresh beginner issues this week, nothing posted")
        return 0
    title, body = render(picks, payload, today)
    if args.dry_run:
        print(f"{title}\n\n{body}")
        return 0
    github = GitHub(os.environ.get("GITHUB_TOKEN", ""))
    mutation = (
        "mutation($repo: ID!, $category: ID!, $title: String!, $body: String!) {"
        " createDiscussion(input: {repositoryId: $repo, categoryId: $category, title: $title, body: $body})"
        " { discussion { url } } }"
    )
    repository_id, category_id = discussion_target(github)
    variables = {"repo": repository_id, "category": category_id, "title": title, "body": body}
    result = github._request("POST", "https://api.github.com/graphql", {"query": mutation, "variables": variables})
    discussion = ((result.get("data") or {}).get("createDiscussion") or {}).get("discussion")
    if not discussion:
        raise SystemExit(f"createDiscussion returned no discussion: {result.get('errors')}")
    print(discussion["url"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
