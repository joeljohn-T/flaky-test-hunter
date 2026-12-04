import base64
import io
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
    def junit_files_for_run(self, run_id: int, attempt: int) -> list[bytes]:
        """Return every *.xml inside the run's `junit-<attempt>` artifact."""
        arts = self._ok(self.get(f"/actions/runs/{run_id}/artifacts", params={"per_page": 100}))
        xmls: list[bytes] = []
        for art in arts.get("artifacts", []):
            if art.get("expired") or art["name"] != f"junit-{attempt}":
                continue
            z = self.c.get(art["archive_download_url"], headers=self.h, follow_redirects=True)
            z.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
                xmls += [zf.read(n) for n in zf.namelist() if n.lower().endswith(".xml")]
        return xmls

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
