"""Index one book's pictures for multimodal Ask: pictures -> Qwen3-VL embeddings -> data/chroma
(collection "book_images").

    python index_images.py                                   # the first book, as "book1"
    python index_images.py --book-id <app book id> --pdf <path>
    python index_images.py --model siglip                     # the small model the app ships

Qwen3-VL-Embedding puts pictures and text in the same vector space, so a typed question can be
compared straight with a picture. Each picture is embedded together with its caption ("Figure 2-3.
..."), one mixed input: on the 12 figure eval questions the right figure ranked first 12 times,
against 7 for the picture alone. --no-captions embeds the picture alone. Re-running replaces that book's pictures.
"""
import argparse
import time
from pathlib import Path
from agent_cache import passages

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


def picture_input(picture: dict, captions: bool):
    """What the model embeds for one picture: the image, plus its caption when asked and found."""
    image = Image.open(picture["path"]).convert("RGB")
    return {"image": image, "text": picture["caption"]} if captions and picture.get("caption") else image


def index_images(book_id: str, pdf: str, collection, model, progress=None, captions: bool = True) -> int:
    """Extracts, embeds and stores one book's pictures; returns how many. Old rows are replaced."""
    pictures = extract_pictures(pdf, book_id, IMAGES_DIR)
    embeddings = []
    for start in range(0, len(pictures), BATCH):
        batch = [picture_input(p, captions) for p in pictures[start:start + BATCH]]
        embeddings.extend(model.encode(batch, show_progress_bar=False).tolist())
        if progress:
            progress(min(start + BATCH, len(pictures)), len(pictures))

    collection.delete(where={"book_id": book_id})
    if pictures:
        collection.upsert(
            ids=[f"{book_id}-img-{n}" for n in range(len(pictures))],
            embeddings=embeddings,
            metadatas=[{"book_id": book_id, "page": p["page"], "kind": "image", "path": p["path"],
                        "caption": p.get("caption", "")} for p in pictures],
        )
    passages.invalidate()
    return len(pictures)


def image_collection(name: str = IMAGE_COLLECTION):
    import chromadb

    client = chromadb.PersistentClient(path=str(HERE / "data" / "chroma"))
    return client.get_or_create_collection(name, metadata={"hnsw:space": "cosine"})


# --- SigLIP (the small model the app ships) --------------------------------------------------------
SIGLIP_IMAGES = "book_images_siglip"  # one row per picture: the picture's vector
SIGLIP_CAPTIONS = "book_captions_siglip"  # same ids, the caption's text vector (pictures with one)


def index_images_siglip(book_id: str, pdf: str, progress=None) -> int:
    """Like index_images, with SigLIP: picture vectors and caption vectors kept apart, since SigLIP
    can't embed both as one input. ask.py combines the two scores."""
    import siglip

    pictures = extract_pictures(pdf, book_id, IMAGES_DIR)
    vectors = []
    for start in range(0, len(pictures), BATCH):
        batch = [Image.open(p["path"]).convert("RGB") for p in pictures[start:start + BATCH]]
        vectors.extend(siglip.embed_images(batch))
        if progress:
            progress(min(start + BATCH, len(pictures)), len(pictures))
    ids = [f"{book_id}-img-{n}" for n in range(len(pictures))]
    metas = [{"book_id": book_id, "page": p["page"], "kind": "image", "path": p["path"],
              "caption": p.get("caption", "")} for p in pictures]
    images, captions = image_collection(SIGLIP_IMAGES), image_collection(SIGLIP_CAPTIONS)
    images.delete(where={"book_id": book_id})
    captions.delete(where={"book_id": book_id})
    if pictures:
        images.upsert(ids=ids, embeddings=vectors, metadatas=metas)
        with_caption = [n for n, p in enumerate(pictures) if p.get("caption")]
        if with_caption:
            captions.upsert(ids=[ids[n] for n in with_caption],
                            embeddings=siglip.embed_texts([pictures[n]["caption"] for n in with_caption]),
                            metadatas=[metas[n] for n in with_caption])
    passages.invalidate()
    return len(pictures)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--book-id", default="book1")
    parser.add_argument("--pdf", default=str(DEFAULT_PDF))
    parser.add_argument("--no-captions", action="store_true", help="embed each picture alone")
    parser.add_argument("--model", choices=["qwen", "siglip"], default="qwen",
                        help="siglip: the small model the app ships (collections book_images_siglip, book_captions_siglip)")
    args = parser.parse_args()

    if args.model == "siglip":
        started = time.perf_counter()
        n = index_images_siglip(args.book_id, args.pdf,
                                progress=lambda done, total: print(f"embedded {done}/{total}", end=chr(13)))
        print()
        print(f"{args.book_id}: {n} pictures with SigLIP in {time.perf_counter() - started:.0f} s")
        return

    started = time.perf_counter()
    model = load_model()
    loaded = time.perf_counter()
    n = index_images(args.book_id, args.pdf, image_collection(), model,
                     progress=lambda done, total: print(f"embedded {done}/{total}", end=chr(13)),
                     captions=not args.no_captions)
    print()
    print(f"{args.book_id}: {n} pictures on {model.device}; "
          f"model load {loaded - started:.0f} s, embedding {time.perf_counter() - loaded:.0f} s")


if __name__ == "__main__":
    main()
