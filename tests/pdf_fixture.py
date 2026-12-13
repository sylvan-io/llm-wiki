from __future__ import annotations

from pathlib import Path


def _pdf_objects(*, with_metadata: bool = False) -> list[bytes]:
    page_one = b"BT /F1 22 Tf 72 720 Td (Chapter 1: Foundations) Tj 0 -42 Td /F1 12 Tf (This is the first body paragraph.) Tj ET"
    page_two = b"BT /F1 18 Tf 72 720 Td (1.1 A Section) Tj 0 -36 Td /F1 12 Tf (This is the second page body text.) Tj 0 -18 Td (Figure 1. Example caption.) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R /Outlines 8 0 R /PageLabels << /Nums [0 << /P (1) >> 1 << /P (2) >>] >> /PageMode /UseOutlines >>",
        b"<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 7 0 R >> >> /Contents 4 0 R >>",
        f"<< /Length {len(page_one)} >>\nstream\n".encode() + page_one + b"\nendstream",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 7 0 R >> >> /Contents 6 0 R >>",
        f"<< /Length {len(page_two)} >>\nstream\n".encode() + page_two + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Outlines /First 9 0 R /Last 9 0 R /Count 1 >>",
        b"<< /Title (Chapter 1: Foundations) /Parent 8 0 R /Dest [3 0 R /Fit] >>",
    ]
    if with_metadata:
        objects.append(
            b"<< /Title (Embedded Title) /Author (Embedded Author) >>"
        )
    return objects


def write_simple_book_pdf(path: Path, *, with_metadata: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    objects = _pdf_objects(with_metadata=with_metadata)
    chunks = [b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"]
    offsets = [0]
    current = len(chunks[0])
    for index, body in enumerate(objects, start=1):
        obj = f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
        offsets.append(current)
        chunks.append(obj)
        current += len(obj)
    xref_offset = current
    xref = [b"xref\n", f"0 {len(objects) + 1}\n".encode(), b"0000000000 65535 f \n"]
    for offset in offsets[1:]:
        xref.append(f"{offset:010d} 00000 n \n".encode())
    info = f" /Info {len(objects)} 0 R" if with_metadata else ""
    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R{info} >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode()
    path.write_bytes(b"".join(chunks + xref + [trailer]))
    return path


def write_blank_pdf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << >> >>",
    ]
    chunks = [b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"]
    offsets = [0]
    current = len(chunks[0])
    for index, body in enumerate(objects, start=1):
        obj = f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
        offsets.append(current)
        chunks.append(obj)
        current += len(obj)
    xref_offset = current
    xref = [b"xref\n", f"0 {len(objects) + 1}\n".encode(), b"0000000000 65535 f \n"]
    for offset in offsets[1:]:
        xref.append(f"{offset:010d} 00000 n \n".encode())
    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode()
    path.write_bytes(b"".join(chunks + xref + [trailer]))
    return path
