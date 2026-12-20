"""Read every prospectus currently listed on the NBG page, once, at a polite pace.

Documents that were already on the page when the monitor started were never read.
This fills in their terms (shown under "Bond terms" in the bot) and keeps the full
text of every listed PDF in library/ for search. It sends no alerts and records no
publication events: these are historical documents. Safe to rerun; finished
documents are skipped, so an interrupted run continues where it stopped.
"""

import argparse
import copy
import hashlib
import os
import sys
import time
from pathlib import Path

import library
import monitor
from prospectus import extraction_failure, fetch_pdf, page_texts, read_pdf

PACE_SECONDS = 20                 # between NBG downloads
BUDGET_SECONDS = 40 * 60          # stop and save well inside the job's time limit
MAX_BYTES = 60 * 1024 * 1024      # larger than the monitor's limit: annexes can be big


def targets(state, index):
    """Current NBG documents still missing terms (bonds) or stored text (all)."""
    out, seen = [], set()
    for key in sorted(state["rows"]):
        row = state["rows"][key]
        for url in row["documents"]:
            if url in seen:
                continue
            seen.add(url)
            stored = index.get(url, {}).get("status")
            if stored in {"scanned", "unreadable"}:
                continue                  # nothing more to get from it without OCR
            need_terms = row["kind"] == "bond" and state["documents"].get(url, {}).get("status") != "ready"
            if need_terms or stored != "ready":
                out.append((url, row))
    return out


def read_one(state, index, url, row, now, fetch, root):
    content = fetch(url)
    sha256 = hashlib.sha256(content).hexdigest()
    try:
        result = read_pdf(content)
    except Exception as exc:
        result = {"status": "needs_review", "reason": extraction_failure(exc)}
    item = state["documents"].setdefault(url, {"status": "baseline"})
    item.setdefault("row", copy.deepcopy(row))
    if row["kind"] == "bond" and item.get("status") != "ready":
        item.update(result)
        item.update(retrieved_at=now.isoformat(), backfilled=now.isoformat())
        item.setdefault("sha256", sha256)
    if result["status"] != "ready":
        library.record(index, url, row, "scanned" if "Scanned" in result.get("reason", "") else "unreadable",
                       result.get("reason", ""), sha256)
        return result["status"]
    library.save_text(index, url, row, sha256, page_texts(content), root)
    return "ready"


def run(state, now, path, root=library.ROOT, fetch=None, sleep=time.sleep, clock=time.monotonic,
        pace=PACE_SECONDS, budget=BUDGET_SECONDS, limit=0):
    fetch = fetch or (lambda url: fetch_pdf(url, MAX_BYTES))
    index = library.load_index(root)
    todo = targets(state, index)
    started, counts = clock(), {"ready": 0, "needs_review": 0, "failed": 0}
    for n, (url, row) in enumerate(todo):
        if limit and n >= limit:
            break
        if clock() - started + (pace if n else 0) > budget:
            print("Time budget reached; rerun to continue.")
            break
        if n:
            sleep(pace)
        try:
            counts[read_one(state, index, url, row, now, fetch, root)] += 1
        except Exception as exc:
            # A failed download leaves the document as it was; the next run retries it.
            counts["failed"] += 1
            print("Read failed:", type(exc).__name__)
            continue
        finally:
            monitor.save_state(state, path)
            library.save_index(index, root)
    remaining = len(targets(state, index))
    return counts, remaining


def summary(state, index, counts, remaining):
    bonds = {u for r in state["rows"].values() if r["kind"] == "bond" for u in r["documents"]}
    with_terms = sum(1 for u in bonds if state["documents"].get(u, {}).get("status") == "ready")
    stored = sum(1 for e in index.values() if e.get("status") == "ready")
    scanned = [e["issuer"] for e in index.values() if e.get("status") == "scanned"]
    pages = sum(e.get("pages", 0) for e in index.values())
    lines = ["<b>NBG prospectus library</b>",
             f"Read this run: {counts['ready']} · scanned/unreadable: {counts['needs_review']} · download failed: {counts['failed']}",
             f"Bond prospectuses with terms: {with_terms} of {len(bonds)}",
             f"Full text stored: {stored} documents, {pages:,} pages"]
    if scanned:
        lines.append("Scanned (no text layer, needs OCR): " + ", ".join(monitor.h(s) for s in sorted(set(scanned))))
    lines.append(f"Still to read: {remaining}" if remaining else "Every listed prospectus has been read.")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=0, help="maximum documents this run (0 = all)")
    parser.add_argument("--state", type=Path, default=monitor.STATE_FILE)
    args = parser.parse_args()
    state = monitor.load_state(args.state)
    if state.get("v") != monitor.VERSION:
        sys.exit("Run one successful check before reading the library")
    counts, remaining = run(state, monitor.now_tbs(), args.state, limit=args.limit)
    text = summary(state, library.load_index(), counts, remaining)
    print(text)
    if os.environ.get("TELEGRAM_TOKEN"):
        try:
            monitor.send_telegram(text)
        except RuntimeError as exc:
            print(exc)


if __name__ == "__main__":
    main()
