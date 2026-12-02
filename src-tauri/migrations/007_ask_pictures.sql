-- Picture search for Ask: one SigLIP vector per picture in the book (rag/pictures.rs).
-- ask_books.picture_model is NULL until the book's pictures are indexed (books indexed before
-- this migration get their pictures at the next start); ask_books.pictures is how many.
ALTER TABLE ask_books ADD COLUMN pictures INTEGER;
ALTER TABLE ask_books ADD COLUMN picture_model TEXT;

CREATE TABLE ask_pictures (
  book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
  idx     INTEGER NOT NULL,          -- order in the book
  page    INTEGER NOT NULL,          -- 1-based PDF page
  vec     BLOB NOT NULL,             -- 768 little-endian f32, length 1
  PRIMARY KEY (book_id, idx)
);
