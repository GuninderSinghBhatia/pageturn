//! Picture search: the book's figures, charts and diagrams, found by what a question asks about.
//!
//! Indexing: a helper process (like `pdf.rs`, so an odd PDF can't close the app) pulls every
//! picture big enough to be a figure out of the PDF and saves it at SigLIP's 224 x 224 size;
//! the app embeds them with SigLIP (`models::PictureModel`) and stores one vector per picture.
//!
//! Asking: the question goes through SigLIP's text half. When the closest picture clearly
//! stands out from the next (a figure question), the pictures become a third ranked list in
//! hybrid search, counting double. Each picture stands for a text chunk on its page, because
//! the answering AI reads text. Same rule and numbers as rag-service's
//! `RAG_PICTURE_MODEL=siglip` (ask.py), where they were measured: text questions 88% hit@3
//! (no change), figure questions 100% (67% without pictures).
//!
//! Only pictures stored as images in the PDF are found, not diagrams drawn with vector lines.
use image::RgbImage;
use pdf_extract::{Dictionary, Document, Object, ObjectId, Stream};
use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub const EXTRACT_FLAG: &str = "--pageturn-extract-pictures";

/// Smaller images are icons, logos and bullets (same floor as rag-service/images.py).
pub const MIN_W: i64 = 200;
pub const MIN_H: i64 = 150;

/// Closest pictures turned into chunks.
pub const POOL: usize = 10;
/// How much the picture list counts in the fusion; the text lists count 1.
pub const WEIGHT: f64 = 2.0;
/// The best picture must be this much more similar than the second for pictures to join. On the
/// eval questions text questions had gaps of 0.000-0.021; 0.015-0.03 all kept text hit@3 at 88%.
pub const GAP: f32 = 0.02;

// --- Indexing: pulling pictures out of the PDF ----------------------------------------------------

/// In the helper process: saves the pictures of `pdf` into `out` as p<page>-<n>.png (224 x 224)
/// and prints `[[page, "file"], ...]` as JSON. Pictures it can't decode are skipped.
pub fn run_helper(pdf: &str, out: &str) -> i32 {
    let doc = match Document::load(pdf) {
        Ok(d) => d,
        Err(e) => {
            eprintln!("{e}");
            return 1;
        }
    };
    let out = PathBuf::from(out);
    if let Err(e) = std::fs::create_dir_all(&out) {
        eprintln!("{e}");
        return 1;
    }
    let (found, skipped) = save_all(&doc, &out);
    eprintln!("pictures: {} saved, {skipped} skipped", found.len());
    println!("{}", serde_json::to_string(&found).unwrap_or_else(|_| "[]".into()));
    0
}

/// Saves every big enough picture of `doc` into `out` (which must exist); returns (page, file)
/// for each, and how many couldn't be decoded.
pub fn save_all(doc: &Document, out: &Path) -> (Vec<(i64, String)>, usize) {
    let mut found: Vec<(i64, String)> = Vec::new();
    let mut skipped = 0;
    for (page, page_id) in doc.get_pages() {
        for (n, id) in image_ids(&doc, page_id).into_iter().enumerate() {
            let Ok(stream) = doc.get_object(id).and_then(Object::as_stream) else { continue };
            if !big_enough(&stream.dict) {
                continue;
            }
            let Some(img) = decode(doc, stream) else {
                skipped += 1;
                continue;
            };
            let file = out.join(format!("p{page}-{n}.png"));
            match small(&img).save(&file) {
                Ok(()) => found.push((page as i64, file.to_string_lossy().into_owned())),
                Err(_) => skipped += 1,
            }
        }
    }
    (found, skipped)
}

/// The picture at SigLIP's input size (the model's own resize, so it is done once here).
pub fn small(img: &RgbImage) -> RgbImage {
    let side = super::models::PICTURE_SIZE;
    image::imageops::resize(img, side, side, image::imageops::FilterType::CatmullRom)
}

