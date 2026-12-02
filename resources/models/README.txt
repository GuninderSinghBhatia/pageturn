PageTurn: models for "Ask the book"

These small AI models run on this computer, on the CPU. Ask uses them to search a book;
your book's text and pictures never leave your computer for this step.

all-MiniLM-L6-v2/         https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2
    Turns each passage of a book into numbers, so a question can find the passages that
    mean the same thing.

ms-marco-MiniLM-L6-v2/    https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2
    Checks which of those passages really answer the question.

siglip-base-patch16-224/  https://huggingface.co/google/siglip-base-patch16-224
    Turns the book's pictures (figures, charts, diagrams) and your question into numbers
    in the same space, so a question about a figure finds its page. Shipped at half
    precision (f16) to keep the installer smaller.

Deleting this folder doesn't break PageTurn: Ask downloads the models again (about 1 GB)
the next time you use it.
