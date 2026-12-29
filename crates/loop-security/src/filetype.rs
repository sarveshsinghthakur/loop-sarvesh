//! Guess the real file type from its first bytes, and check the last bytes.
//!
//! These checks look at structure only. They do not look for malware.

use serde::Serialize;

/// How many first bytes the scanner keeps.
pub const HEAD_LEN: usize = 64 * 1024;
/// How many last bytes the scanner keeps.
pub const TAIL_LEN: usize = 64 * 1024;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum FileKind {
    Pdf,
    Zip,
    Gzip,
    SevenZip,
    Rar,
    Png,
    Jpeg,
    Gif,
    Webp,
    Bmp,
    Mp3,
    Mp4,
    Ogg,
    Wav,
    Flac,
    Pe,
    Elf,
    MachO,
    Ole,
    Sqlite,
    Text,
    Html,
    Json,
    Xml,
    Script,
    Unknown,
}

impl FileKind {
    pub fn name(self) -> &'static str {
        match self {
            FileKind::Pdf => "PDF document",
            FileKind::Zip => "ZIP archive",
            FileKind::Gzip => "gzip stream",
            FileKind::SevenZip => "7-Zip archive",
            FileKind::Rar => "RAR archive",
            FileKind::Png => "PNG image",
            FileKind::Jpeg => "JPEG image",
            FileKind::Gif => "GIF image",
            FileKind::Webp => "WebP image",
            FileKind::Bmp => "BMP image",
            FileKind::Mp3 => "MP3 audio",
            FileKind::Mp4 => "MP4 media",
            FileKind::Ogg => "Ogg media",
            FileKind::Wav => "WAV audio",
            FileKind::Flac => "FLAC audio",
            FileKind::Pe => "Windows program (PE)",
            FileKind::Elf => "Linux program (ELF)",
            FileKind::MachO => "macOS program (Mach-O)",
            FileKind::Ole => "old Office file (OLE)",
            FileKind::Sqlite => "SQLite database",
            FileKind::Text => "plain text",
            FileKind::Html => "HTML page",
            FileKind::Json => "JSON text",
            FileKind::Xml => "XML text",
            FileKind::Script => "script text",
            FileKind::Unknown => "unknown type",
        }
    }

    pub fn mime(self) -> &'static str {
        match self {
            FileKind::Pdf => "application/pdf",
            FileKind::Zip => "application/zip",
            FileKind::Gzip => "application/gzip",
            FileKind::SevenZip => "application/x-7z-compressed",
            FileKind::Rar => "application/vnd.rar",
            FileKind::Png => "image/png",
            FileKind::Jpeg => "image/jpeg",
            FileKind::Gif => "image/gif",
            FileKind::Webp => "image/webp",
            FileKind::Bmp => "image/bmp",
            FileKind::Mp3 => "audio/mpeg",
            FileKind::Mp4 => "video/mp4",
            FileKind::Ogg => "application/ogg",
            FileKind::Wav => "audio/wav",
            FileKind::Flac => "audio/flac",
            FileKind::Pe => "application/vnd.microsoft.portable-executable",
            FileKind::Elf => "application/x-elf",
            FileKind::MachO => "application/x-mach-binary",
            FileKind::Ole => "application/x-ole-storage",
            FileKind::Sqlite => "application/vnd.sqlite3",
            FileKind::Text => "text/plain",
            FileKind::Html => "text/html",
            FileKind::Json => "application/json",
            FileKind::Xml => "application/xml",
            FileKind::Script => "text/x-script",
            FileKind::Unknown => "application/octet-stream",
        }
    }

    pub fn extensions(self) -> &'static [&'static str] {
        match self {
            FileKind::Pdf => &["pdf"],
            FileKind::Zip => &[
                "zip", "docx", "xlsx", "pptx", "odt", "ods", "odp", "jar", "apk", "epub", "whl",
                "ipa", "xpi", "vsix", "nupkg",
            ],
            FileKind::Gzip => &["gz", "tgz"],
            FileKind::SevenZip => &["7z"],
            FileKind::Rar => &["rar"],
            FileKind::Png => &["png", "apng"],
            FileKind::Jpeg => &["jpg", "jpeg", "jpe", "jfif"],
            FileKind::Gif => &["gif"],
            FileKind::Webp => &["webp"],
            FileKind::Bmp => &["bmp", "dib"],
            FileKind::Mp3 => &["mp3"],
            FileKind::Mp4 => &["mp4", "m4a", "m4v", "mov", "3gp"],
            FileKind::Ogg => &["ogg", "oga", "opus"],
            FileKind::Wav => &["wav"],
            FileKind::Flac => &["flac"],
            FileKind::Pe => &[
                "exe", "dll", "sys", "scr", "ocx", "cpl", "drv", "efi", "com",
            ],
            FileKind::Elf => &["elf", "so", "ko", "o"],
            FileKind::MachO => &["macho", "dylib", "o"],
            FileKind::Ole => &["doc", "xls", "ppt", "msi", "msg", "vsd"],
            FileKind::Sqlite => &["db", "sqlite", "sqlite3"],
            FileKind::Text => &[
                "txt", "md", "markdown", "csv", "tsv", "log", "ini", "cfg", "conf", "toml", "yaml",
                "yml", "rst", "html",
            ],
            FileKind::Html => &["html", "htm", "xhtml"],
            FileKind::Json => &["json", "jsonl"],
            FileKind::Xml => &["xml", "svg", "xsd", "rss"],
            FileKind::Script => &[
                "ps1", "psm1", "bat", "cmd", "sh", "bash", "zsh", "py", "rb", "pl", "php", "js",
                "mjs", "vbs", "wsf", "hta",
            ],
            FileKind::Unknown => &[],
        }
    }

    pub fn is_executable(self) -> bool {
        matches!(
            self,
            FileKind::Pe | FileKind::Elf | FileKind::MachO | FileKind::Script
        )
    }

    pub fn is_textual(self) -> bool {
        matches!(
            self,
            FileKind::Text | FileKind::Html | FileKind::Json | FileKind::Xml | FileKind::Script
        )
    }
}