/// Runs the helper on `pdf`, saving into `out`; (page, picture file) in page order.
pub fn extract(pdf: &Path, out: &Path) -> Result<Vec<(i64, PathBuf)>, String> {
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let mut cmd = Command::new(exe);
    cmd.arg(EXTRACT_FLAG).arg(pdf).arg(out).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000 | 0x0000_4000); // no window, below-normal priority (pdf.rs)
    }
    let res = cmd.output().map_err(|e| format!("could not read the PDF's pictures: {e}"))?;
    if !res.status.success() {
        let why = super::pdf::failure_reason(&String::from_utf8_lossy(&res.stderr));
        return Err(format!("could not read the PDF's pictures ({why})"));
    }
    let found: Vec<(i64, String)> =
        serde_json::from_slice(&res.stdout).map_err(|e| format!("could not read the PDF's pictures: {e}"))?;
    Ok(found.into_iter().map(|(p, f)| (p, PathBuf::from(f))).collect())
}

fn big_enough(dict: &Dictionary) -> bool {
    let num = |k: &[u8]| dict.get(k).and_then(Object::as_i64).unwrap_or(0);
    num(b"Width") >= MIN_W && num(b"Height") >= MIN_H
}

/// The image XObjects a page draws, directly or inside form XObjects, each once, in the order
/// of the page's resources.
pub fn image_ids(doc: &Document, page_id: ObjectId) -> Vec<ObjectId> {
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    if let Ok((own, inherited)) = doc.get_page_resources(page_id) {
        if let Some(res) = own {
            walk_resources(doc, res, &mut out, &mut seen, 0);
        }
        for id in inherited {
            if let Ok(res) = doc.get_dictionary(id) {
                walk_resources(doc, res, &mut out, &mut seen, 0);
            }
        }
    }
    out
}

fn walk_resources(doc: &Document, res: &Dictionary, out: &mut Vec<ObjectId>, seen: &mut HashSet<ObjectId>, depth: u8) {
    let Ok(xobjects) = res.get(b"XObject").and_then(|o| doc.dereference(o)).and_then(|(_, o)| o.as_dict()) else {
        return;
    };
    for (_, value) in xobjects.iter() {
        let Ok(id) = value.as_reference() else { continue };
        if !seen.insert(id) {
            continue;
        }
        let Ok(stream) = doc.get_object(id).and_then(Object::as_stream) else { continue };
        match stream.dict.get(b"Subtype").and_then(Object::as_name) {
            Ok(b"Image") => out.push(id),
            Ok(b"Form") if depth < 3 => {
                if let Ok((_, inner)) = stream.dict.get(b"Resources").and_then(|o| doc.dereference(o)) {
                    if let Ok(inner) = inner.as_dict() {
                        walk_resources(doc, inner, out, seen, depth + 1);
                    }
                }
            }
            _ => {}
        }
    }
}

/// The image as RGB, or None for kinds it can't read (JPEG 2000, JBIG2, fax, odd bit depths).
pub fn decode(doc: &Document, stream: &Stream) -> Option<RgbImage> {
    let filters: Vec<Vec<u8>> = stream.filters().map(|f| f.iter().map(|x| x.to_vec()).collect()).unwrap_or_default();
    match filters.last().map(Vec::as_slice) {
        Some(b"DCTDecode") if filters.len() == 1 => {
            image::load_from_memory_with_format(&stream.content, image::ImageFormat::Jpeg).ok().map(|i| i.to_rgb8())
        }
        None => raw(doc, &stream.dict, &stream.content),
        Some(_) if filters.iter().all(|f| matches!(f.as_slice(), b"FlateDecode" | b"LZWDecode" | b"ASCII85Decode")) => {
            raw(doc, &stream.dict, &stream.decompressed_content().ok()?)
        }
        _ => None,
    }
}

/// How a raw image's samples map to colour.
#[derive(Debug, Clone, PartialEq)]
enum Colours {
    Gray,
    Rgb,
    Cmyk,
    /// A palette of RGB, gray or CMYK entries (`components` numbers each).
    Indexed { components: usize, table: Vec<u8> },
}

