"""Pure helpers that turn a JUnit test id into a source edit adding a pytest skip marker.

pytest --junitxml writes classname="pkg.test_mod.TestClass" name="test_x[param]", which we
store as "pkg.test_mod.TestClass::test_x[param]". The module path and class chain are
ambiguous from the dotted name alone, so we yield every split and let the caller try them.
"""
import ast
from collections.abc import Iterator

MARKER_TAG = "quarantined by flaky-test-hunter"


def locate_candidates(test_id: str) -> Iterator[tuple[str, list[str], str]]:
    """Yield (file_path, class_chain, function_name), most specific path first."""
    if "::" not in test_id:
        return
    classname, name = test_id.rsplit("::", 1)
    func = name.split("[", 1)[0]
    parts = [p for p in classname.split(".") if p]
    for k in range(len(parts), 0, -1):
        yield "/".join(parts[:k]) + ".py", parts[k:], func


def match_paths(relpath: str, paths: set[str] | None) -> list[str]:
    """Repo files that `relpath` can refer to. pytest names modules relative to its rootdir,
    which may be a subfolder (e.g. "tests/test_a.py" can live at "backend/tests/test_a.py").
    With no file listing available, fall back to the path as-is."""
    if paths is None:
        return [relpath]
    hits = [p for p in paths if p == relpath or p.endswith("/" + relpath)]
    return sorted(hits, key=lambda p: (p.count("/"), p))


def _find(body: list[ast.stmt], classes: list[str], func: str):
    for cls in classes:
        node = next((n for n in body if isinstance(n, ast.ClassDef) and n.name == cls), None)
        if node is None:
            return None
        body = node.body
    return next((n for n in body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func), None)


def _imports_pytest(tree: ast.Module) -> bool:
    for n in tree.body:
        if isinstance(n, ast.Import) and any(a.name == "pytest" and a.asname is None for a in n.names):
            return True
    return False


def _import_insert_line(tree: ast.Module) -> int:
    """0-based line index where `import pytest` can go: after docstring and __future__ imports."""
    for i, n in enumerate(tree.body):
        if i == 0 and isinstance(n, ast.Expr) and isinstance(getattr(n, "value", None), ast.Constant) \
                and isinstance(n.value.value, str):
            continue
        if isinstance(n, ast.ImportFrom) and n.module == "__future__":
            continue
        first = n.decorator_list[0].lineno if getattr(n, "decorator_list", None) else n.lineno
        return first - 1
    return 0


def add_skip_marker(source: str, classes: list[str], func: str, reason: str) -> str | None:
    """Return `source` with @pytest.mark.skip on the target test, or None if the test
    was not found or is already quarantined."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    node = _find(tree.body, classes, func)
    if node is None:
        return None
    if any(MARKER_TAG in (ast.get_source_segment(source, d) or "") for d in node.decorator_list):
        return None

    nl = "\r\n" if "\r\n" in source else "\n"
    lines = source.splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += nl
    target = (node.decorator_list[0].lineno if node.decorator_list else node.lineno) - 1
    indent = lines[target][: len(lines[target]) - len(lines[target].lstrip())]
    lines.insert(target, f"{indent}@pytest.mark.skip(reason={reason!r}){nl}")
    if not _imports_pytest(tree):
        lines.insert(_import_insert_line(tree), f"import pytest{nl}")
    out = "".join(lines)
    ast.parse(out)  # never emit a file that does not parse
    return out


def reason_for(f: dict) -> str:
    return (f"{MARKER_TAG}: failed {f['failures']}/{f['runs']} runs, "
            f"passed and failed on the same commit {f['flip_commits']}x")