/// Guess the type from the first bytes.
pub fn sniff(head: &[u8]) -> FileKind {
    if head.starts_with(b"%PDF-") {
        return FileKind::Pdf;
    }
    if head.starts_with(b"MZ") {
        return FileKind::Pe;
    }
    if head.starts_with(b"\x7fELF") {
        return FileKind::Elf;
    }
    if head.len() >= 4 {
        let magic = u32::from_be_bytes([head[0], head[1], head[2], head[3]]);
        if matches!(magic, 0xfeed_face | 0xfeed_facf | 0xcefa_edfe | 0xcffa_edfe) {
            return FileKind::MachO;
        }
    }
    if head.starts_with(b"PK\x03\x04")
        || head.starts_with(b"PK\x05\x06")
        || head.starts_with(b"PK\x07\x08")
    {
        return FileKind::Zip;
    }
    if head.starts_with(b"\x1f\x8b") {
        return FileKind::Gzip;
    }
    if head.starts_with(b"7z\xbc\xaf\x27\x1c") {
        return FileKind::SevenZip;
    }
    if head.starts_with(b"Rar!\x1a\x07") {
        return FileKind::Rar;
    }
    if head.starts_with(b"\x89PNG\r\n\x1a\n") {
        return FileKind::Png;
    }
    if head.starts_with(&[0xFF, 0xD8, 0xFF]) {
        return FileKind::Jpeg;
    }
    if head.starts_with(b"GIF87a") || head.starts_with(b"GIF89a") {
        return FileKind::Gif;
    }
    if head.len() >= 12 && &head[0..4] == b"RIFF" && &head[8..12] == b"WEBP" {
        return FileKind::Webp;
    }
    if head.len() >= 12 && &head[0..4] == b"RIFF" && &head[8..12] == b"WAVE" {
        return FileKind::Wav;
    }
    if head.starts_with(b"BM") && head.len() >= 14 {
        return FileKind::Bmp;
    }
    if head.starts_with(b"ID3") {
        return FileKind::Mp3;
    }
    if head.len() >= 2 && head[0] == 0xFF && (head[1] & 0xE0) == 0xE0 {
        return FileKind::Mp3;
    }
    if head.len() >= 8 && &head[4..8] == b"ftyp" {
        return FileKind::Mp4;
    }
    if head.starts_with(b"OggS") {
        return FileKind::Ogg;
    }
    if head.starts_with(b"fLaC") {
        return FileKind::Flac;
    }
    if head.starts_with(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") {
        return FileKind::Ole;
    }
    if head.starts_with(b"SQLite format 3\x00") {
        return FileKind::Sqlite;
    }

    if !looks_text(head) {
        return FileKind::Unknown;
    }
    let start = head.trim_ascii_start();
    if starts_with_ignore_case(start, b"<!doctype html") || starts_with_ignore_case(start, b"<html")
    {
        FileKind::Html
    } else if start.starts_with(b"<?xml") || start.starts_with(b"<svg") {
        FileKind::Xml
    } else if start.starts_with(b"#!")
        || starts_with_ignore_case(start, b"@echo off")
        || start.starts_with(b"<#")
    {
        FileKind::Script
    } else if (start.starts_with(b"{") || start.starts_with(b"["))
        && serde_json::from_slice::<serde_json::Value>(head).is_ok()
    {
        FileKind::Json
    } else {
        FileKind::Text
    }
}

