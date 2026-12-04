from app.junit import parse_junit

XML = b"""<testsuite><testcase classname="a.B" name="ok" time="0.1"/>
<testcase classname="a.B" name="bad" time="0.2"><failure/></testcase>
<testcase classname="a.B" name="skip"><skipped/></testcase></testsuite>"""


def test_parse():
    r = {t.test_id: t.status for t in parse_junit(XML)}
    assert r == {"a.B::ok": "passed", "a.B::bad": "failed", "a.B::skip": "skipped"}


def test_nested_testsuites_error_and_variant():
    xml = b"""<?xml version="1.0"?><testsuites><testsuite name="s">
    <testcase classname="m" name="e" time="bad"><error/></testcase>
    <testsuite name="inner"><testcase name="bare"/></testsuite></testsuite></testsuites>"""
    r = parse_junit(xml, variant="junit-py3.12")
    assert [(t.test_id, t.status, t.variant) for t in r] == [
        ("m::e", "failed", "junit-py3.12"), ("bare", "passed", "junit-py3.12")]
    assert r[0].duration_s == 0.0


def test_non_junit_and_malformed_xml_are_ignored():
    assert parse_junit(b"<coverage><testcase name='x'/></coverage>") == []
    assert parse_junit(b"<testsuite><testcase") == []


def test_xml_bomb_is_rejected():
    bomb = b"""<?xml version="1.0"?><!DOCTYPE t [<!ENTITY a "aaaaaaaaaa">
    <!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]><testsuite><testcase name="&b;"/></testsuite>"""
    assert parse_junit(bomb) == []
