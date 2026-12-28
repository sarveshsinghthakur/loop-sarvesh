"""Optional external scanners. Each adapter probes for the tool at runtime and
reports availability honestly. Missing tools are skipped — never faked.

No scanner ever executes the file being scanned. All subprocess calls are made
with an explicit argument list (never a shell) and a hard timeout.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from backend.core.logging import get_logger
from backend.scanner.base import BaseScanner, Finding, ScanContext
from backend.scanner.heuristics import HeuristicScanner
from backend.scanner.tools_resolve import find_tool, subprocess_env

log = get_logger("scanners")


def _which(name: str) -> str | None:
    """Find a trusted scanner executable (PATH, pip user Scripts, known dirs)."""
    return find_tool(name)


def _long(path: Path) -> str:
    """Return a resolved path string.

    Windows temp dirs are sometimes returned with 8.3 short names
    (``SARVES~1``); ClamAV and YARA can fail to open those. Resolving to the
    full path avoids that.
    """
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


# --------------------------------------------------------------------------- ClamAV
def _clamav_database_dir() -> str | None:
    """Locate a readable ClamAV signature database.

    Order: explicit env override, LOOP's per-user data dir (where
    setup-windows.ps1 / setup-linux.sh seed freshclam), then the system default.
    """
    candidates: list[Path] = []
    if os.environ.get("LOOP_CLAMAV_DB"):
        candidates.append(Path(os.environ["LOOP_CLAMAV_DB"]))
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA", "")
        if base:
            candidates.append(Path(base) / "LOOP" / "clamav" / "database")
    else:
        candidates.append(Path.home() / ".local" / "share" / "LOOP" / "clamav" / "database")
        candidates.append(Path("/var/lib/clamav"))
    candidates += [Path(r"C:\Program Files\ClamAV\database"), Path(r"C:\Program Files (x86)\ClamAV\database")]
    for d in candidates:
        try:
            if d.is_dir() and any(p.name.endswith((".cvd", ".cld", ".ndb", ".hdb")) for p in d.iterdir()):
                return str(d)
        except OSError:
            continue
    return None


class ClamAVScanner(BaseScanner):
    """ClamAV via clamd (preferred) or clamscan subprocess.

    Never executes the scanned file. clamd INSTREAM streams bytes to the
    daemon; clamscan reads the file itself. Both are trusted binaries.
    """
    name = "clamav"
    description = "ClamAV antivirus engine (clamd socket or clamscan CLI)."

    def __init__(self):
        self._clamd = None
        self._clamscan = _which("clamscan")
        self._db = _clamav_database_dir()
        self._batch_hits: dict[str, str] = {}
        self._batch_errors: set[str] = set()
        self._batch_ready = False
        self._probe_clamd()

    def _probe_clamd(self) -> None:
        try:
            import clamd  # type: ignore

            cd = clamd.ClamdUnixSocket()
            cd.ping()
            self._clamd = cd
            return
        except Exception:
            pass
        try:
            import clamd  # type: ignore

            cd = clamd.ClamdNetworkSocket()
            cd.ping()
            self._clamd = cd
        except Exception:
            self._clamd = None

    def available(self) -> tuple[bool, str]:
        if self._clamd is not None:
            return True, ""
        if self._clamscan:
            if self._db:
                return True, "clamd not running; falling back to clamscan CLI (slower)"
            return False, (
                "clamscan found but no virus database is available. Run "
                "`freshclam --config-file=<LOOP data dir>\\clamav\\freshclam.conf` "
                "or run scripts/setup-windows.ps1 / scripts/setup-linux.sh."
            )
        return False, "ClamAV not found. Install ClamAV and start clamd, or put clamscan on PATH."

    def prepare_batch(self, paths: list[Path]) -> None:
        """Run clamscan once for the whole scan (CLI startup is ~25-30 s).

        ``clamscan`` loads its signature database on every invocation. Scanning
        files one at a time would pay that cost per file, so the engine calls
        this once and ``scan()`` reads the cached verdicts. Falls back to
        per-file scanning only for paths the batch could not open.
        """
        self._batch_hits = {}
        self._batch_errors = set()
        self._batch_ready = False
        if self._clamd is not None or not self._clamscan or not self._db:
            return
        keys = {self._key(p) for p in paths}
        if not keys:
            self._batch_ready = True
            return
        paths_by_key = {self._key(p): p for p in paths}
        chunk: list[Path] = []
        for p in paths:
            chunk.append(p)
            # Keep the argv well below Windows' 32k command-line limit.
            if len(chunk) >= 150:
                self._run_batch(chunk, paths_by_key)
                chunk = []
        if chunk:
            self._run_batch(chunk, paths_by_key)
        self._batch_ready = True

    @staticmethod
    def _key(path: Path) -> str:
        return os.path.normcase(_long(path))

    def _run_batch(self, chunk: list[Path], paths_by_key: dict[str, Path]) -> None:
        try:
            proc = subprocess.run(
                [self._clamscan, "--no-summary", "-i", "--database", self._db, *[_long(p) for p in chunk]],
                capture_output=True, text=True, timeout=900, check=False,
            )
        except Exception as exc:
            log.warning("clamscan batch failed: %s", exc)
            for p in chunk:
                self._batch_errors.add(self._key(p))
            return
        for line in proc.stdout.splitlines():
            m = re.search(r"^(.+?): (.+) FOUND$", line)
            if m:
                key = os.path.normcase(m.group(1).strip())
                if key in paths_by_key:
                    self._batch_hits[key] = m.group(2).strip()
        # ClamAV prints unreadable files as "path: Can't open file" or similar
        # on stderr; scan() retries those individually via stdin.
        for line in (proc.stderr or "").splitlines():
            m = re.match(r"^(.+?): (.+)$", line)
            if m and os.path.normcase(m.group(1).strip()) in paths_by_key:
                self._batch_errors.add(os.path.normcase(m.group(1).strip()))

    def scan(self, path: Path, ctx: ScanContext) -> list[Finding]:
        out: list[Finding] = []
        if self._clamd is not None:
            try:
                res = self._clamd.instream(open(path, "rb"))
                status, sig = (res.get("stream") or ("", ""))
                if status == "FOUND":
                    out.append(self._finding(path, ctx, sig))
            except Exception as exc:
                log.warning("clamd scan failed for %s: %s", path.name, exc)
            return out
        if self._batch_ready:
            key = self._key(path)
            if key in self._batch_hits:
                out.append(self._finding(path, ctx, self._batch_hits[key]))
                return out
            if key not in self._batch_errors:
                return out
        if self._clamscan and self._db:
            try:
                proc = subprocess.run(
                    [self._clamscan, "--no-summary", "-i", "--database", self._db, _long(path)],
                    capture_output=True, text=True, timeout=300, check=False,
                )
                for line in proc.stdout.splitlines():
                    m = re.search(r"^(.+?): (.+) FOUND$", line)
                    if m:
                        out.append(self._finding(path, ctx, m.group(2).strip()))
                if not out and proc.returncode not in (0, 1) and ("Can't open file" in (proc.stderr or "") or "Invalid argument" in (proc.stderr or "")):
                    # Path could not be opened by clamscan (e.g. non-ASCII/8.3
                    # on some Windows setups). Stream the bytes over stdin.
                    try:
                        with open(path, "rb") as fh:
                            proc2 = subprocess.run(
                                [self._clamscan, "--no-summary", "-i", "--database", self._db, "-"],
                                stdin=fh, capture_output=True, text=True, timeout=300, check=False,
                            )
                        for line in proc2.stdout.splitlines():
                            m = re.search(r"^(.+?): (.+) FOUND$", line)
                            if m:
                                out.append(self._finding(path, ctx, m.group(2).strip()))
                    except Exception as exc2:
                        log.warning("clamscan stdin fallback failed for %s: %s", path.name, exc2)
            except Exception as exc:
                log.warning("clamscan failed for %s: %s", path.name, exc)
        return out

    def _finding(self, path, ctx, sig) -> Finding:
        return Finding(
            scanner=self.name, file_path=str(path), file_name=path.name,
            file_type=ctx.file_type, file_size=ctx.size, sha256=ctx.sha256,
            detection_status="confirmed", threat_category=f"Malware: {sig}",
            severity="High", confidence="high",
            evidence=[{"location": "file", "snippet": sig}],
            explanation=f"ClamAV detected signature '{sig}'. Treat the file as malicious.",
            remediation="Quarantine the file. Do not execute it. Verify with additional engines.",
            auto_remediable=False,
        )


# --------------------------------------------------------------------------- YARA
_YARA_SEV = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low", "test": "High"}


class YaraScanner(BaseScanner):
    """YARA pattern scanner. Loads rules from backend/scanner/rules/*.yar."""

    name = "yara"
    description = "YARA rule-based pattern detection (built-in rules in backend/scanner/rules)."

    def __init__(self, rules_dir: str | None = None):
        self._rules = None
        self._err = ""
        try:
            import yara  # type: ignore

            rules_dir = rules_dir or str(Path(__file__).parent / "rules")
            files = {p.stem: str(p) for p in Path(rules_dir).glob("*.yar")} if Path(rules_dir).exists() else {}
            if files:
                self._rules = yara.compile(filepaths=files)
            else:
                self._err = "no .yar rule files found"
        except ImportError:
            self._err = "yara-python not installed. Run: pip install yara-python"
        except Exception as exc:
            self._err = f"YARA rule compilation failed: {exc}"
            log.info("YARA not available: %s", exc)

    def available(self) -> tuple[bool, str]:
        if self._rules is not None:
            return True, ""
        return False, self._err or "yara-python not installed or no rules in backend/scanner/rules."

    def _meta_severity(self, meta: dict) -> str:
        for k in ("severity", "level"):
            v = str(meta.get(k, "")).lower()
            if v in _YARA_SEV:
                return _YARA_SEV[v]
        return "Medium"

    def scan(self, path: Path, ctx: ScanContext) -> list[Finding]:
        if self._rules is None:
            return []
        out: list[Finding] = []
        try:
            # Match by long path first; fall back to streaming `data` for files
            # that YARA cannot open (e.g. Windows 8.3 short paths or locking).
            try:
                matches = self._rules.match(_long(path))
            except Exception:
                if ctx.size > 200 * 1024 * 1024:
                    raise
                data = Path(path).read_bytes()
                matches = self._rules.match(data=data)
        except Exception as exc:
            log.warning("YARA scan failed for %s: %s", path.name, exc)
            return out
        for m in matches:
            meta = dict(getattr(m, "meta", {}) or {})
            desc = meta.get("description", f"YARA rule '{m.rule}' matched.")
            # Collect the first matched offset for the evidence column.
            ev = [{"location": "file", "snippet": m.rule}]
            try:
                for s in m.strings[:1]:
                    if s.instances:
                        off = s.instances[0][0]
                        ev = [{"location": f"offset {off}", "snippet": getattr(s, "identifier", m.rule)}]
                        break
            except Exception:
                pass
            out.append(Finding(
                scanner=self.name, file_path=str(path), file_name=path.name,
                file_type=ctx.file_type, file_size=ctx.size, sha256=ctx.sha256,
                detection_status="confirmed", threat_category=f"YARA: {m.rule}",
                severity=self._meta_severity(meta), confidence="high",
                evidence=ev,
                explanation=desc,
                remediation="Review the match. If unexpected, quarantine the file and investigate before running it.",
                auto_remediable=False,
            ))
        return out


# --------------------------------------------------------------------------- Bandit
class BanditScanner(BaseScanner):
    """Bandit static analyzer for Python."""

    name = "bandit"
    description = "Bandit security linter for Python source."

    def __init__(self):
        self._bin = _which("bandit")

    def available(self) -> tuple[bool, str]:
        if self._bin:
            return True, ""
        return False, "Bandit not installed. Run: pip install bandit"

    def _supports(self, path: Path) -> bool:
        return path.suffix.lower() == ".py"

    def scan(self, path: Path, ctx: ScanContext) -> list[Finding]:
        if not self._bin or not self._supports(path):
            return []
        out: list[Finding] = []
        try:
            proc = subprocess.run(
                [self._bin, "-f", "json", "-q", str(path)],
                capture_output=True, text=True, timeout=120, check=False, env=subprocess_env(self._bin),
            )
            raw = proc.stdout.strip()
            data = json.loads(raw or "{}") if raw.startswith("{") else {}
        except Exception as exc:
            log.warning("Bandit failed for %s: %s", path.name, exc)
            return out
        sev_map = {"HIGH": "High", "MEDIUM": "Medium", "LOW": "Low"}
        for issue in data.get("results", []):
            sev = sev_map.get(str(issue.get("issue_severity", "")).upper(), "Medium")
            conf = str(issue.get("issue_confidence", "")).upper()
            out.append(Finding(
                scanner=self.name, file_path=str(path), file_name=path.name,
                file_type=ctx.file_type, file_size=ctx.size, sha256=ctx.sha256,
                detection_status="vulnerability",
                threat_category=f"Bandit {issue.get('test_id', '')}: {str(issue.get('issue_text', ''))[:120]}",
                severity=sev,
                confidence={"HIGH": "high", "MEDIUM": "medium", "LOW": "low"}.get(conf, "medium"),
                evidence=[{
                    "location": f"line {issue.get('line_number')}",
                    "snippet": str(issue.get("code", "") or "")[:200].strip() or str(issue.get("issue_text", ""))[:160],
                }],
                explanation=str(issue.get("issue_text", "")),
                remediation=f"{issue.get('more_info', 'See Bandit documentation.')} (CWE: {issue.get('issue_cwe', {}).get('id', 'n/a')})",
                auto_remediable=False,
            ))
        return out


# --------------------------------------------------------------------------- Semgrep
class SemgrepScanner(BaseScanner):
    """Semgrep multi-language static analysis.

    Uses ``pysemgrep`` when the ``semgrep`` wrapper cannot find it on PATH
    (common on Windows when pip's Scripts dir is not in PATH). Rules come from
    ``--config auto`` (Semgrep Registry) which requires network on first use;
    Semgrep caches the ruleset locally after that.
    """

    name = "semgrep"
    description = "Semgrep static analysis with the security ruleset (--config auto)."

    def __init__(self):
        self._bin = _which("pysemgrep") or _which("semgrep")
        # Prefer the internal launcher; the `semgrep` wrapper shells out to
        # `pysemgrep` and fails if Scripts isn't on PATH.
        py = _which("pysemgrep")
        if py:
            self._bin = py

    def available(self) -> tuple[bool, str]:
        if self._bin:
            return True, ""
        return False, "Semgrep not installed. Run: pip install semgrep"

    def _supports(self, path: Path) -> bool:
        return path.suffix.lower() in {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".java", ".rb", ".php", ".c", ".cpp"}

    def scan(self, path: Path, ctx: ScanContext) -> list[Finding]:
        if not self._bin or not self._supports(path):
            return []
        out: list[Finding] = []
        try:
            proc = subprocess.run(
                [self._bin, "scan", "--config", "auto", "--json", "--quiet", "--no-git-ignore", str(path)],
                capture_output=True, text=True, timeout=240, check=False, env=subprocess_env(self._bin),
            )
            raw = proc.stdout.strip()
            # semgrep sometimes prints a banner line before JSON.
            if not raw.startswith("{"):
                i = raw.find("{")
                raw = raw[i:] if i >= 0 else "{}"
            data = json.loads(raw or "{}")
        except Exception as exc:
            log.warning("Semgrep failed for %s: %s", path.name, exc)
            return out
        for r in data.get("results", []):
            extra = r.get("extra", {}) or {}
            sev = {"ERROR": "High", "WARNING": "Medium", "INFO": "Low"}.get(str(extra.get("severity", "")).upper(), "Medium")
            meta = extra.get("metadata", {}) or {}
            fix = meta.get("fix") if isinstance(meta.get("fix"), str) else ""
            out.append(Finding(
                scanner=self.name, file_path=str(path), file_name=path.name,
                file_type=ctx.file_type, file_size=ctx.size, sha256=ctx.sha256,
                detection_status="vulnerability",
                threat_category=f"Semgrep {r.get('check_id', '')}"[:120],
                severity=sev,
                confidence="high" if meta.get("confidence", "").upper() == "HIGH" else "medium",
                evidence=[{
                    "location": f"line {(r.get('start') or {}).get('line')}",
                    "snippet": str(extra.get("lines", "") or extra.get("message", ""))[:200].strip(),
                }],
                explanation=str(extra.get("message", "")),
                remediation=fix or str(meta.get("owasp", "") or "See the Semgrep rule documentation."),
                auto_remediable=False,
            ))
        return out


# --------------------------------------------------------------------------- pip-audit
class PipAuditScanner(BaseScanner):
    """pip-audit for Python dependency vulnerabilities. Scans requirements files."""

    name = "pip-audit"
    description = "Python dependency vulnerability audit (pip-audit)."

    def __init__(self):
        self._bin = _which("pip-audit")

    def available(self) -> tuple[bool, str]:
        if self._bin:
            return True, ""
        return False, "pip-audit not installed. Run: pip install pip-audit"

    def _supports(self, path: Path) -> bool:
        return path.name.lower() in {"requirements.txt", "requirements.in"}

    def scan(self, path: Path, ctx: ScanContext) -> list[Finding]:
        if not self._bin or not self._supports(path):
            return []
        out: list[Finding] = []
        try:
            proc = subprocess.run(
                [self._bin, "-r", str(path), "-f", "json", "--no-deps"],
                capture_output=True, text=True, timeout=240, check=False, env=subprocess_env(self._bin),
            )
            raw = proc.stdout.strip()
            if not raw.startswith("{"):
                i = raw.find("{")
                raw = raw[i:] if i >= 0 else "{}"
            data = json.loads(raw or "{}")
        except Exception as exc:
            log.warning("pip-audit failed for %s: %s", path.name, exc)
            return out
        seen: set[tuple[str, str]] = set()
        for dep in data.get("dependencies", []) or []:
            for vuln in dep.get("vulns", []) or []:
                vid = str(vuln.get("id", ""))
                # pip-audit emits one row per fix version; collapse duplicates.
                key = (str(dep.get("name")), str(vid))
                if key in seen:
                    continue
                seen.add(key)
                fixes = [f.get("fixed_version") for f in (vuln.get("fix_versions") or []) if isinstance(f, dict)]
                out.append(Finding(
                    scanner=self.name, file_path=str(path), file_name=path.name,
                    file_type=ctx.file_type, file_size=ctx.size, sha256=ctx.sha256,
                    detection_status="vulnerability",
                    threat_category=f"Vulnerable dependency: {dep.get('name')} {dep.get('version')} — {vid}"[:120],
                    severity="High" if vid.upper().startswith("CVE-") or vid.upper().startswith("GHSA-") else "Medium",
                    confidence="high",
                    evidence=[{"location": "dependency", "snippet": f"{dep.get('name')}=={dep.get('version')}"}],
                    explanation=str(vuln.get("description", ""))[:400] or f"{vid} affects {dep.get('name')} {dep.get('version')}.",
                    remediation=(f"Upgrade {dep.get('name')} to {', '.join(fixes)}." if fixes else f"Upgrade {dep.get('name')} to a patched version. See {vid}."),
                    auto_remediable=False,
                ))
        return out


# --------------------------------------------------------------------------- npm audit
class NpmAuditScanner(BaseScanner):
    """npm audit for JavaScript dependency vulnerabilities. Scans package-lock.json."""

    name = "npm-audit"
    description = "JavaScript dependency vulnerability audit (npm audit)."

    def __init__(self):
        self._bin = _which("npm") or _which("npm.cmd")

    def available(self) -> tuple[bool, str]:
        if self._bin:
            return True, ""
        return False, "npm not installed or not on PATH."

    def _supports(self, path: Path) -> bool:
        return path.name.lower() == "package-lock.json"

    def scan(self, path: Path, ctx: ScanContext) -> list[Finding]:
        if not self._bin or not self._supports(path) or not (path.parent / "package.json").exists():
            return []
        out: list[Finding] = []
        try:
            proc = subprocess.run(
                [self._bin, "audit", "--json"],
                cwd=str(path.parent), capture_output=True, text=True, timeout=240, check=False, env=subprocess_env(self._bin),
            )
            raw = proc.stdout.strip()
            if not raw.startswith("{"):
                i = raw.find("{")
                raw = raw[i:] if i >= 0 else "{}"
            data = json.loads(raw or "{}")
        except Exception as exc:
            log.warning("npm audit failed for %s: %s", path.name, exc)
            return out
        for vid, meta in (data.get("vulnerabilities") or {}).items():
            sev = {"critical": "Critical", "high": "High", "moderate": "Medium", "low": "Low", "info": "Informational"}.get(meta.get("severity", ""), "Medium")
            via = meta.get("via") or []
            explanations = [v.get("title", "") for v in via if isinstance(v, dict) and v.get("title")]
            fix = meta.get("fixAvailable")
            if isinstance(fix, dict):
                remediation = f"Upgrade to {fix.get('name', vid)} {fix.get('version', '')} (may be breaking)."
            else:
                remediation = "Run `npm audit fix` or update the package manually."
            out.append(Finding(
                scanner=self.name, file_path=str(path), file_name=path.name,
                file_type=ctx.file_type, file_size=ctx.size, sha256=ctx.sha256,
                detection_status="vulnerability",
                threat_category=f"npm vulnerability: {vid}"[:120],
                severity=sev, confidence="high",
                evidence=[{"location": "dependency", "snippet": vid}],
                explanation="; ".join(explanations)[:400] or str(meta.get("via", ""))[:400],
                remediation=remediation,
                auto_remediable=False,
            ))
        return out


def all_scanners() -> list[BaseScanner]:
    """Instantiate every scanner; availability is checked per-scan."""
    return [
        HeuristicScanner(),
        ClamAVScanner(),
        YaraScanner(),
        BanditScanner(),
        SemgrepScanner(),
        PipAuditScanner(),
        NpmAuditScanner(),
    ]
