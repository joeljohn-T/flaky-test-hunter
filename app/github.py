import base64
import io
import re
import time
import zipfile

import httpx
import jwt

from . import config


def _private_key() -> bytes:
    if config.PRIVATE_KEY:
        return config.PRIVATE_KEY.replace("\\n", "\n").encode()
    with open(config.PRIVATE_KEY_PATH, "rb") as f:
        return f.read()


def _app_jwt() -> str:
    now = int(time.time())
    return jwt.encode({"iat": now - 60, "exp": now + 9 * 60, "iss": config.GITHUB_APP_ID},
                      _private_key(), algorithm="RS256")


def select_artifacts(artifacts: list[dict], attempt_started_at: str | None) -> list[dict]:
    """Artifacts that may hold test reports of THIS run attempt.

    The artifact name must match ARTIFACT_NAME_PATTERN and fit in MAX_ARTIFACT_BYTES. Artifacts
    created before this attempt started belong to an earlier attempt (when only failed jobs
    are re-run, the other jobs' artifacts are carried over), so they are excluded."""
    pattern = re.compile(config.ARTIFACT_NAME_PATTERN)
    out = []
    for a in artifacts:
        if a.get("expired") or not pattern.search(a.get("name", "")):
            continue
        if a.get("size_in_bytes", 0) > config.MAX_ARTIFACT_BYTES:
            continue
        if attempt_started_at and a.get("created_at") and a["created_at"] < attempt_started_at:
            continue  # both are UTC ISO-8601 strings from GitHub, so they compare correctly
        out.append(a)
    return out


def artifact_stem(name: str, attempt: int) -> str:
    """'junit-py3.12-2' on attempt 2 -> 'junit-py3.12', so a leg keeps its name across re-runs."""
    return name.removesuffix(f"-{attempt}")


def reports_from_zip(content: bytes, artifact_name: str, attempt: int) -> list[tuple[str, bytes]]:
    """(variant, xml) for every XML file in a downloaded artifact archive."""
    out = []
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        xmls = [i for i in zf.infolist() if i.filename.lower().endswith(".xml")
                and i.file_size <= config.MAX_REPORT_BYTES]
        stem = artifact_stem(artifact_name, attempt)
        for info in xmls:
            variant = stem if len(xmls) == 1 else f"{stem}/{info.filename}"
            out.append((variant, zf.read(info)))
    return out


def installation_token(client: httpx.Client, installation_id: int) -> str:
    r = client.post(
        f"{config.GITHUB_API}/app/installations/{installation_id}/access_tokens",
        headers={"Authorization": f"Bearer {_app_jwt()}", "Accept": "application/vnd.github+json"},
    )
    r.raise_for_status()
    return r.json()["token"]


class RepoAPI:
    """Thin wrapper around the REST calls the worker needs, scoped to one repo."""

    def __init__(self, client: httpx.Client, token: str, repo: str):
        self.c, self.repo = client, repo
        self.h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                  "X-GitHub-Api-Version": "2022-11-28"}

    def _url(self, path: str) -> str:
        return f"{config.GITHUB_API}/repos/{self.repo}{path}"

    def get(self, path: str, **kw) -> httpx.Response:
        return self.c.get(self._url(path), headers=self.h, **kw)

    def _ok(self, r: httpx.Response) -> dict:
        r.raise_for_status()
        return r.json() if r.content else {}

    # --- artifacts -----------------------------------------------------------
    def list_artifacts(self, run_id: int) -> list[dict]:
        arts: list[dict] = []
        for page in range(1, 11):
            d = self._ok(self.get(f"/actions/runs/{run_id}/artifacts", params={"per_page": 100, "page": page}))
            arts += d.get("artifacts", [])
            if len(arts) >= d.get("total_count", 0) or not d.get("artifacts"):
                break
        return arts

    def junit_reports_for_run(self, run_id: int, attempt: int,
                              attempt_started_at: str | None) -> list[tuple[str, bytes]]:
        """Return (variant, xml) for every JUnit report this run attempt uploaded."""
        reports: list[tuple[str, bytes]] = []
        for art in select_artifacts(self.list_artifacts(run_id), attempt_started_at):
            z = self.c.get(art["archive_download_url"], headers=self.h, follow_redirects=True)
            z.raise_for_status()
            reports += reports_from_zip(z.content, art["name"], attempt)
        return reports

    def tree_paths(self, sha: str) -> set[str] | None:
        """Every file path in the repo at `sha`, or None if the tree is too big to list."""
        d = self._ok(self.get(f"/git/trees/{sha}", params={"recursive": "1"}))
        if d.get("truncated"):
            return None
        return {e["path"] for e in d.get("tree", []) if e.get("type") == "blob"}

    # --- pull requests & comments -------------------------------------------
    def open_prs_for_commit(self, sha: str) -> list[int]:
        r = self.get(f"/commits/{sha}/pulls")
        if r.status_code in (404, 422):
            return []
        return [p["number"] for p in self._ok(r) if p.get("state") == "open"]

    def create_comment(self, pr: int, body: str) -> int:
        r = self.c.post(self._url(f"/issues/{pr}/comments"), headers=self.h, json={"body": body})
        return self._ok(r)["id"]

    def update_comment(self, comment_id: int, body: str) -> bool:
        r = self.c.patch(self._url(f"/issues/comments/{comment_id}"), headers=self.h, json={"body": body})
        if r.status_code == 404:
            return False
        self._ok(r)
        return True

    # --- contents / branches / PRs (quarantine) ------------------------------
    def get_file(self, path: str, ref: str) -> tuple[str, str] | None:
        r = self.get(f"/contents/{path}", params={"ref": ref})
        if r.status_code == 404:
            return None
        d = self._ok(r)
        if isinstance(d, list) or d.get("type") != "file":
            return None
        return base64.b64decode(d["content"]).decode("utf-8"), d["sha"]

    def branch_sha(self, branch: str) -> str:
        return self._ok(self.get(f"/git/ref/heads/{branch}"))["object"]["sha"]

    def create_branch(self, name: str, sha: str) -> None:
        self._ok(self.c.post(self._url("/git/refs"), headers=self.h,
                             json={"ref": f"refs/heads/{name}", "sha": sha}))

    def put_file(self, path: str, branch: str, content: str, blob_sha: str, message: str) -> None:
        self._ok(self.c.put(self._url(f"/contents/{path}"), headers=self.h, json={
            "message": message, "branch": branch, "sha": blob_sha,
            "content": base64.b64encode(content.encode()).decode()}))

    def create_pr(self, head: str, base: str, title: str, body: str) -> str:
        r = self.c.post(self._url("/pulls"), headers=self.h,
                        json={"head": head, "base": base, "title": title, "body": body})
        return self._ok(r)["html_url"]

    def delete_branch(self, name: str) -> None:
        self.c.delete(self._url(f"/git/refs/heads/{name}"), headers=self.h)
