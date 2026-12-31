"""Message embeddings (spec 2, section 6.4): Qwen3-Embedding-4B at a pinned revision, bf16, last-token pooling,
as in the spike's encode.py. Documents are embedded without an instruction; queries (for /recall) carry one.
Needs the `analysis` extra (torch, transformers). The derive step embeds documents on a GPU (gpuq); the /recall query
service embeds one short query at a time on the CPU, so it never holds a GPU outside gpuq."""
from __future__ import annotations

import numpy as np

MODEL = ("Qwen/Qwen3-Embedding-4B", "5cf2132abc99cad020ac570b19d031efec650f2b")
FALLBACK = ("Qwen/Qwen3-Embedding-0.6B", "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3")
MAX_TOKENS = 256
BATCH = 128


def doc_text(text: str, has_media: bool) -> str:
    return text if text.strip() else ("[attachment]" if has_media else "[empty]")


class Embedder:
    def __init__(self, name: str = MODEL[0], revision: str = MODEL[1], device: str = "cuda") -> None:
        import torch
        from transformers import AutoModel, AutoTokenizer

        self.name, self.revision, self.device, self._torch = name, revision, device, torch
        self.tok = AutoTokenizer.from_pretrained(name, revision=revision, padding_side="left")
        dtype = torch.bfloat16 if device == "cuda" else torch.float32
        self.model = AutoModel.from_pretrained(name, revision=revision, dtype=dtype).to(device).eval()
        self.dim = int(self.model.config.hidden_size)

    def encode(self, texts: list[str], query_task: str | None = None) -> np.ndarray:
        """L2-normalised float32 vectors, one per text."""
        torch = self._torch
        if query_task:
            texts = [f"Instruct: {query_task}\nQuery:{t}" for t in texts]
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        order = np.argsort([len(t) for t in texts])  # length bucketing
        with torch.inference_mode():
            for k in range(0, len(texts), BATCH):
                idx = order[k:k + BATCH]
                enc = self.tok([texts[i] for i in idx], padding=True, truncation=True, max_length=MAX_TOKENS,
                               return_tensors="pt").to(self.device)
                h = self.model(**enc).last_hidden_state[:, -1]
                out[idx] = torch.nn.functional.normalize(h.float(), dim=-1).cpu().numpy()
        return out

    def close(self) -> None:
        del self.model
        if self.device == "cuda":
            self._torch.cuda.empty_cache()


QUERY_TASK = "Given a question about a group chat's history, retrieve messages that discuss it"


def serve(host: str, port: int, token: str, idle_seconds: float = 1200, threads: int = 32,
          rerank_env: dict | None = None) -> None:
    """The /recall query endpoint: POST /embed {"query": ...} with "Authorization: Bearer <token>" returns
    {"vector": [...], "model": ...}. The model loads on the first request and unloads after `idle_seconds`.
    Queries are never logged. With `rerank_env`, POST /rerank serves the contextual reranking (analysis/rerank.py),
    at most two requests at once; its gte weights, when configured, unload after the same idle time."""
    import gc
    import hmac
    import json
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import torch

    torch.set_num_threads(threads)
    lock = threading.Lock()
    rerank_slots = threading.BoundedSemaphore(2)
    state: dict = {"embedder": None, "used": 0.0}

    def unload_when_idle() -> None:
        while True:
            time.sleep(60)
            with lock:
                if state["embedder"] is not None and time.monotonic() - state["used"] > idle_seconds:
                    state["embedder"].close()
                    state["embedder"] = None
                    gc.collect()
            if rerank_env and rerank_env.get("gte_dir"):
                from panoptibot.analysis import rerank
                rerank.gte_unload_idle(idle_seconds)

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            if not hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {token}"):
                return self._reply(401, {"error": "unauthorized"})
            if self.path == "/rerank" and rerank_env:
                from panoptibot.analysis import rerank
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                except ValueError:
                    return self._reply(400, {"error": "expected JSON"})
                return self._reply(*rerank.handle(body, rerank_env, rerank_slots))
            if self.path != "/embed":
                return self._reply(404, {"error": "not found"})
            try:
                query = str(json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))["query"])[:2000]
            except (ValueError, KeyError, TypeError):
                return self._reply(400, {"error": "expected {\"query\": text}"})
            with lock:
                if state["embedder"] is None:
                    state["embedder"] = Embedder(device="cpu")
                emb = state["embedder"]
                vector = emb.encode([query], query_task=QUERY_TASK)[0]
                state["used"] = time.monotonic()
            self._reply(200, {"vector": vector.tolist(), "model": f"{emb.name}@{emb.revision[:8]}"})

        def log_message(self, *args) -> None:  # never log requests
            pass

    threading.Thread(target=unload_when_idle, daemon=True).start()
    ThreadingHTTPServer((host, port), Handler).serve_forever()
