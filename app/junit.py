from dataclasses import dataclass

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

REPORT_ROOTS = {"testsuites", "testsuite"}


@dataclass
class TestCase:
    __test__ = False  # not a pytest test class
    test_id: str
    status: str  # passed | failed | skipped
    duration_s: float
    # Which report the result came from, e.g. the artifact of one matrix leg ("junit-py3.12").
    # Flakiness is only judged within the same variant, so a test that always fails on one
    # platform and passes on another is a platform bug, not a flake.
    variant: str = ""


def parse_junit(xml_bytes: bytes, variant: str = "") -> list[TestCase]:
    """Parse a JUnit XML report (pytest --junitxml, surefire, jest-junit, ...).

    Reports come from other people's CI, so parsing is hardened against XML bombs and
    external entities, and any XML that is not a JUnit report yields no results."""
    try:
        root = fromstring(xml_bytes)
    except (ParseError, DefusedXmlException):
        return []
    if root.tag not in REPORT_ROOTS:
        return []
    out: list[TestCase] = []
    for tc in root.iter("testcase"):
        classname = tc.get("classname", "")
        name = tc.get("name", "")
        test_id = f"{classname}::{name}" if classname else name
        if tc.find("failure") is not None or tc.find("error") is not None:
            status = "failed"
        elif tc.find("skipped") is not None:
            status = "skipped"
        else:
            status = "passed"
        try:
            duration = float(tc.get("time") or 0)
        except ValueError:
            duration = 0.0
        out.append(TestCase(test_id, status, duration, variant))
    return out
