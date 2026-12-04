import io
import zipfile

from app import config
from app.github import artifact_stem, reports_from_zip, select_artifacts


def art(name, created="2026-01-01T10:05:00Z", size=1000, expired=False):
    return {"name": name, "created_at": created, "size_in_bytes": size, "expired": expired}


def test_select_artifacts_filters_name_size_expiry_and_previous_attempts():
    arts = [art("junit-py3.12"), art("test-results-windows"), art("coverage-html"),
            art("junit-old", created="2026-01-01T09:00:00Z"), art("junit-expired", expired=True),
            art("junit-huge", size=config.MAX_ARTIFACT_BYTES + 1), art("pytest-report")]
    names = [a["name"] for a in select_artifacts(arts, "2026-01-01T10:00:00Z")]
    assert names == ["junit-py3.12", "test-results-windows", "pytest-report"]


def test_select_artifacts_without_attempt_start_keeps_all_matching():
    assert len(select_artifacts([art("junit-1", created="2000-01-01T00:00:00Z")], None)) == 1


def test_artifact_stem_strips_only_the_attempt_suffix():
    assert artifact_stem("junit-2", 2) == "junit"
    assert artifact_stem("junit-py3.12-2", 2) == "junit-py3.12"
    assert artifact_stem("junit-py3.12", 2) == "junit-py3.12"


def make_zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_reports_from_zip_single_report_uses_artifact_stem_as_variant():
    blob = make_zip({"pytest.xml": "<testsuite/>", "stdout.log": "x"})
    assert reports_from_zip(blob, "junit-linux-2", 2) == [("junit-linux", b"<testsuite/>")]


def test_reports_from_zip_several_reports_get_one_variant_each():
    blob = make_zip({"a/TEST-1.xml": "<a/>", "b/TEST-2.XML": "<b/>"})
    assert sorted(v for v, _ in reports_from_zip(blob, "surefire", 1)) ==         ["surefire/a/TEST-1.xml", "surefire/b/TEST-2.XML"]
