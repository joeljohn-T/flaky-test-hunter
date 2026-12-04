import ast

from app.quarantine import MARKER_TAG, add_skip_marker, locate_candidates


def test_locate_candidates_module_and_class():
    assert list(locate_candidates("tests.test_a.TestX::test_m[1-2]")) == [
        ("tests/test_a/TestX.py", [], "test_m"),
        ("tests/test_a.py", ["TestX"], "test_m"),
        ("tests.py", ["test_a", "TestX"], "test_m"),
    ]
    assert list(locate_candidates("no_separator")) == []


def test_marks_top_level_function_and_adds_import():
    src = '"""doc"""\nimport random\n\n\ndef test_a():\n    assert random.random() > 0.3\n'
    out = add_skip_marker(src, [], "test_a", f"{MARKER_TAG}: x")
    assert out.splitlines()[1] == "import pytest"
    assert "    " not in out.split("@pytest.mark.skip")[0].splitlines()[-1]
    assert "@pytest.mark.skip(reason='quarantined by flaky-test-hunter: x')\ndef test_a():" in out
    ast.parse(out)


def test_marks_method_with_existing_decorator_and_import():
    src = ("import pytest\n\nclass TestX:\n    @pytest.mark.slow\n    def test_m(self):\n        pass\n"
           "    def test_other(self):\n        pass\n")
    out = add_skip_marker(src, ["TestX"], "test_m", MARKER_TAG)
    assert out.count("import pytest") == 1
    assert "    @pytest.mark.skip(reason='quarantined by flaky-test-hunter')\n    @pytest.mark.slow" in out


def test_idempotent_and_missing():
    src = "def test_a():\n    pass\n"
    once = add_skip_marker(src, [], "test_a", MARKER_TAG)
    assert add_skip_marker(once, [], "test_a", MARKER_TAG) is None
    assert add_skip_marker(src, [], "test_nope", MARKER_TAG) is None
    assert add_skip_marker(src, ["Missing"], "test_a", MARKER_TAG) is None


def test_preserves_crlf():
    out = add_skip_marker("def test_a():\r\n    pass\r\n", [], "test_a", MARKER_TAG)
    assert "\n" not in out.replace("\r\n", "")


def test_match_paths_finds_tests_under_a_subfolder_rootdir():
    from app.quarantine import match_paths
    paths = {"backend/tests/test_a.py", "tests/test_a.py", "other/xtests/test_a.py", "README.md"}
    assert match_paths("tests/test_a.py", paths) == ["tests/test_a.py", "backend/tests/test_a.py"]
    assert match_paths("tests/test_zzz.py", paths) == []
    assert match_paths("tests/test_a.py", None) == ["tests/test_a.py"]
