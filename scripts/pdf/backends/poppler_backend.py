"""Poppler backend using ``pdfinfo`` and ``pdftotext -layout``."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from ..models import (
    BackendAvailability,
    FlowBlock,
    PDFDocumentModel,
    PDFMetadata,
    PageModel,
)
from ..options import PDFExtractOptions
from .base import (
    BackendRunError,
    BackendUnavailable,
    EncryptedPDFError,
    InvalidPDFError,
    NoTextLayerError,
    caption_type_for,
    chapters_from_heading_blocks,
    clean_text,
    collapse_whitespace,
    count_text_pages,
    heading_level,
    is_footnote_candidate,
    resolve_executable,
)


_PAGE_SIZE_RE = re.compile(
    r"^\s*([0-9]+(?:\.[0-9]+)?)\s*x\s*([0-9]+(?:\.[0-9]+)?)"
)


class PopplerBackend:
    """Dependency-free wrapper around Poppler command-line tools."""

    name = "poppler"

    def _executables(self) -> tuple[str | None, str | None]:
        return resolve_executable("pdfinfo"), resolve_executable("pdftotext")

    def availability(self) -> BackendAvailability:
        pdfinfo, pdftotext = self._executables()
        if not pdfinfo or not pdftotext:
            missing = [
                name
                for name, path in (("pdfinfo", pdfinfo), ("pdftotext", pdftotext))
                if not path
            ]
            return BackendAvailability(
                backend=self.name,
                available=False,
                executable=pdfinfo or pdftotext,
                reason=f"missing Poppler executable(s): {', '.join(missing)}",
                capabilities={
                    "text": False,
                    "outline": False,
                    "tables": False,
                    "printed_pages": False,
                },
            )
        version = _poppler_version(pdfinfo)
        return BackendAvailability(
            backend=self.name,
            available=True,
            version=version,
            executable=pdfinfo,
            capabilities={
                "text": True,
                "outline": False,
                "tables": False,
                "printed_pages": False,
            },
        )

    def probe(self, source: Path) -> PDFMetadata:
        pdfinfo, _pdftotext = self._executables()
        if not pdfinfo:
            raise BackendUnavailable("pdfinfo is not installed", backend=self.name)
        _output, metadata = _run_pdfinfo(pdfinfo, source, timeout=30.0)
        return metadata

    def extract(
        self, source: Path, options: PDFExtractOptions
    ) -> PDFDocumentModel:
        pdfinfo, pdftotext = self._executables()
        if not pdfinfo or not pdftotext:
            raise BackendUnavailable(
                "Poppler pdfinfo/pdftotext is not installed", backend=self.name
            )

        _info_output, metadata = _run_pdfinfo(
            pdfinfo, source, timeout=min(float(options.timeout), 120.0)
        )
        if metadata.encrypted:
            raise EncryptedPDFError("PDF is encrypted", backend=self.name)

        command = [
            pdftotext,
            "-layout",
            "-enc",
            "UTF-8",
            str(source),
            "-",
        ]
        try:
            completed = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=float(options.timeout),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise BackendRunError(
                f"pdftotext timed out after {options.timeout:g} seconds",
                backend=self.name,
            ) from exc
        except OSError as exc:
            raise BackendRunError(
                f"failed to execute pdftotext: {exc}", backend=self.name
            ) from exc

        stdout = completed.stdout.decode("utf-8", errors="replace")
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        if completed.returncode != 0:
            if _looks_encrypted(stderr):
                raise EncryptedPDFError(stderr or "PDF is encrypted", backend=self.name)
            if _looks_invalid(stderr):
                raise InvalidPDFError(stderr or "invalid PDF", backend=self.name)
            raise BackendRunError(
                stderr or f"pdftotext exited with status {completed.returncode}",
                backend=self.name,
            )

        page_texts = _split_pages(stdout)
        if metadata.page_count <= 0:
            metadata.page_count = len(page_texts)
        while len(page_texts) < metadata.page_count:
            page_texts.append("")
        if len(page_texts) > metadata.page_count > 0:
            page_texts = page_texts[: metadata.page_count]

        width, height = _parse_page_size(_info_output)
        pages: list[PageModel] = []
        used_physical_fallback = False
        for page_index, text in enumerate(page_texts):
            page_text = text.strip("\n")
            printed_page = None
            used_physical_fallback = True
            blocks = _blocks_from_text(
                page_text,
                page_index=page_index,
                include_captions=options.include_captions,
            )
            page_status = "text" if page_text.strip() else "no_text_layer"
            pages.append(
                PageModel(
                    pdf_page=page_index + 1,
                    printed_page=printed_page,
                    width=width,
                    height=height,
                    status=page_status,
                    text=page_text,
                    blocks=blocks,
                )
            )

        if count_text_pages(pages) == 0:
            raise NoTextLayerError(
                "Poppler found no text layer", backend=self.name
            )

        chapters = chapters_from_heading_blocks(pages, metadata.page_count)
        warnings: list[str] = []
        if stderr:
            warnings.append(f"pdftotext warning: {collapse_whitespace(stderr)[:500]}")
        if not chapters:
            warnings.append("no reliable chapter headings were detected")
        if used_physical_fallback:
            warnings.append(
                "printed page labels were unavailable; use physical PDF page numbers"
            )
        warnings.append("Poppler output is a layout-preserving text degradation")

        version = _poppler_version(pdfinfo)
        return PDFDocumentModel(
            metadata=metadata,
            backend=self.name,
            backend_version=version,
            structure_status="degraded",
            outline_source="heuristic" if chapters else "none",
            pages=pages,
            chapters=chapters,
            warnings=warnings,
            cleanup={
                "running_headers": [],
                "running_footers": [],
                "printed_page_labels": False,
            },
        )


def _run_pdfinfo(
    executable: str, source: Path, *, timeout: float
) -> tuple[str, PDFMetadata]:
    command = [executable, "-enc", "UTF-8", str(source)]
    try:
        completed = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=float(timeout),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise BackendRunError(
            f"pdfinfo timed out after {timeout:g} seconds", backend="poppler"
        ) from exc
    except OSError as exc:
        raise BackendRunError(
            f"failed to execute pdfinfo: {exc}", backend="poppler"
        ) from exc
    stdout = completed.stdout.decode("utf-8", errors="replace")
    stderr = completed.stderr.decode("utf-8", errors="replace").strip()
    if completed.returncode != 0:
        if _looks_encrypted(stderr):
            return stdout, PDFMetadata(encrypted=True)
        if _looks_invalid(stderr):
            raise InvalidPDFError(stderr or "invalid PDF", backend="poppler")
        raise BackendRunError(
            stderr or f"pdfinfo exited with status {completed.returncode}",
            backend="poppler",
        )

    fields = _parse_info(stdout)
    if fields.get("encrypted", "").casefold().startswith("yes"):
        return stdout, PDFMetadata(encrypted=True)
    page_count = _parse_int(fields.get("pages"))
    return stdout, PDFMetadata(
        title=fields.get("title") or None,
        author=fields.get("author") or None,
        subject=fields.get("subject") or None,
        keywords=fields.get("keywords") or None,
        creator=fields.get("creator") or None,
        producer=fields.get("producer") or None,
        creation_date=fields.get("creationdate") or None,
        modification_date=fields.get("moddate") or None,
        language=fields.get("language") or None,
        page_count=page_count,
        encrypted=False,
    )


def _parse_info(output: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in output.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
        fields[normalized] = clean_text(value)
    return fields


def _parse_int(value: str | None) -> int:
    try:
        return int(re.sub(r"[^0-9]", "", value or "") or "0")
    except ValueError:
        return 0


def _parse_page_size(info_output: str) -> tuple[float, float]:
    fields = _parse_info(info_output)
    match = _PAGE_SIZE_RE.match(fields.get("pagesize", ""))
    if not match:
        return 0.0, 0.0
    try:
        return float(match.group(1)), float(match.group(2))
    except ValueError:
        return 0.0, 0.0


def _poppler_version(pdfinfo: str) -> str:
    try:
        completed = subprocess.run(
            [pdfinfo, "-v"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    text = (completed.stdout + completed.stderr).decode("utf-8", errors="replace")
    match = re.search(r"pdfinfo\s+version\s+([^\s]+)", text, re.IGNORECASE)
    return clean_text(match.group(1)) if match else "unknown"


def _split_pages(text: str) -> list[str]:
    pages = text.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return pages or [""]


def _blocks_from_text(
    text: str, *, page_index: int, include_captions: bool
) -> list[FlowBlock]:
    lines = text.splitlines()
    blocks: list[FlowBlock] = []
    paragraph_lines: list[str] = []
    block_counter = 0
    line_count = max(1, len(lines))

    def flush() -> None:
        nonlocal block_counter
        value = "\n".join(paragraph_lines).strip()
        paragraph_lines.clear()
        if not value:
            return
        block_counter += 1
        blocks.append(
            FlowBlock(
                id=f"p{page_index + 1:04d}-b{block_counter:03d}",
                kind="paragraph",
                page_index=page_index,
                text=value,
                style={"line_count": value.count("\n") + 1},
            )
        )

    for line_index, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line:
            flush()
            continue
        caption_type = caption_type_for(line) if include_captions else None
        level = heading_level(line)
        if caption_type or level is not None:
            flush()
            block_counter += 1
            blocks.append(
                FlowBlock(
                    id=f"p{page_index + 1:04d}-b{block_counter:03d}",
                    kind="caption" if caption_type else "heading",
                    page_index=page_index,
                    text=collapse_whitespace(line),
                    level=level if not caption_type else None,
                    caption_type=caption_type,
                    confidence="high" if level == 1 else "medium" if level else None,
                    style={
                        "line_index": line_index,
                        "line_count": line_count,
                        "edge": (
                            "header"
                            if line_index < 3
                            else "footer"
                            if line_index >= line_count - 3
                            else None
                        ),
                    },
                )
            )
        else:
            paragraph_lines.append(line)
    flush()

    for block in blocks:
        if block.kind == "paragraph" and block.style.get("edge") == "footer":
            if is_footnote_candidate(block.text):
                block.kind = "footnote"
                block.confidence = "low"
    return blocks


def _looks_encrypted(message: str) -> bool:
    text = message.casefold()
    return "encrypted" in text or "password" in text or "incorrect password" in text


def _looks_invalid(message: str) -> bool:
    text = message.casefold()
    return any(
        marker in text
        for marker in (
            "couldn't open",
            "could not open",
            "not a pdf",
            "may not be a pdf",
            "syntax error",
            "damaged",
            "invalid pdf",
        )
    )
