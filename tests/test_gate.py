"""夕方メールの起動の判定(ネット不要):python3 tests/test_gate.py"""
import datetime as dt, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import daily_digest as dd
fail = 0
def ok(c, m):
    global fail
    fail += not c
    print("OK" if c else "NG", m)
t = lambda s: dt.datetime.fromisoformat(s).astimezone(dd.CT)  # noqa: E731
ok(dd.should_send(t("2026-12-26T23:10:00+00:00"), {"lastDate": "2026-11-06"}), "冬 17:10 CT・未送信")
ok(not dd.should_send(t("2026-12-26T22:59:00+00:00"), {}), "冬 16:59 は送らない")
ok(not dd.should_send(t("2026-12-27T01:59:00+00:00"), {}), "冬 19:59 は送らない")
ok(not dd.should_send(t("2026-12-27T00:30:00+00:00"), {"lastDate": "2026-12-26"}), "送信済みの日は送らない")
ok(dd.should_send(t("2026-07-05T22:10:00+00:00"), {}), "夏 17:10 CT")
now = dt.datetime(2026, 12, 27, tzinfo=dt.timezone.utc)
ok(dd.since_of({"lastSent": "2026-11-06T23:23Z"}, now) == "2026-12-24T00:00Z", "長く止まったあとは3日前から")
ok(dd.since_of({"lastSent": "2026-12-26T00:00Z"}, now) == "2026-12-26T00:00Z", "ふだんは前回から")
print("failures:", fail)
sys.exit(1 if fail else 0)
