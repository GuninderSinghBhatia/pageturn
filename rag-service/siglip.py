"""SigLIP (google/siglip-base-patch16-224): a small picture model for multimodal Ask in the app.

Qwen3-VL-Embedding is about 4 GB; SigLIP is about 400 MB and runs on any processor, so the app
can ship it in its installer. SigLIP has two halves that share one vector space: a picture half
and a text half. Unlike Qwen it can't embed a picture and its caption as one input, so the
caption gets its own text vector and ask.py combines the two scores (see PICTURE_SCORE there).

The Rust port (src-tauri/src/rag/pictures.rs) must give the same vectors: 224 x 224 bicubic
resize, mean 0.5 / std 0.5, text padded to 64 tokens.
"""
from functools import lru_cache

MODEL_ID = "google/siglip-base-patch16-224"
TEXT_LEN = 64  # SigLIP was trained on text padded to exactly 64 tokens
BATCH = 16


@lru_cache(maxsize=1)
def load():
    """(model, processor), on the graphics card when there is one."""
    import torch
    from transformers import AutoModel, AutoProcessor

    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = AutoModel.from_pretrained(MODEL_ID).to(device).eval()
    return model, AutoProcessor.from_pretrained(MODEL_ID)


def _unit(t):
    t = getattr(t, "pooler_output", t)  # transformers 5 returns an output object, 4 a tensor
    return (t / t.norm(dim=-1, keepdim=True)).cpu().float().tolist()


def embed_images(images: list) -> list[list[float]]:
    """Unit vectors for PIL images (RGB)."""
    import torch

    model, processor = load()
    out = []
    for start in range(0, len(images), BATCH):
        batch = processor(images=images[start:start + BATCH], return_tensors="pt").to(model.device)
        with torch.no_grad():
            out.extend(_unit(model.get_image_features(**batch)))
    return out


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Unit vectors for texts (questions or captions), cut to 64 tokens."""
    import torch

    model, processor = load()
    out = []
    for start in range(0, len(texts), BATCH):
        batch = processor(text=texts[start:start + BATCH], padding="max_length", max_length=TEXT_LEN,
                          truncation=True, return_tensors="pt").to(model.device)
        with torch.no_grad():
            out.extend(_unit(model.get_text_features(**batch)))
    return out
