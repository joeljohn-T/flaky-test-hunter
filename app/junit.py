import xml.etree.ElementTree as ET
from dataclasses import dataclass


@dataclass
class TestCase:
    __test__ = False  # not a pytest test class
    test_id: str
    status: str  # passed | failed | skipped
    duration_s: float


def parse_junit(xml_bytes: bytes) -> list[TestCase]:
    """Parse a JUnit XML report (pytest --junitxml, surefire, jest-junit...)."""
    root = ET.fromstring(xml_bytes)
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
        out.append(TestCase(test_id, status, float(tc.get("time", 0) or 0)))
    return out
