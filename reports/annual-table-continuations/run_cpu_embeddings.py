"""Run one frozen evaluator with Ollama embedding on CPU, leaving chat and scoring unchanged."""

import json
import runpy
import sys
from pathlib import Path

from forgeflow import retrieval


class CPUEmbedder(retrieval.OllamaEmbedder):
    def embed(self, texts):
        response = self._client.post("/api/embed", json={
            "model": self._model, "input": list(texts), "options": {"num_gpu": 0},
        })
        response.raise_for_status()
        vectors = response.json()["embeddings"]
        if len(vectors) != len(texts):
            raise RuntimeError("Embedding count differs from input count")
        if not getattr(self, "_checked", False):
            active = self._client.get("/api/ps").json()["models"]
            loaded = next(m for m in active if m["name"].split(":")[0] == self._model.split(":")[0])
            print("embedding device", json.dumps({k: loaded[k] for k in ("name", "digest", "size_vram")}), flush=True)
            if loaded["size_vram"] != 0:
                raise RuntimeError("Embedding model still uses GPU memory")
            self._checked = True
        return vectors


if __name__ == "__main__":
    retrieval.OllamaEmbedder = CPUEmbedder
    sys.argv = sys.argv[1:]
    sys.path.insert(0, str(Path(sys.argv[0]).resolve().parent))
    runpy.run_path(sys.argv[0], run_name="__main__")
