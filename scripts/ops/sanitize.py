"""Sanitization guard to prevent private IPs, local paths, and credentials from leaking."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import re


SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "node_modules",
    }
)

# Constructed via concatenation/character classes so this source file never self-matches.
_SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "PRIVATE_IPV4",
        re.compile(
            r"\b(?:"
            r"10\.(?:\d{1,3}\.){2}\d{1,3}"
            r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
            r"|192\.168\.\d{1,3}\.\d{1,3}"
            r")\b"
        ),
    ),
    (
        "PERSONAL_LOCAL_PATH",
        re.compile(
            r"(?:"
            + r"C:"
            + r"\\Users\\[A-Za-z0-9._-]+"
            + r"|/Users/[A-Za-z0-9._-]+"
            + r"|/home/[A-Za-z0-9._-]+"
            + r")"
        ),
    ),
    (
        "PRIVATE_KEY_HEADER",
        re.compile(r"-----BEGIN " + r"(?:[A-Z]+ )?PRIVATE KEY-----"),
    ),
    (
        "GITHUB_TOKEN",
        re.compile(r"\bghp_" + r"[A-Za-z0-9]{20,}\b"),
    ),
    (
        "AWS_ACCESS_KEY",
        re.compile(r"\bAKIA" + r"[0-9A-Z]{16}\b"),
    ),
    (
        "GENERIC_SECRET_TOKEN",
        re.compile(r"\bsk-" + r"[A-Za-z0-9]{20,}\b"),
    ),
)

_ALLOWED_ENV_NAMES = frozenset({".env.example", ".env.test"})


@dataclass(frozen=True)
class SanitizeFinding:
    """Single sanitization violation detected in target directory."""

    rule: str
    path: str
    line: int
    detail: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _is_sensitive_filename(name: str) -> bool:
    lower = name.lower()
    if lower in {".env", "auth.json"}:
        return True
    if lower.startswith(".env.") and lower not in _ALLOWED_ENV_NAMES:
        return True
    if lower.endswith(".auth.json"):
        return True
    if "auth-state" in lower or "auth_state" in lower or "storage-state" in lower or "storage_state" in lower:
        return True
    if lower.startswith("cookies."):
        return True
    if lower.endswith((".pem", ".key")):
        return True
    return False


def _load_blocklist(blocklist_file: Path | None) -> list[str]:
    if blocklist_file is None:
        return []
    terms: list[str] = []
    for raw_line in blocklist_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        terms.append(line)
    return terms


def scan_directory(
    target_dir: Path,
    blocklist_file: Path | None = None,
) -> list[SanitizeFinding]:
    """Scan a directory recursively for sensitive patterns, filenames, and blocklist terms."""
    root = target_dir.resolve()
    block_terms = _load_blocklist(blocklist_file)
    findings: list[SanitizeFinding] = []

    for path in sorted(root.rglob("*")):
        rel_parts = path.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        if not path.is_file():
            continue

        rel_str = path.relative_to(root).as_posix()
        if _is_sensitive_filename(path.name):
            findings.append(
                SanitizeFinding(
                    rule="SENSITIVE_FILENAME",
                    path=rel_str,
                    line=0,
                    detail=f"Sensitive filename detected: {path.name}",
                )
            )
            continue

        try:
            raw_bytes = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw_bytes[:4096]:
            continue
        text = raw_bytes.decode("utf-8", errors="ignore")

        for line_no, line in enumerate(text.splitlines(), start=1):
            for rule, pattern in _SENSITIVE_PATTERNS:
                if pattern.search(line):
                    findings.append(
                        SanitizeFinding(
                            rule=rule,
                            path=rel_str,
                            line=line_no,
                            detail=f"Matched pattern {rule}",
                        )
                    )
            lower_line = line.lower()
            for term in block_terms:
                if term.lower() in lower_line:
                    findings.append(
                        SanitizeFinding(
                            rule="BLOCKLIST_TERM",
                            path=rel_str,
                            line=line_no,
                            detail="Matched custom blocklist term",
                        )
                    )
    return findings
