"""Index one book's pictures for multimodal Ask: pictures -> Qwen3-VL embeddings -> data/chroma
(collection "book_images").

    python index_images.py                                   # the first book, as "book1"
    python index_images.py --book-id <app book id> --pdf <path>

Qwen3-VL-Embedding puts pictures and text in the same vector space, so a typed question can be
compared straight with a picture. Each picture is embedded alone, without its caption: the caption is
already in the text index, and leaving it out keeps the test about what the picture itself adds.
Re-running replaces that book's pictures.
"""
import argparse
import time
from pathlib import Path

from PIL import Image

from images import extract_pictures

HERE = Path(__file__).parent
DEFAULT_PDF = HERE / "docs" / "_OceanofPDF.com_AI_Engineering_Building_Applications_-_Chip_Huyen.pdf"
IMAGES_DIR = HERE / "data" / "images"
IMAGE_COLLECTION = "book_images"
MODEL_ID = "Qwen/Qwen3-VL-Embedding-2B"
BATCH = 8  # pictures embedded at a time (keeps the graphics card's memory in check)


def load_model():
    """The Qwen model, on the graphics card when there is one. About 4 GB: load it only when needed."""
    import torch
    from sentence_transformers import SentenceTransformer

    device = "cuda" if torch.cuda.is_available() else "cpu"
    kwargs = {"torch_dtype": torch.bfloat16} if device == "cuda" else {}
    return SentenceTransformer(MODEL_ID, device=device, model_kwargs=kwargs)


def index_images(book_id: str, pdf: str, collection, model, progress=None) -> int:
    """Extracts, embeds and stores one book's pictures; returns how many. Old rows are replaced."""
    pictures = extract_pictures(pdf, book_id, IMAGES_DIR)
    embeddings = []
    for start in range(0, len(pictures), BATCH):
        batch = [Image.open(p["path"]).convert("RGB") for p in pictures[start:start + BATCH]]
        embeddings.extend(model.encode(batch, show_progress_bar=False).tolist())
        if progress:
            progress(min(start + BATCH, len(pictures)), len(pictures))

    collection.delete(where={"book_id": book_id})
    if pictures:
        collection.upsert(
            ids=[f"{book_id}-img-{n}" for n in range(len(pictures))],
            embeddings=embeddings,
            metadatas=[{"book_id": book_id, "page": p["page"], "kind": "image", "path": p["path"]} for p in pictures],
        )
    return len(pictures)


def image_collection():
    import chromadb

    client = chromadb.PersistentClient(path=str(HERE / "data" / "chroma"))
    return client.get_or_create_collection(IMAGE_COLLECTION, metadata={"hnsw:space": "cosine"})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--book-id", default="book1")
    parser.add_argument("--pdf", default=str(DEFAULT_PDF))
    args = parser.parse_args()

    started = time.perf_counter()
    model = load_model()
    loaded = time.perf_counter()
    n = index_images(args.book_id, args.pdf, image_collection(), model,
                     progress=lambda done, total: print(f"embedded {done}/{total}", end=chr(13)))
    print()
    print(f"{args.book_id}: {n} pictures on {model.device}; "
          f"model load {loaded - started:.0f} s, embedding {time.perf_counter() - loaded:.0f} s")


if __name__ == "__main__":
    main()