/// True when the bytes look like text and not like a binary file.
pub fn looks_text(head: &[u8]) -> bool {
    if head.is_empty() {
        return true;
    }
    let mut odd = 0usize;
    for &byte in head {
        if byte == 0 {
            return false;
        }
        if byte < 0x09 || (byte > 0x0d && byte < 0x20) {
            odd += 1;
        }
    }
    (odd as f64) / (head.len() as f64) < 0.01
}

fn starts_with_ignore_case(hay: &[u8], needle: &[u8]) -> bool {
    hay.len() >= needle.len() && hay[..needle.len()].eq_ignore_ascii_case(needle)
}

/// What the last bytes of the file say about it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EndCheck {
    /// The end marker is there.
    Complete,
    /// The file stops too early, or a length field does not agree.
    Broken(String),
    /// This type has no end marker to check.
    NotApplicable,
}

pub fn check_end(kind: FileKind, head: &[u8], tail: &[u8], size: u64) -> EndCheck {
    let has = |needle: &[u8]| tail.windows(needle.len()).any(|w| w == needle);
    match kind {
        FileKind::Pdf => {
            if has(b"%%EOF") {
                EndCheck::Complete
            } else {
                EndCheck::Broken("there is no %%EOF marker at the end".into())
            }
        }
        FileKind::Zip => {
            if has(b"PK\x05\x06") {
                EndCheck::Complete
            } else {
                EndCheck::Broken("there is no end-of-archive record".into())
            }
        }
        FileKind::Png => {
            if tail.ends_with(&[0, 0, 0, 0, b'I', b'E', b'N', b'D', 0xAE, 0x42, 0x60, 0x82]) {
                EndCheck::Complete
            } else {
                EndCheck::Broken("the IEND chunk is missing".into())
            }
        }
        FileKind::Jpeg => {
            if tail.ends_with(&[0xFF, 0xD9]) {
                EndCheck::Complete
            } else {
                EndCheck::Broken("the JPEG end marker is missing".into())
            }
        }
        FileKind::Gif => {
            if tail.last() == Some(&0x3B) {
                EndCheck::Complete
            } else {
                EndCheck::Broken("the GIF trailer is missing".into())
            }
        }
        FileKind::Gzip => {
            if size < 18 {
                EndCheck::Broken("a gzip stream needs at least 18 bytes".into())
            } else {
                EndCheck::Complete
            }
        }
        FileKind::Wav | FileKind::Webp => {
            if head.len() < 8 {
                return EndCheck::Broken("the RIFF header is too short".into());
            }
            let declared = u32::from_le_bytes([head[4], head[5], head[6], head[7]]) as u64 + 8;
            if declared > size {
                EndCheck::Broken(format!(
                    "the RIFF length says {declared} bytes, but the file has {size}"
                ))
            } else {
                EndCheck::Complete
            }
        }
        FileKind::Mp4 => {
            if head.len() < 8 {
                EndCheck::Broken("the first box header is too short".into())
            } else {
                let box_size = u32::from_be_bytes([head[0], head[1], head[2], head[3]]) as u64;
                if box_size < 8 || box_size > size {
                    EndCheck::Broken(format!(
                        "the first box says {box_size} bytes, but the file has {size}"
                    ))
                } else {
                    EndCheck::Complete
                }
            }
        }
        FileKind::Pe => {
            if size < 64 {
                EndCheck::Broken("a PE file needs at least 64 bytes".into())
            } else {
                EndCheck::Complete
            }
        }
        FileKind::Elf => {
            if size < 52 {
                EndCheck::Broken("an ELF file needs at least 52 bytes".into())
            } else {
                EndCheck::Complete
            }
        }
        FileKind::Ole => {
            if size < 512 {
                EndCheck::Broken("an OLE file needs at least 512 bytes".into())
            } else {
                EndCheck::Complete
            }
        }
        _ => EndCheck::NotApplicable,
    }
}

