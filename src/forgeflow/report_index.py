"""Which version of each report the search index was built from, and whether the file on disk has moved on.

Stale indexes are one of the failure points Barnett et al. list for RAG systems (arXiv 2401.05856): the report is
replaced, the index is not, and answers keep quoting last year's numbers. LlamaIndex's document management
(``IngestionPipeline`` with a docstore) fixes this by keeping a hash per document and re-embedding only the
documents whose hash changed. This is the same idea on top of the Store's versioned documents:

* the manifest records, per report, the file hash it was indexed from, a version counter and the row ids written;
* ``plan`` compares the manifest with the files and says what to rebuild; unchanged reports are not parsed again;
* rows of a rebuilt report that the new version no longer has are retired (``Store.retire_document``), so a
  chunk that vanished from the new year's report can never be retrieved;
* ``stale`` compares the file on disk with the manifest at query time, so an answer can say that its source has a
  newer version that is not indexed yet.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class Manifest:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.docs: dict[str, dict] = json.loads(self.path.read_text()) if self.path.exists() else {}

    def get(self, key: str) -> dict | None:
        return self.docs.get(key)

    def record(self, key: str, sha: str, row_ids: list[str], period: str | None) -> dict:
        previous = self.docs.get(key)
        version = 1 if previous is None else previous["doc_version"] + (previous["file_sha256"] != sha)
        self.docs[key] = {"file_sha256": sha, "doc_version": version, "period": period, "row_ids": sorted(row_ids)}
        return self.docs[key]

    def save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.docs, ensure_ascii=False, indent=1))
        os.replace(temporary, self.path)


class DiskHashes:
    """File hashes for the staleness check, recomputed only when the file's size or mtime changed."""

    def __init__(self):
        self._seen: dict[str, tuple[tuple[int, int], str]] = {}

    def sha256(self, path: Path) -> str | None:
        try:
            info = Path(path).stat()
        except OSError:
            return None
        stamp = (info.st_mtime_ns, info.st_size)
        cached = self._seen.get(str(path))
        if cached is None or cached[0] != stamp:
            cached = (stamp, file_sha256(Path(path)))
            self._seen[str(path)] = cached
        return cached[1]


def stale(manifest: Manifest, files: dict[str, Path], hashes: DiskHashes) -> dict[str, dict]:
    """Reports whose file on disk is not the file the index was built from."""
    out = {}
    for key, entry in manifest.docs.items():
        path = files.get(key)
        current = hashes.sha256(path) if path else None
        if current is not None and current != entry["file_sha256"]:
            out[key] = {"indexed_sha256": entry["file_sha256"][:16], "on_disk_sha256": current[:16],
                        "indexed_doc_version": entry["doc_version"]}
    return out
