"""Check a backfill scan against what the scanned project itself says about its tests.

A real repository has no ground truth, so precision and recall cannot be measured there. What
can be checked is whether the project's own maintainers treat each flagged test as flaky:

  marker   the test's source at the default branch HEAD carries @pytest.mark.flaky, or a
           skip/xfail decorator whose text mentions flakiness
  issue    an issue or PR whose title says flaky/flake/intermittent AND names this test
  commit   a commit subject that says flaky/flake/intermittent AND names this test

"Names this test" means the function name as a whole word, and if the title names a .py file,
it must be this test's file; and if the issue body, the PR's changed files or the commit's
changed files name any test files, this test's file must be among them. Catch-all issues and
same-named tests in other modules don't count.

    GH_TOKEN=... python -m scripts.upstream_evidence scans/dask-distributed.json \
        --out scans/dask-distributed-evidence.json

Read-only, uses the search API (30 requests/minute), and never prints the token.
"""
import argparse
import ast
import json
import logging
import os
import re
import sys
import time

import httpx

from app import config, quarantine

log = logging.getLogger("evidence")
FLAKY_WORDS = re.compile(r"(?i)flak|intermittent|sporadic|unstable|random(ly)? fail")


class GitHub:
    def __init__(self, token: str):
        self.c = httpx.Client(timeout=60)
        self.h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                  "X-GitHub-Api-Version": "2022-11-28"}

    def get(self, path: str, search: bool = False, accept: str | None = None, **kw) -> httpx.Response:
        headers = {**self.h, "Accept": accept} if accept else self.h
        for attempt in range(6):
            if search:
                time.sleep(2.1)  # stay under 30 search requests per minute
            r = self.c.get(config.GITHUB_API + path, headers=headers, **kw)
            if r.status_code in (403, 429) and (r.headers.get("x-ratelimit-remaining") == "0"
                                                or "retry-after" in r.headers):
                wait = int(r.headers.get("retry-after") or 0) or \
                    max(0, int(r.headers.get("x-ratelimit-reset", time.time() + 60)) - int(time.time()))
                log.warning("rate limited; sleeping %ds", wait + 2)
                time.sleep(wait + 2)
                continue
            if r.status_code >= 500:
                time.sleep(2 ** attempt)
                continue
            return r
        return r


def func_name(test_id: str) -> str:
    """'pkg.tests.test_x::test_y[param-1]' -> 'test_y'."""
    return test_id.rsplit("::", 1)[-1].split("[", 1)[0]


def module_file(test_id: str) -> str:
    """'pkg.tests.test_x::test_y' or 'pkg.tests.test_x.TestC::test_y' -> 'test_x.py'."""
    parts = test_id.rsplit("::", 1)[0].split(".")
    mods = [p for p in parts if p.startswith("test")]  # "tests" (a folder) comes first
    return (mods[-1] if mods else parts[-1]) + ".py"


def names_this_test(text: str, name: str, file: str) -> bool:
    """True when `text` (an issue title or commit subject) names this very test: the function
    name as a whole word, and if a .py file is named, it is this test's file. A title about a
    same-named test in another module, or a catch-all issue, does not count."""
    if not re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text):
        return False
    files = {f.rsplit("/", 1)[-1] for f in re.findall(r"[\w./-]+\.py", text)}
    return not files or file in files


def test_files(paths) -> set[str]:
    return {f.rsplit("/", 1)[-1] for f in paths if f.rsplit("/", 1)[-1].startswith("test")}


def about_this_file(gh: GitHub, repo: str, file: str, issue: dict | None = None,
                    commit: dict | None = None) -> bool:
    """Second check for a match whose title names no file: the issue body, the PR's changed
    files or the commit's changed files must not point only at OTHER test files."""
    if issue is not None:
        body = gh.get(f"/repos/{repo}/issues/{issue['number']}").json().get("body") or ""
        named = test_files(re.findall(r"[\w./-]+\.py", body))
        if issue["is_pr"]:
            files = gh.get(f"/repos/{repo}/pulls/{issue['number']}/files", params={"per_page": 100}).json()
            named |= test_files(f["filename"] for f in files)
    else:
        files = gh.get(f"/repos/{repo}/commits/{commit['sha']}").json().get("files", [])
        named = test_files(f["filename"] for f in files)
    return not named or file in named


def marker_at_head(gh: GitHub, repo: str, ref: str, paths: set[str] | None, test_id: str,
                   cache: dict) -> tuple[str | None, list[str]]:
    """(file path, decorators that mark the test as flaky / skipped for flakiness)."""
    for relpath, classes, func in quarantine.locate_candidates(test_id):
        for path in quarantine.match_paths(relpath, paths):
            if path not in cache:
                r = gh.get(f"/repos/{repo}/contents/{path}", params={"ref": ref},
                           accept="application/vnd.github.raw+json")
                cache[path] = r.text if r.status_code == 200 else None
            src = cache[path]
            if src is None:
                continue
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            node = quarantine._find(tree.body, classes, func)
            if node is None:
                continue
            decos = [ast.get_source_segment(src, d) or "" for d in node.decorator_list]
            marks = [d for d in decos if "flaky" in d
                     or (re.search(r"skip|xfail", d) and FLAKY_WORDS.search(d))]
            return path, marks
    return None, []


