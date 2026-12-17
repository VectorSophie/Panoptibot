"""Message embeddings (spec 2, section 6.4): Qwen3-Embedding-4B at a pinned revision, bf16, last-token pooling,
as in the spike's encode.py. Documents are embedded without an instruction; queries (for /recall) carry one.
Needs the `analysis` extra (torch, transformers) and a GPU; imported only by the derive step."""
from __future__ import annotations

import numpy as np

MODEL = ("Qwen/Qwen3-Embedding-4B", "5cf2132abc99cad020ac570b19d031efec650f2b")
FALLBACK = ("Qwen/Qwen3-Embedding-0.6B", "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3")
MAX_TOKENS = 256
BATCH = 128


def doc_text(text: str, has_media: bool) -> str:
    return text if text.strip() else ("[attachment]" if has_media else "[empty]")


class Embedder:
    def __init__(self, name: str = MODEL[0], revision: str = MODEL[1]) -> None:
        import torch
        from transformers import AutoModel, AutoTokenizer

        self.name, self.revision, self._torch = name, revision, torch
        self.tok = AutoTokenizer.from_pretrained(name, revision=revision, padding_side="left")
        self.model = AutoModel.from_pretrained(name, revision=revision, dtype=torch.bfloat16).cuda().eval()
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
                               return_tensors="pt").to("cuda")
                h = self.model(**enc).last_hidden_state[:, -1]
                out[idx] = torch.nn.functional.normalize(h.float(), dim=-1).cpu().numpy()
        return out

    def close(self) -> None:
        del self.model
        self._torch.cuda.empty_cache()
