import gzip
import io
import json

from pypdf import PdfWriter

import backfill
import library
import prospectus
from test_monitor import baseline, NOW


def blank_pdf():
    pdf = PdfWriter()
    pdf.add_blank_page(width=500, height=500)
    stream = io.BytesIO()
    pdf.write(stream)
    return stream.getvalue()


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds

    def __call__(self):
        return self.t


def fake_pdf(monkeypatch, scanned=()):
    """Every fetched 'PDF' is its URL; terms and text are derived from it."""
    def read_pdf(content):
        url = content.decode()
        if url in scanned:
            return {"status": "needs_review", "reason": "Scanned/image PDF: text extraction unavailable; OCR not enabled."}
        return {"status": "ready", "terms": {"stage": "Final terms", "fields": {"Coupon": {"value": "12%", "page": 3}}},
                "sha256": "x"}
    monkeypatch.setattr(backfill, "read_pdf", read_pdf)
    monkeypatch.setattr(backfill, "page_texts", lambda content: ["cover " + content.decode(), "", "coupon 12%"])


def run(state, tmp_path, fetched, clock=None, **kw):
    clock = clock or Clock()
    def fetch(url):
        fetched.append(url)
        return url.encode()
    return backfill.run(state, NOW, tmp_path / "state.json", root=tmp_path / "library", fetch=fetch,
                        sleep=clock.sleep, clock=clock, **kw)


def test_reads_every_listed_document_once_without_alerts(tmp_path, monkeypatch):
    fake_pdf(monkeypatch)
    state = baseline()
    bond_docs = {u for r in state["rows"].values() if r["kind"] == "bond" for u in r["documents"]}
    all_docs = {u for r in state["rows"].values() for u in r["documents"]}
    ready_url = sorted(bond_docs)[0]
    state["documents"][ready_url] = {"status": "ready", "terms": {"stage": "Preliminary terms", "fields": {}}}
    fetched, clock = [], Clock()
    counts, remaining = run(state, tmp_path, fetched, clock)
    assert sorted(fetched) == sorted(all_docs)
    assert counts == {"ready": len(all_docs), "needs_review": 0, "failed": 0} and remaining == 0
    assert clock.sleeps == [backfill.PACE_SECONDS] * (len(all_docs) - 1)
    # Historical documents: no publication events, nothing queued for Telegram.
    assert state["log"] == [] and state["outbox"] == []
    for url in bond_docs - {ready_url}:
        item = state["documents"][url]
        assert item["status"] == "ready" and item["terms"]["fields"]["Coupon"]["value"] == "12%"
        assert item["row"]["kind"] == "bond" and not item.get("announced")
    # Terms already extracted are kept; their text is still stored.
    assert state["documents"][ready_url]["terms"]["stage"] == "Preliminary terms"
    share_url = next(iter(all_docs - bond_docs))
    assert state["documents"][share_url]["status"] == "baseline"
    index = library.load_index(tmp_path / "library")
    assert set(index) == all_docs
    assert library.read_text(index[share_url], tmp_path / "library") == ["cover " + share_url, "", "coupon 12%"]
    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert saved["documents"][ready_url]["terms"]["stage"] == "Preliminary terms"
    # A rerun finds nothing left to read.
    again = []
    assert run(state, tmp_path, again) == ({"ready": 0, "needs_review": 0, "failed": 0}, 0)
    assert again == []


def test_scanned_and_failed_documents(tmp_path, monkeypatch):
    state = baseline()
    docs = sorted({u for r in state["rows"].values() if r["kind"] == "bond" for u in r["documents"]})
    fake_pdf(monkeypatch, scanned={docs[0]})
    fetched = []
    def fetch(url):
        fetched.append(url)
        if url == docs[1]:
            raise prospectus.requests.Timeout()
        return url.encode()
    counts, remaining = backfill.run(state, NOW, tmp_path / "state.json", root=tmp_path / "library",
                                     fetch=fetch, sleep=lambda s: None, clock=lambda: 0)
    assert counts["needs_review"] == 1 and counts["failed"] == 1
    assert remaining == 1                                   # only the failed download is retried
    assert state["documents"][docs[0]]["status"] == "needs_review"
    assert "Scanned" in state["documents"][docs[0]]["reason"]
    assert state["documents"][docs[1]] == {"status": "baseline"}
    index = library.load_index(tmp_path / "library")
    assert index[docs[0]]["status"] == "scanned" and docs[1] not in index
    text = backfill.summary(state, index, counts, remaining)
    assert "Scanned (no text layer, needs OCR)" in text and "Still to read: 1" in text


def test_time_budget_and_limit_stop_cleanly(tmp_path, monkeypatch):
    fake_pdf(monkeypatch)
    state = baseline()
    fetched = []
    counts, remaining = run(state, tmp_path, fetched, budget=backfill.PACE_SECONDS * 2.5)
    assert len(fetched) == 3 and remaining > 0
    assert json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["documents"][sorted(fetched)[0]]
    more = []
    run(state, tmp_path, more, limit=2)
    assert len(more) == 2 and not set(more) & set(fetched)


def test_text_files_are_deterministic(tmp_path):
    index = {}
    row = {"issuer": "შპს ტესტი", "isin": "GE0000000000", "kind": "bond"}
    library.save_text(index, "https://nbg.gov.ge/a.pdf", row, "ab" * 32, ["გვერდი 1", "page 2"], tmp_path)
    first = (tmp_path / index["https://nbg.gov.ge/a.pdf"]["file"]).read_bytes()
    library.save_text(index, "https://nbg.gov.ge/a.pdf", row, "ab" * 32, ["გვერდი 1", "page 2"], tmp_path)
    assert (tmp_path / index["https://nbg.gov.ge/a.pdf"]["file"]).read_bytes() == first
    assert json.loads(gzip.decompress(first))["pages"][0] == "გვერდი 1"
    assert index["https://nbg.gov.ge/a.pdf"]["pages"] == 2


def test_page_texts_keeps_page_numbering():
    pdf = PdfWriter()
    for _ in range(3):
        pdf.add_blank_page(width=500, height=500)
    stream = io.BytesIO()
    pdf.write(stream)
    assert prospectus.page_texts(stream.getvalue()) == ["", "", ""]
    assert prospectus.read_pdf(blank_pdf())["status"] == "needs_review"