def search_issues(gh: GitHub, repo: str, name: str) -> list[dict]:
    r = gh.get("/search/issues", search=True,
               params={"q": f'repo:{repo} "{name}"', "per_page": 100})
    if r.status_code != 200:
        log.warning("issue search failed for %s: %s", name, r.status_code)
        return []
    return [{"number": i["number"], "title": i["title"], "state": i["state"], "url": i["html_url"],
             "is_pr": "pull_request" in i, "created_at": i["created_at"]}
            for i in r.json().get("items", [])]


def search_commits(gh: GitHub, repo: str, name: str) -> list[dict]:
    r = gh.get("/search/commits", search=True, params={"q": f'repo:{repo} "{name}"', "per_page": 100})
    if r.status_code != 200:
        log.warning("commit search failed for %s: %s", name, r.status_code)
        return []
    return [{"sha": c["sha"][:10], "message": c["commit"]["message"].splitlines()[0],
             "full_message": c["commit"]["message"], "date": c["commit"]["committer"]["date"],
             "url": c["html_url"]} for c in r.json().get("items", [])]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("scan", help="JSON written by scripts.backfill --out")
    p.add_argument("--out")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        sys.exit("set GH_TOKEN")
    with open(a.scan, encoding="utf-8") as fh:
        scan = json.load(fh)
    repo = scan["repo"]
    gh = GitHub(token)
    info = gh.get(f"/repos/{repo}").json()
    ref = info["default_branch"]
    head = gh.get(f"/repos/{repo}/commits/{ref}").json()["sha"]
    tree = gh.get(f"/repos/{repo}/git/trees/{head}", params={"recursive": "1"}).json()
    paths = None if tree.get("truncated") else {e["path"] for e in tree["tree"] if e["type"] == "blob"}

    cache: dict = {}
    by_name: dict[str, tuple[list, list]] = {}
    rows = []
    for f in scan["flaky_tests"]:
        name = func_name(f["test_id"])
        if name not in by_name:
            by_name[name] = (search_issues(gh, repo, name), search_commits(gh, repo, name))
        issues, commits = by_name[name]
        path, marks = marker_at_head(gh, repo, head, paths, f["test_id"], cache)
        file = module_file(f["test_id"])
        flaky_issues = [i for i in issues if FLAKY_WORDS.search(i["title"])
                        and names_this_test(i["title"], name, file)
                        and about_this_file(gh, repo, file, issue=i)]
        flaky_commits = [c for c in commits if FLAKY_WORDS.search(c["message"])
                         and names_this_test(c["message"], name, file)
                         and about_this_file(gh, repo, file, commit=c)]
        row = {**f, "file": path, "head_markers": marks, "flaky_issues": flaky_issues,
               "flaky_commits": [{k: v for k, v in c.items() if k != "full_message"} for c in flaky_commits],
               "other_issue_mentions": len(issues) - len(flaky_issues),
               "loose_flaky_mentions": sum(1 for i in issues if FLAKY_WORDS.search(i["title"]))
                                       - len(flaky_issues),
               "corroborated": bool(marks or flaky_issues or flaky_commits)}
        rows.append(row)
        log.info("%s: markers=%d flaky_issues=%d flaky_commits=%d", f["test_id"], len(marks),
                 len(flaky_issues), len(flaky_commits))

    out = {"repo": repo, "head": head, "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "rule": "marker at HEAD, or a flaky-worded issue/PR title or commit subject naming this test "
            "(whole-word function name; if a .py file is named it must be this test's file; if the "
            "issue body, PR diff or commit diff names test files, this test's file must be one)",
           "flagged": len(rows), "corroborated": sum(r["corroborated"] for r in rows), "tests": rows}
    print(f"\n{out['corroborated']}/{out['flagged']} flagged tests are treated as flaky upstream "
          f"(marker at {head[:7]}, flaky issue/PR, or flaky commit)\n")
    for r in rows:
        ev = []
        if r["head_markers"]:
            ev.append("marker: " + "; ".join(m.replace("\n", " ")[:60] for m in r["head_markers"]))
        ev += [f"#{i['number']} {i['title'][:60]}" for i in r["flaky_issues"][:3]]
        ev += [f"{c['sha'][:7]} {c['message'][:60]}" for c in r["flaky_commits"][:2]]
        print(f"{r['severity']:.3f} {r['failures']}/{r['runs']} {r['test_id']}")
        for e in ev or ["(no upstream evidence found)"]:
            print(f"        {e}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=2)


if __name__ == "__main__":
    main()