fn colours(doc: &Document, cs: &Object, depth: u8) -> Option<Colours> {
    let (_, cs) = doc.dereference(cs).ok()?;
    match cs {
        Object::Name(n) => match n.as_slice() {
            b"DeviceGray" | b"CalGray" | b"G" => Some(Colours::Gray),
            b"DeviceRGB" | b"CalRGB" | b"RGB" => Some(Colours::Rgb),
            b"DeviceCMYK" | b"CMYK" => Some(Colours::Cmyk),
            _ => None,
        },
        Object::Array(a) if depth < 2 => match a.first()?.as_name().ok()? {
            b"ICCBased" => {
                let (_, profile) = doc.dereference(a.get(1)?).ok()?;
                match profile.as_stream().ok()?.dict.get(b"N").and_then(Object::as_i64).ok()? {
                    1 => Some(Colours::Gray),
                    3 => Some(Colours::Rgb),
                    4 => Some(Colours::Cmyk),
                    _ => None,
                }
            }
            b"CalRGB" => Some(Colours::Rgb),
            b"CalGray" => Some(Colours::Gray),
            b"Indexed" | b"I" => {
                let components = match colours(doc, a.get(1)?, depth + 1)? {
                    Colours::Gray => 1,
                    Colours::Rgb => 3,
                    Colours::Cmyk => 4,
                    Colours::Indexed { .. } => return None,
                };
                let (_, lookup) = doc.dereference(a.get(3)?).ok()?;
                let table = match lookup {
                    Object::String(s, _) => s.clone(),
                    Object::Stream(s) => s.get_plain_content().ok()?,
                    _ => return None,
                };
                Some(Colours::Indexed { components, table })
            }
            _ => None,
        },
        _ => None,
    }
}

/// Uncompressed samples → RGB. 8 bits per sample, or 1 bit for gray (scanned line art).
fn raw(doc: &Document, dict: &Dictionary, data: &[u8]) -> Option<RgbImage> {
    let w = dict.get(b"Width").and_then(Object::as_i64).ok()? as usize;
    let h = dict.get(b"Height").and_then(Object::as_i64).ok()? as usize;
    let bits = dict.get(b"BitsPerComponent").and_then(Object::as_i64).unwrap_or(8);
    let cs = colours(doc, dict.get(b"ColorSpace").ok()?, 0)?;
    to_rgb(w, h, bits, &cs, data)
}

fn to_rgb(w: usize, h: usize, bits: i64, cs: &Colours, data: &[u8]) -> Option<RgbImage> {
    let mut px = Vec::with_capacity(w * h * 3);
    let cmyk = |c: u8, m: u8, y: u8, k: u8| {
        let f = |v: u8| ((255 - v as u32) * (255 - k as u32) / 255) as u8;
        [f(c), f(m), f(y)]
    };
    match (cs, bits) {
        (Colours::Gray, 1) => {
            let row = w.div_ceil(8);
            if data.len() < row * h {
                return None;
            }
            for y in 0..h {
                for x in 0..w {
                    let v = if data[y * row + x / 8] >> (7 - x % 8) & 1 == 1 { 255 } else { 0 };
                    px.extend([v, v, v]);
                }
            }
        }
        (Colours::Gray, 8) => {
            let src = data.get(..w * h)?;
            px.extend(src.iter().flat_map(|&v| [v, v, v]));
        }
        (Colours::Rgb, 8) => px.extend_from_slice(data.get(..w * h * 3)?),
        (Colours::Cmyk, 8) => {
            for p in data.get(..w * h * 4)?.chunks_exact(4) {
                px.extend(cmyk(p[0], p[1], p[2], p[3]));
            }
        }
        (Colours::Indexed { components, table }, 8) => {
            for &i in data.get(..w * h)? {
                let e = table.get(i as usize * components..(i as usize + 1) * components)?;
                px.extend(match components {
                    1 => [e[0], e[0], e[0]],
                    3 => [e[0], e[1], e[2]],
                    _ => cmyk(e[0], e[1], e[2], e[3]),
                });
            }
        }
        _ => return None,
    }
    RgbImage::from_raw(w as u32, h as u32, px)
}

