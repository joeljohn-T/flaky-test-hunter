from app.junit import parse_junit

XML = b"""<testsuite><testcase classname="a.B" name="ok" time="0.1"/>
<testcase classname="a.B" name="bad" time="0.2"><failure/></testcase>
<testcase classname="a.B" name="skip"><skipped/></testcase></testsuite>"""


def test_parse():
    r = {t.test_id: t.status for t in parse_junit(XML)}
    assert r == {"a.B::ok": "passed", "a.B::bad": "failed", "a.B::skip": "skipped"}
