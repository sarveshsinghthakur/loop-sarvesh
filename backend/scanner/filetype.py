"""File-type detection via magic bytes + extension."""
from __future__ import annotations

from pathlib import Path

MAGIC = [
    (b"MZ", "PE executable"),
    (b"\x7fELF", "ELF executable"),
    (b"\xca\xfe\xba\xbe", "Java class / Mach-O"),
    (b"PK\x03\x04", "ZIP archive"),
    (b"%PDF", "PDF document"),
    (b"\xd0\xcf\x11\xe0", "OLE document (Office)"),
    (b"\x89PNG", "PNG image"),
    (b"\xff\xd8\xff", "JPEG image"),
    (b"GIF8", "GIF image"),
    (b"Rar!", "RAR archive"),
    (b"\x1f\x8b", "GZIP archive"),
    (b"BZh", "BZIP2 archive"),
    (b"\xfd7zXZ", "XZ archive"),
    (b"7z\xbc\xaf\x27\x1c", "7z archive"),
    (b"<!DOCTYPE html", "HTML document"),
    (b"<html", "HTML document"),
]

EXT_MAP = {
    ".py": "Python source", ".js": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript (React)",
    ".jsx": "JavaScript (React)", ".ps1": "PowerShell script", ".sh": "Shell script",
    ".bat": "Batch script", ".cmd": "Command script", ".vbs": "VBScript",
    ".exe": "PE executable", ".dll": "DLL", ".pdf": "PDF document",
    ".zip": "ZIP archive", ".tar": "TAR archive", ".gz": "GZIP archive",
    ".doc": "Word document", ".xls": "Excel workbook", ".docx": "Word document",
    ".xlsx": "Excel workbook", ".json": "JSON", ".xml": "XML",
    ".html": "HTML document", ".htm": "HTML document", ".csv": "CSV data",
    ".txt": "Text", ".md": "Markdown", ".yml": "YAML", ".yaml": "YAML",
    ".toml": "TOML", ".ini": "INI config", ".env": "Environment file",
    ".crt": "Certificate", ".pem": "PEM file", ".key": "Private key",
    ".jar": "JAR archive", ".iso": "ISO image",
}

TEXT_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".ps1", ".psm1",
    ".sh", ".bash", ".bat", ".cmd", ".vbs", ".rb", ".php", ".java", ".go",
    ".rs", ".c", ".cpp", ".cs", ".txt", ".md", ".json", ".xml", ".yml",
    ".yaml", ".toml", ".ini", ".cfg", ".conf", ".env", ".html", ".htm",
    ".css", ".csv", ".sql", ".gitignore", ".dockerfile",
}


def detect_type(path: Path, head: bytes) -> str:
    for sig, label in MAGIC:
        if head.startswith(sig):
            return label
    ext = path.suffix.lower()
    return EXT_MAP.get(ext, f"File ({ext or 'no extension'})")


def is_text_file(path: Path, head: bytes) -> bool:
    ext = path.suffix.lower()
    if ext in TEXT_EXTS:
        return True
    if ext:
        return False
    # sniff: no NUL bytes in first 512 and mostly printable
    sample = head[:512]
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def read_text(path: Path, limit: int = 2 * 1024 * 1024) -> str:
    """Read up to `limit` bytes of text. Larger files are truncated for analysis."""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read(limit)