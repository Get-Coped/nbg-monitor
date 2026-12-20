"""Full text of every listed prospectus, kept for search.

One gzip file per PDF (named by its SHA-256), plus library/index.json mapping each
NBG document link to its file. Page i of the list is PDF page i+1, so a search hit
can link straight to the page. Files are written deterministically: re-reading the
same PDF produces byte-identical output and no git change.
"""

import gzip
import io
import json
from pathlib import Path

ROOT = Path(__file__).with_name("library")


def load_index(root=ROOT):
    try:
        return json.loads((Path(root) / "index.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_index(index, root=ROOT):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                                     encoding="utf-8")


def _entry(row, **fields):
    return {"issuer": row.get("issuer", ""), "isin": row.get("isin", ""), "kind": row.get("kind", ""), **fields}


def save_text(index, url, row, sha256, pages, root=ROOT):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    name = sha256[:20] + ".json.gz"
    body = json.dumps({"url": url, "issuer": row.get("issuer", ""), "isin": row.get("isin", ""),
                       "sha256": sha256, "pages": pages}, ensure_ascii=False).encode("utf-8")
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0, compresslevel=9) as stream:
        stream.write(body)
    (root / name).write_bytes(buffer.getvalue())
    index[url] = _entry(row, status="ready", file=name, sha256=sha256, pages=len(pages),
                        chars=sum(len(p) for p in pages))


def record(index, url, row, status, reason="", sha256=""):
    """A document that could not be stored as text: scanned (needs OCR) or failed download."""
    index[url] = _entry(row, status=status, reason=reason, **({"sha256": sha256} if sha256 else {}))


def read_text(entry, root=ROOT):
    with gzip.open(Path(root) / entry["file"], "rt", encoding="utf-8") as stream:
        return json.load(stream)["pages"]
