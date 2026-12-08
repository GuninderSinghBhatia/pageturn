from bisect import bisect_right

import pymupdf
from langchain_community.document_loaders import PyMuPDFLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter


def ingest_pdf(book_id: str, file_path: str) -> list:
    """Split the existing PDF page text and attach the chapter from the PDF outline when available."""
    pages = PyMuPDFLoader(file_path).load()
    with pymupdf.open(file_path) as pdf:
        chapters = sorted((page, title) for level, title, page in pdf.get_toc()
                          if level == 1 and title and 1 <= page <= len(pages))
    starts = [page for page, _ in chapters]
    for document in pages:
        page = document.metadata["page"] + 1
        document.metadata = {"book_id": book_id, "page": page}
        index = bisect_right(starts, page) - 1
        if index >= 0:
            document.metadata["chapter"] = chapters[index][1]
    splitter = RecursiveCharacterTextSplitter(chunk_size=500, chunk_overlap=100, length_function=len)
    return splitter.split_documents(pages)