// --- Asking: the picture list ----------------------------------------------------------------------

/// The `n` pictures most similar to the question (`query`: its SigLIP unit vector), best first,
/// among pictures on pages up to `max_page`: (picture index, cosine similarity).
pub fn closest(vecs: &[f32], pages: &[i64], query: &[f32], n: usize, max_page: Option<i64>) -> Vec<(usize, f32)> {
    let dim = query.len();
    let mut scored: Vec<(usize, f32)> = pages
        .iter()
        .enumerate()
        .filter(|(_, &p)| max_page.map_or(true, |m| p <= m))
        .map(|(i, _)| (i, vecs[i * dim..(i + 1) * dim].iter().zip(query).map(|(a, b)| a * b).sum()))
        .collect();
    scored.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
    scored.truncate(n);
    scored
}

/// Only figure questions get a picture list: the best picture must beat the second by GAP.
pub fn stands_out(found: &[(usize, f32)]) -> bool {
    found.len() >= 2 && found[0].1 - found[1].1 >= GAP
}

/// The chunk that stands for a picture on `page`: the one the text searches ranked highest,
/// else the page's first chunk; None when the page has no text (ask.py's page_chunk).
pub fn page_chunk(page: i64, chunk_pages: &[i64], ranked: &[usize]) -> Option<usize> {
    ranked
        .iter()
        .copied()
        .find(|&i| chunk_pages[i] == page)
        .or_else(|| chunk_pages.iter().position(|&p| p == page))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decodes_gray_rgb_cmyk_indexed_and_bilevel_samples() {
        let rgb = to_rgb(2, 1, 8, &Colours::Rgb, &[1, 2, 3, 4, 5, 6]).unwrap();
        assert_eq!(rgb.into_raw(), vec![1, 2, 3, 4, 5, 6]);
        let gray = to_rgb(2, 1, 8, &Colours::Gray, &[0, 200]).unwrap();
        assert_eq!(gray.into_raw(), vec![0, 0, 0, 200, 200, 200]);
        let cmyk = to_rgb(1, 1, 8, &Colours::Cmyk, &[0, 255, 255, 0]).unwrap(); // pure red
        assert_eq!(cmyk.into_raw(), vec![255, 0, 0]);
        let palette = Colours::Indexed { components: 3, table: vec![9, 9, 9, 10, 20, 30] };
        assert_eq!(to_rgb(2, 1, 8, &palette, &[1, 0]).unwrap().into_raw(), vec![10, 20, 30, 9, 9, 9]);
        let bits = to_rgb(3, 1, 1, &Colours::Gray, &[0b1010_0000]).unwrap();
        assert_eq!(bits.into_raw(), vec![255, 255, 255, 0, 0, 0, 255, 255, 255]);
    }

    #[test]
    fn short_data_and_unknown_depths_are_skipped_not_panics() {
        assert!(to_rgb(4, 4, 8, &Colours::Rgb, &[1, 2, 3]).is_none());
        assert!(to_rgb(1, 1, 16, &Colours::Rgb, &[0; 6]).is_none());
        let palette = Colours::Indexed { components: 3, table: vec![1, 2, 3] };
        assert!(to_rgb(1, 1, 8, &palette, &[5]).is_none()); // index past the table
    }

    /// A one-page PDF drawing the given image XObjects (and one inside a form XObject).
    fn pdf_with(images: Vec<Stream>, in_form: Option<Stream>) -> (Document, ObjectId) {
        let mut doc = Document::with_version("1.5");
        let mut xobjects = Dictionary::new();
        for (n, s) in images.into_iter().enumerate() {
            xobjects.set(format!("Im{n}"), Object::Reference(doc.add_object(s)));
        }
        if let Some(s) = in_form {
            let inner_img = doc.add_object(s);
            let mut inner = Dictionary::new();
            let mut inner_x = Dictionary::new();
            inner_x.set("Deep", Object::Reference(inner_img));
            inner.set("XObject", Object::Dictionary(inner_x));
            let mut form = Dictionary::new();
            form.set("Subtype", Object::Name(b"Form".to_vec()));
            form.set("Resources", Object::Dictionary(inner));
            xobjects.set("Fm0", Object::Reference(doc.add_object(Stream::new(form, vec![]))));
        }
        let mut res = Dictionary::new();
        res.set("XObject", Object::Dictionary(xobjects));
        let mut page = Dictionary::new();
        page.set("Type", Object::Name(b"Page".to_vec()));
        page.set("Resources", Object::Dictionary(res));
        let page_id = doc.add_object(page);
        (doc, page_id)
    }

    fn rgb_image(w: i64, h: i64) -> Stream {
        let mut d = Dictionary::new();
        d.set("Subtype", Object::Name(b"Image".to_vec()));
        d.set("Width", Object::Integer(w));
        d.set("Height", Object::Integer(h));
        d.set("BitsPerComponent", Object::Integer(8));
        d.set("ColorSpace", Object::Name(b"DeviceRGB".to_vec()));
        Stream::new(d, vec![128; (w * h * 3) as usize])
    }

    #[test]
    fn finds_page_and_form_images_and_decodes_raw_rgb() {
        let (doc, page) = pdf_with(vec![rgb_image(300, 200), rgb_image(20, 20)], Some(rgb_image(250, 160)));
        let ids = image_ids(&doc, page);
        assert_eq!(ids.len(), 3);
        let big: Vec<_> = ids
            .iter()
            .map(|&id| doc.get_object(id).unwrap().as_stream().unwrap())
            .filter(|s| big_enough(&s.dict))
            .collect();
        assert_eq!(big.len(), 2); // the 20 x 20 icon is skipped
        let img = decode(&doc, big[0]).unwrap();
        assert_eq!(small(&img).dimensions(), (224, 224));
    }

    #[test]
    fn decodes_jpeg_and_skips_jpeg2000() {
        let mut jpeg = Vec::new();
        RgbImage::from_pixel(240, 180, image::Rgb([200, 30, 30]))
            .write_to(&mut std::io::Cursor::new(&mut jpeg), image::ImageFormat::Jpeg)
            .unwrap();
        let mut s = rgb_image(240, 180);
        s.content = jpeg;
        s.dict.set("Filter", Object::Name(b"DCTDecode".to_vec()));
        let (doc, _) = pdf_with(vec![], None);
        let img = decode(&doc, &s).unwrap();
        assert_eq!(img.dimensions(), (240, 180));
        assert!(img.get_pixel(10, 10).0[0] > 150);
        s.dict.set("Filter", Object::Name(b"JPXDecode".to_vec()));
        assert!(decode(&doc, &s).is_none());
    }

    #[test]
    fn picture_list_rules() {
        // Three pictures, 2-number vectors; the question points at picture 2.
        let vecs = [1.0, 0.0, 0.6, 0.8, 0.0, 1.0];
        let pages = [3, 7, 40];
        let q = [0.0, 1.0];
        assert_eq!(closest(&vecs, &pages, &q, 10, None).iter().map(|h| h.0).collect::<Vec<_>>(), vec![2, 1, 0]);
        // Spoiler Shield: page 40 is past the reader.
        assert_eq!(closest(&vecs, &pages, &q, 10, Some(10)).iter().map(|h| h.0).collect::<Vec<_>>(), vec![1, 0]);

        assert!(stands_out(&[(0, 0.30), (1, 0.27)]));
        assert!(!stands_out(&[(0, 0.30), (1, 0.29)]));
        assert!(!stands_out(&[(0, 0.30)]));

        let chunk_pages = [1, 2, 2, 5];
        assert_eq!(page_chunk(2, &chunk_pages, &[3, 2, 0]), Some(2)); // the text searches' pick
        assert_eq!(page_chunk(2, &chunk_pages, &[]), Some(1)); // else the page's first chunk
        assert_eq!(page_chunk(9, &chunk_pages, &[]), None);
    }
}
