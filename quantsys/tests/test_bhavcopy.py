import datetime as dt

import pandas as pd
import pytest

from conftest import CUTOVER, bhav_bytes_for, sessions, to_legacy_csv, to_udiff_csv, zipped
from quantsys.data.sources.nse_bhavcopy import (
    BhavcopyDownloader,
    BhavcopyFormatError,
    bhavcopy_url,
    import_local_file,
    parse_bhavcopy,
    raw_path,
)


def _day(rows, d):
    return [r for r in rows if r["date"] == d]


def test_legacy_and_udiff_parse_to_identical_frames(market_rows):
    d = sessions()[0]
    day = _day(market_rows, d)
    legacy = parse_bhavcopy(to_legacy_csv(day))
    udiff = parse_bhavcopy(to_udiff_csv(day))
    pd.testing.assert_frame_equal(legacy, udiff)
    assert set(legacy["symbol"]) == {"AAA", "BBB", "CCC", "DDD", "EEE"}
    assert legacy["date"].iloc[0] == pd.Timestamp(d)


def test_zip_and_plain_csv_equivalent(market_rows):
    d = sessions()[0]
    csv = to_legacy_csv(_day(market_rows, d))
    pd.testing.assert_frame_equal(parse_bhavcopy(csv), parse_bhavcopy(zipped("x.csv", csv)))


def test_series_filter(market_rows):
    day = _day(market_rows, sessions()[0])
    eq_only = parse_bhavcopy(to_legacy_csv(day), series=("EQ",))
    assert "EEE" not in set(eq_only["symbol"])
    everything = parse_bhavcopy(to_legacy_csv(day), series=None)
    assert "EEE" in set(everything["symbol"])


def test_unknown_format_rejected():
    with pytest.raises(BhavcopyFormatError):
        parse_bhavcopy(b"A,B,C\n1,2,3\n")


def test_multiple_dates_rejected(market_rows):
    rows = _day(market_rows, sessions()[0]) + _day(market_rows, sessions()[1])
    with pytest.raises(BhavcopyFormatError):
        parse_bhavcopy(to_legacy_csv(rows))


def test_zip_with_two_csvs_rejected():
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.csv", "x")
        zf.writestr("b.csv", "y")
    with pytest.raises(BhavcopyFormatError):
        parse_bhavcopy(buf.getvalue())


def test_url_switches_format_at_cutover(settings):
    before = bhavcopy_url(CUTOVER - dt.timedelta(days=3), settings)
    after = bhavcopy_url(CUTOVER, settings)
    assert before.endswith("cm05JUL2024bhav.csv.zip") and "/2024/JUL/" in before
    assert after.endswith("BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip")


class FakeResp:
    def __init__(self, status, content=b""):
        self.status_code, self.content = status, content


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = responses, []

    def get(self, url, timeout, headers):
        self.calls.append((url, headers))
        return self.responses.pop(0)


def test_downloader_caches_and_never_refetches(settings, market_rows):
    d = sessions()[0]
    sess = FakeSession([FakeResp(200, bhav_bytes_for(d, market_rows))])
    dl = BhavcopyDownloader(settings, session=sess, sleep=lambda s: None)
    p1 = dl.fetch(d)
    p2 = dl.fetch(d)
    assert p1 == p2 == raw_path(d, settings) and p1.exists()
    assert len(sess.calls) == 1
    ua = sess.calls[0][1]["User-Agent"]
    assert "quantsys" in ua and "@" not in ua  # generic client name, no personal details


def test_downloader_404_is_holiday_and_weekend_skipped(settings):
    sess = FakeSession([FakeResp(404)])
    dl = BhavcopyDownloader(settings, session=sess, sleep=lambda s: None)
    assert dl.fetch(dt.date(2024, 7, 17)) is None
    assert dl.fetch(dt.date(2024, 7, 13)) is None  # Saturday: no request at all
    assert len(sess.calls) == 1


def test_downloader_http_error_raises_and_bad_content_not_cached(settings):
    dl = BhavcopyDownloader(settings, session=FakeSession([FakeResp(503)]), sleep=lambda s: None)
    with pytest.raises(RuntimeError):
        dl.fetch(dt.date(2024, 7, 16))
    dl = BhavcopyDownloader(settings, session=FakeSession([FakeResp(200, b"<html>blocked</html>")]),
                            sleep=lambda s: None)
    with pytest.raises(BhavcopyFormatError):
        dl.fetch(dt.date(2024, 7, 16))
    assert not raw_path(dt.date(2024, 7, 16), settings).exists()


def test_downloader_throttles(settings, market_rows):
    settings.request_delay_s = 2.0
    ds = sessions()[:3]
    sess = FakeSession([FakeResp(200, bhav_bytes_for(d, market_rows)) for d in ds])
    slept, now = [], [0.0]
    dl = BhavcopyDownloader(settings, session=sess, sleep=slept.append, clock=lambda: now[0])
    for d in ds:
        dl.fetch(d)
    assert slept == [2.0, 2.0]


def test_import_local_file_uses_date_from_content_and_is_idempotent(settings, market_rows, tmp_path):
    d = sessions()[2]
    src = tmp_path / "whatever_name.csv"
    src.write_bytes(to_legacy_csv(_day(market_rows, d)))
    dest = import_local_file(src, settings)
    assert dest == raw_path(d, settings)
    assert import_local_file(src, settings) == dest  # same content: fine
    other = tmp_path / "other.csv"
    rows = [dict(r, close=r["close"] + 1) for r in _day(market_rows, d)]
    other.write_bytes(to_legacy_csv(rows))
    with pytest.raises(FileExistsError):
        import_local_file(other, settings)
