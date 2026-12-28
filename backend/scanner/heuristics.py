"""Built-in heuristic scanner: file-type risk, suspicious patterns, secrets,
obfuscation, dangerous code/config. Pure static analysis; no execution.

These are heuristics, not malware signatures. Findings are labeled with honest
confidence levels and never claim a file is 'clean' just because nothing fired.
"""
from __future__ import annotations

import re
from pathlib import Path

from backend.scanner.base import BaseScanner, Finding, ScanContext

# Extensions that can execute code or are commonly abused.
EXECUTABLE_EXTS = {
    ".exe", ".dll", ".scr", ".com", ".bat", ".cmd", ".ps1", ".psm1",
    ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".msi",
    ".jar", ".app", ".sh", ".bash", ".py", ".rb", ".pl", ".php",
}
DOUBLE_EXT_RE = re.compile(r"\.(pdf|doc|docx|xls|xlsx|txt|jpg|png|zip)\.(exe|scr|bat|cmd|js|vbs|ps1|hta|com)$", re.IGNORECASE)

# Secret patterns (well-known formats).
SECRET_PATTERNS: list[tuple[str, re.Pattern, str]] = [
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "High"),
    ("AWS Secret Key", re.compile(r"(?i)aws(.{0,20})?(secret|private)?(.{0,20})?['\"][0-9a-zA-Z/+]{40}['\"]"), "High"),
    ("Private Key Block", re.compile(r"-----BEGIN (RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"), "Critical"),
    ("GitHub Token", re.compile(r"\bghp_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "High"),
    ("Slack Token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "High"),
    ("Google API Key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "High"),
    ("Generic API Key Assignment", re.compile(r"(?i)(api[_-]?key|apikey|secret[_-]?key|access[_-]?token)\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]"), "Medium"),
    ("Hardcoded Password", re.compile(r"(?i)(password|passwd|pwd)\s*[:=]\s*['\"][^'\"]{6,}['\"]"), "Medium"),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "Medium"),
    ("Stripe Key", re.compile(r"\b(sk|rk)_(live|test)_[A-Za-z0-9]{20,}\b"), "High"),
]

# Obfuscation / suspicious code patterns.
OBFUSCATION_PATTERNS: list[tuple[str, re.Pattern, str, str]] = [
    ("Base64 eval/exec", re.compile(r"(?i)(eval|exec|execute)\s*\(\s*(base64|atob|b64decode|FromBase64String)"), "High", "Decodes and executes base64 content — common malware technique."),
    ("PowerShell encoded command", re.compile(r"(?i)powershell(\.exe)?\s+.{0,80}-(enc|encodedcommand|e)\s+[A-Za-z0-9+/=]{40,}"), "High", "PowerShell launched with an encoded command payload."),
    ("PowerShell download cradle", re.compile(r"(?i)(IEX|Invoke-Expression).{0,120}(DownloadString|Net\.WebClient|Invoke-WebRequest)"), "High", "Downloads and executes remote code in memory."),
    ("Long base64 blob", re.compile(r"[A-Za-z0-9+/]{300,}={0,2}"), "Medium", "Large base64 blob may hide an embedded payload."),
    ("chr() concatenation chain", re.compile(r"(chr\(\d+\)\s*\+\s*){6,}"), "Medium", "Character-code concatenation used to obfuscate strings."),
    ("String.fromCharCode chain", re.compile(r"(String\.fromCharCode\([\d,\s]+\)\s*\+?\s*){4,}"), "Medium", "Character-code construction used to obfuscate strings."),
    ("Hex-escaped payload", re.compile(r"(\\x[0-9a-fA-F]{2}){20,}"), "Medium", "Long hex-escaped byte sequence may hide a payload."),
]

# Dangerous source-code patterns (language-aware).
DANGEROUS_CODE: list[tuple[str, re.Pattern, str, str, str]] = [
    ("Python eval/exec of input", re.compile(r"(?m)^\s*(eval|exec)\s*\("), "python", "High", "Dynamic code execution can run arbitrary instructions."),
    ("Python shell=True", re.compile(r"subprocess\.[a-zA-Z_]+\([^)]*shell\s*=\s*True"), "python", "Medium", "Shell invocation risks command injection if inputs are untrusted."),
    ("Python os.system", re.compile(r"os\.system\s*\("), "python", "Medium", "os.system runs a shell command; prefer subprocess with an argument list."),
    ("Python pickle load", re.compile(r"pickle\.loads?\s*\("), "python", "Medium", "Unpickling untrusted data can execute arbitrary code."),
    ("Python yaml.load unsafe", re.compile(r"yaml\.load\s*\((?![^)]*Loader\s*=\s*(yaml\.)?SafeLoader)"), "python", "Medium", "yaml.load without SafeLoader can construct arbitrary objects."),
    ("Python requests verify=False", re.compile(r"verify\s*=\s*False"), "python", "Medium", "TLS certificate verification disabled — vulnerable to MITM."),
    ("JS eval", re.compile(r"\beval\s*\("), "javascript", "Medium", "eval executes arbitrary strings as code."),
    ("JS child_process exec", re.compile(r"child_process[.\s\S]{0,40}\bexec(Sync)?\s*\("), "javascript", "Medium", "Spawns a shell; command injection risk with untrusted input."),
    ("JS innerHTML assignment", re.compile(r"\.innerHTML\s*="), "javascript", "Low", "innerHTML assignment can introduce XSS if content is untrusted."),
    ("SQL string concatenation", re.compile(r"(?i)(SELECT|INSERT|UPDATE|DELETE)\s.{0,120}['\"]\s*\+\s*\w"), "generic", "Medium", "SQL built by string concatenation — SQL injection risk."),
]

# Dangerous configuration patterns.
CONFIG_PATTERNS: list[tuple[str, re.Pattern, str, str]] = [
    ("Debug enabled", re.compile(r"(?im)^\s*DEBUG\s*=\s*True"), "Medium", "Debug mode enabled — may leak sensitive information."),
    ("CORS wildcard", re.compile(r"(?i)(Access-Control-Allow-Origin|allow_origins)\s*[:=]\s*['\"]?\*"), "Medium", "CORS allows any origin."),
    ("Bind all interfaces", re.compile(r"(?i)(host|bind)\s*[:=]\s*['\"]?0\.0\.0\.0"), "Low", "Service binds to all network interfaces."),
    ("TLS verification disabled", re.compile(r"(?i)(rejectUnauthorized|NODE_TLS_REJECT_UNAUTHORIZED|ssl_verify)\s*[:=]\s*(false|0|['\"]?0)"), "Medium", "TLS verification disabled."),
]

LANG_BY_EXT = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript", ".ts": "javascript",
    ".tsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ps1": "powershell", ".psm1": "powershell", ".bat": "batch", ".cmd": "batch",
    ".sh": "shell", ".bash": "shell", ".rb": "ruby", ".php": "php", ".java": "java",
    ".go": "go", ".rs": "rust", ".c": "c", ".cpp": "cpp", ".cs": "csharp",
}


class HeuristicScanner(BaseScanner):
    name = "heuristics"
    description = "Built-in static heuristics: file-type risk, secrets, obfuscation, dangerous code/config."

    def scan(self, path: Path, ctx: ScanContext) -> list[Finding]:
        findings: list[Finding] = []
        ext = path.suffix.lower()
        name = path.name

        def mk(**kw) -> Finding:
            base = dict(scanner=self.name, file_path=str(path), file_name=name,
                        file_type=ctx.file_type, file_size=ctx.size, sha256=ctx.sha256)
            base.update(kw)
            return Finding(**base)

        # Double extension masquerading
        if DOUBLE_EXT_RE.search(name):
            findings.append(mk(
                detection_status="suspicious", threat_category="Masquerading / double extension",
                severity="High", confidence="high",
                evidence=[{"location": "filename", "snippet": name}],
                explanation="The filename uses a double extension to disguise an executable as a document.",
                remediation="Do not open this file. Quarantine it and verify its origin.",
                auto_remediable=False,
            ))

        # Executable / script type informational
        if ext in EXECUTABLE_EXTS:
            findings.append(mk(
                detection_status="info", threat_category="Executable / script file type",
                severity="Informational", confidence="high",
                evidence=[{"location": "extension", "snippet": ext}],
                explanation=f"'{ext}' files can execute code. This is not a detection of malware by itself.",
                remediation="Only run files from trusted sources. Scan with an antivirus engine for confirmation.",
                auto_remediable=False,
            ))

        if not ctx.is_text or ctx.text is None:
            return findings

        text = ctx.text
        lines = text.splitlines()

        def line_of(pos: int) -> int:
            return text.count("\n", 0, pos) + 1

        def snippet_around(pos: int, width: int = 120) -> str:
            start = max(0, pos - 20)
            return text[start:start + width].replace("\n", " ")

        # Secrets
        for label, pat, sev in SECRET_PATTERNS:
            for m in pat.finditer(text):
                ln = line_of(m.start())
                findings.append(mk(
                    detection_status="suspicious", threat_category=f"Exposed secret: {label}",
                    severity=sev, confidence="medium" if "Generic" in label or "Password" in label else "high",
                    evidence=[{"location": f"line {ln}", "snippet": _mask_secret(m.group(0))}],
                    explanation=f"A value matching the {label} format was found in the file.",
                    remediation="Remove the secret from source, rotate/revoke it, and load it from a secret manager or environment variable.",
                    auto_remediable=True,
                ))

        # Obfuscation
        for label, pat, sev, expl in OBFUSCATION_PATTERNS:
            for m in pat.finditer(text):
                ln = line_of(m.start())
                findings.append(mk(
                    detection_status="suspicious", threat_category=f"Obfuscation: {label}",
                    severity=sev, confidence="medium",
                    evidence=[{"location": f"line {ln}", "snippet": snippet_around(m.start())}],
                    explanation=expl,
                    remediation="Inspect the decoded content manually. Do not execute the file.",
                    auto_remediable=False,
                ))

        # Dangerous code (language-aware)
        lang = LANG_BY_EXT.get(ext, "generic")
        for label, pat, plang, sev, expl in DANGEROUS_CODE:
            if plang not in (lang, "generic"):
                continue
            for m in pat.finditer(text):
                ln = line_of(m.start())
                findings.append(mk(
                    detection_status="vulnerability", threat_category=label,
                    severity=sev, confidence="medium",
                    evidence=[{"location": f"line {ln}", "snippet": snippet_around(m.start())}],
                    explanation=expl,
                    remediation="Review and refactor to a safe alternative. See scanner-specific guidance.",
                    auto_remediable=False,
                ))

        # Dangerous config
        for label, pat, sev, expl in CONFIG_PATTERNS:
            for m in pat.finditer(text):
                ln = line_of(m.start())
                findings.append(mk(
                    detection_status="vulnerability", threat_category=f"Configuration: {label}",
                    severity=sev, confidence="medium",
                    evidence=[{"location": f"line {ln}", "snippet": snippet_around(m.start())}],
                    explanation=expl,
                    remediation="Harden the configuration for production use.",
                    auto_remediable=False,
                ))

        return findings


def _mask_secret(s: str) -> str:
    if len(s) <= 8:
        return "•" * len(s)
    return s[:4] + "•" * 8 + s[-4:]