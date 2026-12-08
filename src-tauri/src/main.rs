// Prevents an extra console window on Windows in release builds.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    if std::env::args().nth(1).as_deref() == Some("--pageturn-rag-complete") {
        if let Err(message) = pageturn_lib::run_completion_helper() {
            eprintln!("{message}");
            std::process::exit(1);
        }
        return;
    }
    // Helper mode: read one PDF's text for Ask and exit (see rag/pdf.rs).
    let args: Vec<String> = std::env::args().collect();
    if args.len() == 3 && args[1] == pageturn_lib::PDF_HELPER_FLAG {
        std::process::exit(pageturn_lib::run_pdf_helper(&args[2]));
    }
    // Helper mode: save one PDF's pictures for picture search and exit (see rag/pictures.rs).
    if args.len() == 4 && args[1] == pageturn_lib::PICTURES_HELPER_FLAG {
        std::process::exit(pageturn_lib::run_pictures_helper(&args[2], &args[3]));
    }
    pageturn_lib::run()
}
