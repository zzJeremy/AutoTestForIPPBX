# -*- coding: utf-8 -*-
"""Extract text content from .doc/.docx/.xlsx/.pptx files in the IPPBX device docs folder.

Outputs each file's text to .doc_extract/<basename>.txt for downstream reading.
Uses pywin32 (Word/Excel/PowerPoint COM) for old binary formats with python-docx/openpyxl/python-pptx
as fallback for the OOXML formats.
"""
from __future__ import annotations

import time
from pathlib import Path

SRC_DIR = Path(r"Z:\AutoTestForIPPBX\IPPBX设备文档")
OUT_DIR = Path(r"e:\project\AutoTestForIPPBX\auto-test-for-ippbx\.doc_extract")
OUT_DIR.mkdir(parents=True, exist_ok=True)


def safe_name(name: str) -> str:
    bad = '<>:"/\\|?*'
    return "".join("_" if c in bad else c for c in name)


def extract_docx(path: Path) -> str:
    try:
        import docx  # python-docx
        doc = docx.Document(str(path))
        parts = []
        for para in doc.paragraphs:
            if para.text.strip():
                parts.append(para.text)
        for ti, table in enumerate(doc.tables):
            parts.append(f"\n[Table {ti}]")
            for row in table.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                parts.append(" | ".join(cells))
        return "\n".join(parts)
    except Exception as e:
        return f"[docx extraction failed: {e}]"


def extract_xlsx(path: Path) -> str:
    try:
        import openpyxl
        wb = openpyxl.load_workbook(str(path), data_only=True, read_only=True)
        out = []
        for ws in wb.worksheets:
            out.append(f"\n=== Sheet: {ws.title} ===")
            for row in ws.iter_rows(values_only=True):
                cells = ["" if v is None else str(v).replace("\n", " ") for v in row]
                if any(c.strip() for c in cells):
                    out.append(" | ".join(cells))
        return "\n".join(out)
    except Exception as e:
        return f"[xlsx extraction failed: {e}]"


def extract_pptx(path: Path) -> str:
    try:
        from pptx import Presentation
        prs = Presentation(str(path))
        out = []
        for i, slide in enumerate(prs.slides):
            out.append(f"\n=== Slide {i + 1} ===")
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for para in shape.text_frame.paragraphs:
                        txt = "".join(r.text for r in para.runs).strip()
                        if txt:
                            out.append(txt)
                if shape.has_table:
                    tbl = shape.table
                    for row in tbl.rows:
                        cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                        out.append(" | ".join(cells))
        return "\n".join(out)
    except Exception as e:
        return f"[pptx extraction failed: {e}]"


def extract_via_word_com(path: Path) -> str:
    """Use Word COM automation for .doc files."""
    import win32com.client
    word = win32com.client.Dispatch("Word.Application")
    word.Visible = False
    doc = None
    try:
        doc = word.Documents.Open(str(path), ReadOnly=True)
        text = doc.Content.Text
        return text
    finally:
        if doc is not None:
            doc.Close(False)
        word.Quit()


def extract_via_excel_com(path: Path) -> str:
    import win32com.client
    excel = win32com.client.Dispatch("Excel.Application")
    excel.Visible = False
    wb = None
    try:
        wb = excel.Workbooks.Open(str(path), ReadOnly=True)
        out = []
        for ws in wb.Worksheets:
            out.append(f"\n=== Sheet: {ws.Name} ===")
            used = ws.UsedRange
            rows = used.Rows.Count
            cols = used.Columns.Count
            # cap to avoid huge output
            rows = min(rows, 5000)
            cols = min(cols, 100)
            for r in range(1, rows + 1):
                cells = []
                for c in range(1, cols + 1):
                    v = ws.Cells(r, c).Value
                    cells.append("" if v is None else str(v).replace("\n", " "))
                if any(x.strip() for x in cells):
                    out.append(" | ".join(cells))
        return "\n".join(out)
    finally:
        if wb is not None:
            wb.Close(False)
        excel.Quit()


def extract_via_ppt_com(path: Path) -> str:
    import win32com.client
    ppt = win32com.client.Dispatch("PowerPoint.Application")
    pres = None
    try:
        pres = ppt.Presentations.Open(str(path), ReadOnly=True, WithWindow=False)
        out = []
        for i, slide in enumerate(pres.Slides, 1):
            out.append(f"\n=== Slide {i} ===")
            for shape in slide.Shapes:
                if shape.HasTextFrame:
                    txt = shape.TextFrame.TextRange.Text
                    if txt.strip():
                        out.append(txt)
        return "\n".join(out)
    finally:
        if pres is not None:
            pres.Close()
        ppt.Quit()


def extract_one(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".docx":
        return extract_docx(path)
    if ext == ".xlsx":
        return extract_xlsx(path)
    if ext == ".pptx":
        return extract_pptx(path)
    if ext == ".doc":
        return extract_via_word_com(path)
    if ext == ".xls":
        return extract_via_excel_com(path)
    if ext == ".ppt":
        return extract_via_ppt_com(path)
    return f"[unsupported extension: {ext}]"


def main():
    files = sorted(SRC_DIR.glob("*"))
    files = [f for f in files if f.is_file() and f.suffix.lower() in {".doc", ".docx", ".xlsx", ".pptx", ".ppt", ".xls"}]
    print(f"Found {len(files)} documents to extract")
    for f in files:
        out_path = OUT_DIR / (safe_name(f.stem) + ".txt")
        print(f"Extracting: {f.name} -> {out_path.name}")
        try:
            text = extract_one(f)
            out_path.write_text(text, encoding="utf-8")
            print(f"  OK ({len(text)} chars)")
        except Exception as e:
            err = f"[EXTRACTION ERROR: {e}]"
            out_path.write_text(err, encoding="utf-8")
            print(f"  FAIL: {e}")
        # small pause to let COM settle
        time.sleep(0.5)
    print("Done.")


if __name__ == "__main__":
    main()