/// A note about the PE header, or `None` when the header is in place.
pub fn pe_note(head: &[u8], size: u64) -> Option<String> {
    if head.len() < 0x40 {
        return None;
    }
    let offset = u32::from_le_bytes([head[0x3c], head[0x3d], head[0x3e], head[0x3f]]) as usize;
    if (offset as u64) + 4 > size {
        return Some(format!(
            "the header offset {offset} points past the end of the file"
        ));
    }
    if offset + 4 <= head.len() && &head[offset..offset + 4] != b"PE\0\0" {
        return Some("the file starts with MZ but has no PE header".into());
    }
    None
}

/// A note about the ELF header, or `None` when the header is in place.
pub fn elf_note(head: &[u8]) -> Option<String> {
    if head.len() < 6 {
        return None;
    }
    let class = head[4];
    let data = head[5];
    if class != 1 && class != 2 {
        return Some(format!("the ELF class byte {class} is not valid"));
    }
    if data != 1 && data != 2 {
        return Some(format!("the ELF data byte {data} is not valid"));
    }
    None
}

/// True when a ZIP entry in the first bytes asks for a password.
pub fn zip_encrypted(head: &[u8]) -> bool {
    for (index, window) in head.windows(4).enumerate() {
        if window != b"PK\x03\x04" {
            continue;
        }
        let flags_at = index + 6;
        if flags_at + 2 <= head.len() {
            let flags = u16::from_le_bytes([head[flags_at], head[flags_at + 1]]);
            if flags & 1 == 1 {
                return true;
            }
        }
    }
    false
}

/// True when a name extension is a program type.
pub fn extension_is_program(ext: &str) -> bool {
    matches!(
        ext.to_ascii_lowercase().as_str(),
        "exe"
            | "dll"
            | "scr"
            | "com"
            | "cpl"
            | "sys"
            | "bat"
            | "cmd"
            | "ps1"
            | "psm1"
            | "vbs"
            | "vbe"
            | "js"
            | "jse"
            | "wsf"
            | "wsh"
            | "msi"
            | "msp"
            | "mst"
            | "pif"
            | "lnk"
            | "hta"
            | "jar"
            | "msix"
            | "appx"
            | "run"
    )
}

/// True when a name extension is a fixed binary type.
pub fn extension_is_binary(ext: &str) -> bool {
    matches!(
        ext.to_ascii_lowercase().as_str(),
        "pdf"
            | "zip"
            | "rar"
            | "7z"
            | "gz"
            | "tgz"
            | "bz2"
            | "xz"
            | "tar"
            | "png"
            | "jpg"
            | "jpeg"
            | "gif"
            | "webp"
            | "bmp"
            | "ico"
            | "mp3"
            | "mp4"
            | "m4a"
            | "wav"
            | "flac"
            | "ogg"
            | "avi"
            | "mkv"
            | "mov"
            | "doc"
            | "docx"
            | "xls"
            | "xlsx"
            | "ppt"
            | "pptx"
            | "odt"
            | "iso"
            | "img"
            | "dmg"
            | "cab"
            | "deb"
            | "rpm"
            | "apk"
            | "epub"
            | "sqlite"
            | "db"
            | "pyc"
            | "class"
    )
}

/// True when the bytes are a known type and the name extension does not fit.
pub fn extension_conflicts(kind: FileKind, ext: &str) -> bool {
    let ext = ext.to_ascii_lowercase();
    if ext.is_empty() || kind == FileKind::Unknown {
        return false;
    }
    if kind.extensions().contains(&ext.as_str()) {
        return false;
    }
    // Plain text takes many names. Flag it only when the name claims a
    // program or a fixed binary type.
    if kind.is_textual() && !extension_is_program(&ext) && !extension_is_binary(&ext) {
        return false;
    }
    true
}

/// The name looks like `invoice.pdf.exe`: a document name with a program suffix.
pub fn double_extension(name: &str) -> Option<String> {
    let parts: Vec<&str> = name.split('.').collect();
    if parts.len() < 3 {
        return None;
    }
    let last = parts[parts.len() - 1];
    let before = parts[parts.len() - 2];
    if extension_is_program(last) && !extension_is_program(before) && !before.is_empty() {
        return Some(last.to_ascii_lowercase());
    }
    None
}
