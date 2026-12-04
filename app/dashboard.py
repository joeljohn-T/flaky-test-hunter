from html import escape


def _dur(s: float) -> str:
    s = int(round(s))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}h {m}m" if h else (f"{m}m {sec}s" if m else f"{sec}s")


def _q(pr: str | None) -> str:
    if pr is None:
        return '<span class="muted">Not quarantined</span>'
    if pr == "unlocatable":
        return '<span class="tag warn">⚠ Source not found</span>'
    if not pr:
        return '<span class="tag">⏳ Opening PR</span>'
    return f'<a class="tag ok" href="{escape(pr)}">⏸ Quarantine PR</a>'


CSS = """
:root{--bg:#f7f7f5;--card:#fff;--ink:#1d1d1b;--muted:#6b6b66;--line:#e4e4e0;--accent:#2b5fd9;
--ok:#1f7a4d;--warn:#9a5b00}
@media(prefers-color-scheme:dark){:root{--bg:#151514;--card:#1f1f1d;--ink:#ecebe6;--muted:#a3a29b;
--line:#33332f;--accent:#8fb0ff;--ok:#6fcf9c;--warn:#f0b35a}}
*{box-sizing:border-box}body{margin:0;font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;
background:var(--bg);color:var(--ink)}main{max-width:1100px;margin:0 auto;padding:32px 20px}
h1{font-size:22px;margin:0 0 4px}p.sub{color:var(--muted);margin:0 0 24px}
form{margin:0 0 24px}select{font:inherit;padding:6px 8px;border:1px solid var(--line);border-radius:6px;
background:var(--card);color:var(--ink)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin-bottom:28px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px}
.tile .k{color:var(--muted);font-size:13px}.tile .v{font-size:28px;font-weight:600;margin:4px 0;
font-variant-numeric:tabular-nums}.tile .d{color:var(--muted);font-size:12.5px}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);
border-radius:10px;overflow:hidden}th,td{padding:9px 12px;border-bottom:1px solid var(--line);text-align:left}
th{font-size:12.5px;color:var(--muted);font-weight:600}td.n{text-align:right;font-variant-numeric:tabular-nums}
th.n{text-align:right}tr:last-child td{border-bottom:0}code{font-size:13px}
.muted{color:var(--muted)}.tag{font-size:13px;white-space:nowrap}.tag.ok{color:var(--ok)}.tag.warn{color:var(--warn)}
a{color:var(--accent)}.empty{padding:24px;text-align:center;color:var(--muted)}
"""


def render(repos: list[str], s: dict | None) -> str:
    opts = "".join(f'<option value="{escape(r)}"{" selected" if s and r == s["repo"] else ""}>'
                   f'{escape(r)}</option>' for r in repos)
    if s is None:
        body = '<div class="empty">No CI data received yet. Install the App on a repository and let a workflow run.</div>'
    else:
        tiles = [
            ("Flake rate", f'{s["flake_rate"]:.1%}',
             f'{s["flaky_only_failed_attempts"]} of {s["run_attempts"]} run attempts failed only on known flakes'),
            ("CI time wasted", _dur(s["ci_seconds_wasted"]),
             f'of {_dur(s["ci_seconds_total"])} total CI time, spent on flaky-only failures'),
            ("Flaky tests", str(len(s["flaky_tests"])),
             f'of {s["tests_seen"]} tests seen across {s["commits"]} commits'),
            ("Quarantined", str(s["quarantined"]), "tests with a quarantine PR opened"),
        ]
        tile_html = "".join(f'<div class="tile"><div class="k">{k}</div><div class="v">{v}</div>'
                            f'<div class="d">{escape(d)}</div></div>' for k, v, d in tiles)
        rows = "".join(
            f'<tr><td><code>{escape(f["test_id"])}</code></td><td class="n">{f["failures"]}/{f["runs"]}</td>'
            f'<td class="n">{f["failure_rate"]:.1%}</td><td class="n">{f["flip_commits"]}</td>'
            f'<td class="n">{f["severity"]:.3f}</td><td class="n">{_dur(f["failed_seconds"])}</td>'
            f'<td>{_q(f["quarantine_pr"])}</td></tr>' for f in s["flaky_tests"])
        table = (
            '<table><thead><tr><th>Test</th><th class="n">Failed / runs</th><th class="n">Failure rate</th>'
            '<th class="n">Same-commit flips</th><th class="n" title="95% Wilson lower bound">Severity</th>'
            '<th class="n">Time in failures</th><th>Status</th></tr></thead><tbody>'
            + (rows or '<tr><td colspan="7" class="empty">No flaky tests detected yet.</td></tr>')
            + "</tbody></table>")
        note = (f'<p class="muted" style="font-size:13px">{s["outage_attempts_excluded"]} run attempt(s) '
                'looked like infrastructure outages (several tests failed together and all passed on '
                're-run) and were left out of these statistics.</p>') if s["outage_attempts_excluded"] else ""
        body = (f'<div class="tiles">{tile_html}</div><h2 style="font-size:16px">Flaky tests, most severe first</h2>'
                f'{table}{note}')
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Flaky Test Hunter</title>
<style>{CSS}</style></head><body><main><h1>Flaky Test Hunter</h1>
<p class="sub">Tests that passed and failed on the same commit, ranked by the lower bound of the
95% Wilson interval on their failure rate.</p>
<form method="get"><label>Repository <select name="repo" onchange="this.form.submit()">{opts}</select></label></form>
{body}</main></body></html>"""
