"""
Helpers for viewing and editing uploaded office files (Excel, CSV, Word).

Only python-docx, openpyxl and lxml (a dependency of python-docx) are used,
so no extra packages are needed.
"""
import base64
import csv
import datetime
import io
import re

from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.utils import get_column_letter

from docx import Document as DocxDocument
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_COLOR_INDEX
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from docx.text.hyperlink import Hyperlink
from lxml import etree, html as lxml_html


# ---------------------------------------------------------------------------
# File type detection
# ---------------------------------------------------------------------------

IMAGE_EXTS = ("jpg", "jpeg", "png", "gif", "bmp", "webp")
TEXT_EXTS = ("txt", "log", "md", "json", "xml")

KIND_BY_EXT = {
    "pdf": "pdf",
    "docx": "word",
    "xlsx": "excel",
    "xlsm": "excel",
    "csv": "csv",
    **{e: "image" for e in IMAGE_EXTS},
    **{e: "text" for e in TEXT_EXTS},
}

EDITABLE_KINDS = ("pdf", "word", "excel", "csv")

CONTENT_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12",
    "csv": "text/csv; charset=utf-8",
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "gif": "image/gif", "bmp": "image/bmp", "webp": "image/webp",
    "txt": "text/plain; charset=utf-8", "log": "text/plain; charset=utf-8",
    "md": "text/plain; charset=utf-8", "json": "text/plain; charset=utf-8",
    "xml": "text/plain; charset=utf-8",
}


def file_ext(file_name):
    name = (file_name or "").lower()
    return name.rsplit(".", 1)[-1] if "." in name else ""


def file_kind(file_name):
    """'pdf' | 'word' | 'excel' | 'csv' | 'image' | 'text' | None"""
    return KIND_BY_EXT.get(file_ext(file_name))


def is_editable(file_name):
    return file_kind(file_name) in EDITABLE_KINDS


# ---------------------------------------------------------------------------
# Excel / CSV  ->  grid (JSON-able) for the browser
# ---------------------------------------------------------------------------

MAX_ROWS = 2000
MAX_COLS = 60
DATE_INPUT_FORMATS = (
    "%d-%m-%Y", "%d-%m-%Y %H:%M", "%d/%m/%Y", "%d/%m/%Y %H:%M",
    "%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S",
)
NUM_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
INT_RE = re.compile(r"^[+-]?\d+$")


def _display_value(value, number_format=""):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime.datetime):
        if value.time() == datetime.time(0):
            return value.strftime("%d-%m-%Y")
        return value.strftime("%d-%m-%Y %H:%M")
    if isinstance(value, datetime.date):
        return value.strftime("%d-%m-%Y")
    if isinstance(value, datetime.time):
        return value.strftime("%H:%M")
    if isinstance(value, (int, float)):
        if number_format and "%" in number_format:
            return f"{value * 100:.10g}%"
        if isinstance(value, float):
            return str(int(value)) if value.is_integer() else f"{value:.10g}"
        return str(value)
    return str(value)


def _css_color(color):
    """openpyxl Color -> '#rrggbb' or None (theme/indexed colours are skipped)."""
    try:
        if color is not None and color.type == "rgb" and isinstance(color.rgb, str) and len(color.rgb) == 8:
            return "#" + color.rgb[2:]
    except Exception:
        pass
    return None


def _cell_style(cell):
    css = []
    font = cell.font
    if font is not None:
        if font.b:
            css.append("font-weight:bold")
        if font.i:
            css.append("font-style:italic")
        if font.u:
            css.append("text-decoration:underline")
        color = _css_color(font.color)
        if color and color.lower() != "#000000":
            css.append(f"color:{color}")
        if font.sz and float(font.sz) != 11:
            css.append(f"font-size:{float(font.sz):g}pt")
    fill = cell.fill
    if fill is not None and fill.fill_type == "solid":
        bg = _css_color(fill.fgColor)
        if bg and bg.lower() != "#ffffff":
            css.append(f"background:{bg}")
    align = cell.alignment
    if align is not None:
        if align.horizontal in ("center", "right", "left", "justify"):
            css.append(f"text-align:{align.horizontal}")
        if align.wrap_text:
            css.append("white-space:normal")
    return ";".join(css)


def excel_to_grid(blob, ext="xlsx"):
    """Return {'sheets': [...]} describing every visible sheet for the grid UI."""
    wb_f = load_workbook(io.BytesIO(blob), keep_vba=(ext == "xlsm"))           # formulas + styles
    wb_v = load_workbook(io.BytesIO(blob), data_only=True)                      # cached values
    sheets = []

    for ws in wb_f.worksheets:
        if ws.sheet_state != "visible":
            continue
        ws_v = wb_v[ws.title]

        # Real used range (max_row/max_column are often inflated by formatting).
        last_row = last_col = 0
        for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            for c_idx, val in enumerate(row, start=1):
                if val is not None and val != "":
                    last_row = max(last_row, r_idx)
                    last_col = max(last_col, c_idx)
        for mr in ws.merged_cells.ranges:
            last_row = max(last_row, mr.max_row)
            last_col = max(last_col, mr.max_col)

        truncated = last_row > MAX_ROWS or last_col > MAX_COLS
        n_rows = max(min(last_row, MAX_ROWS), 1)
        n_cols = max(min(last_col, MAX_COLS), 1)

        spans, hidden = {}, set()
        for mr in ws.merged_cells.ranges:
            spans[(mr.min_row, mr.min_col)] = (mr.max_row - mr.min_row + 1, mr.max_col - mr.min_col + 1)
            for r in range(mr.min_row, mr.max_row + 1):
                for c in range(mr.min_col, mr.max_col + 1):
                    if (r, c) != (mr.min_row, mr.min_col):
                        hidden.add((r, c))

        default_width = ws.sheet_format.defaultColWidth or 8.43
        col_widths = []
        for c in range(1, n_cols + 1):
            dim = ws.column_dimensions.get(get_column_letter(c))
            width = dim.width if dim is not None and dim.width else default_width
            col_widths.append(int(width * 7 + 5))

        rows = []
        for r in range(1, n_rows + 1):
            row = []
            for c in range(1, n_cols + 1):
                if (r, c) in hidden:
                    row.append({"h": 1})
                    continue
                cell = ws.cell(row=r, column=c)
                raw = cell.value
                cached = ws_v.cell(row=r, column=c).value
                formula = raw if isinstance(raw, str) and raw.startswith("=") else ""
                item = {}
                display = _display_value(cached if formula else raw, cell.number_format)
                if display:
                    item["v"] = display
                if formula:
                    item["f"] = formula
                style = _cell_style(cell)
                if style:
                    item["s"] = style
                if (r, c) in spans:
                    rs, cs = spans[(r, c)]
                    if rs > 1:
                        item["rs"] = rs
                    if cs > 1:
                        item["cs"] = cs
                row.append(item or None)
            rows.append(row)

        sheets.append({
            "name": ws.title,
            "rows": rows,
            "colWidths": col_widths,
            "truncated": truncated,
        })

    return {"sheets": sheets}


def _decode_csv(blob):
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return blob.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return blob.decode("utf-8", errors="replace"), "utf-8"


def _read_csv_rows(blob):
    text, enc = _decode_csv(blob)
    return [list(r) for r in csv.reader(io.StringIO(text))], enc


def csv_to_grid(blob):
    rows, _ = _read_csv_rows(blob)
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS] or [[""]]
    n_cols = max(len(r) for r in rows) or 1
    grid_rows = []
    for r in rows:
        grid_rows.append([({"v": v} if v != "" else None) for v in r] + [None] * (n_cols - len(r)))
    # Header row in bold, like a spreadsheet would show it.
    grid_rows[0] = [dict(c or {}, s="font-weight:bold") for c in grid_rows[0]]
    widths = []
    for c in range(n_cols):
        longest = max((len(r[c]) if c < len(r) else 0) for r in rows)
        widths.append(min(max(longest * 8 + 16, 70), 320))
    return {"sheets": [{"name": "Sheet1", "rows": grid_rows, "colWidths": widths, "truncated": truncated}]}


# ---------------------------------------------------------------------------
# Grid edits  ->  Excel / CSV bytes
#
# payload = {"sheets": [{"name": str,
#                        "deleted_rows": [original row numbers],
#                        "cells": [[row, col, "text"], ...]}]}
# Rows/cols are 1-based positions AFTER deletions (rows are only appended at
# the end, never inserted in the middle, so this mapping is unambiguous).
# ---------------------------------------------------------------------------

def _parse_input(text, cell):
    if text is None:
        return None
    s = str(text)
    if s.strip() == "":
        return None
    if s.startswith("="):
        return s

    orig = cell.value
    # Columns that held text stay text (keeps codes like "007" intact).
    if isinstance(orig, str) and orig.strip() and not orig.startswith("="):
        return s

    t = s.strip()
    t_num = t.replace(",", "")
    if t_num.endswith("%") and NUM_RE.match(t_num[:-1]):
        return float(t_num[:-1]) / 100
    if NUM_RE.match(t_num):
        return int(t_num) if INT_RE.match(t_num) else float(t_num)
    if isinstance(orig, bool) and t.upper() in ("TRUE", "FALSE"):
        return t.upper() == "TRUE"
    if cell.is_date or isinstance(orig, (datetime.date, datetime.datetime)):
        for fmt in DATE_INPUT_FORMATS:
            try:
                return datetime.datetime.strptime(t, fmt)
            except ValueError:
                continue
    return s


def _delete_row_keep_merges(ws, row):
    """openpyxl's delete_rows does not move merged ranges; do it by hand."""
    ranges = [(mr.min_row, mr.min_col, mr.max_row, mr.max_col) for mr in ws.merged_cells.ranges]
    for mr in list(ws.merged_cells.ranges):
        ws.unmerge_cells(str(mr))
    ws.delete_rows(row)
    for min_r, min_c, max_r, max_c in ranges:
        if min_r > row:
            min_r, max_r = min_r - 1, max_r - 1
        elif max_r >= row:
            max_r -= 1
        if max_r < min_r or (min_r == max_r and min_c == max_c):
            continue
        ws.merge_cells(start_row=min_r, start_column=min_c, end_row=max_r, end_column=max_c)


def save_excel_edits(blob, ext, payload):
    wb = load_workbook(io.BytesIO(blob), keep_vba=(ext == "xlsm"))
    for sheet in payload.get("sheets", []):
        name = sheet.get("name")
        if name not in wb.sheetnames:
            continue
        ws = wb[name]
        for r in sorted({int(x) for x in sheet.get("deleted_rows", []) if int(x) >= 1}, reverse=True):
            _delete_row_keep_merges(ws, r)
        for r, c, value in sheet.get("cells", []):
            r, c = int(r), int(c)
            if r < 1 or c < 1:
                continue
            cell = ws.cell(row=r, column=c)
            if isinstance(cell, MergedCell):
                continue
            cell.value = _parse_input(value, cell)

    # Formula results are recalculated by Excel the next time it opens the file.
    try:
        wb.calculation.fullCalcOnLoad = True
    except Exception:
        pass
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def save_csv_edits(blob, payload):
    rows, enc = _read_csv_rows(blob)
    sheets = payload.get("sheets") or [{}]
    sheet = sheets[0]
    for r in sorted({int(x) for x in sheet.get("deleted_rows", []) if int(x) >= 1}, reverse=True):
        if r <= len(rows):
            del rows[r - 1]
    for r, c, value in sheet.get("cells", []):
        r, c = int(r), int(c)
        if r < 1 or c < 1:
            continue
        while len(rows) < r:
            rows.append([])
        row = rows[r - 1]
        while len(row) < c:
            row.append("")
        row[c - 1] = "" if value is None else str(value)
    # Drop fully empty trailing rows
    while rows and not any(v.strip() for v in rows[-1]):
        rows.pop()
    width = max((len(r) for r in rows), default=0)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = io.StringIO()
    csv.writer(out, lineterminator="\r\n").writerows(rows)
    return out.getvalue().encode("utf-8-sig" if blob.startswith(b"\xef\xbb\xbf") else "utf-8")


# ---------------------------------------------------------------------------
# Word (.docx)  ->  HTML for the rich-text editor
# ---------------------------------------------------------------------------

HIGHLIGHT_CSS = {
    WD_COLOR_INDEX.YELLOW: "yellow", WD_COLOR_INDEX.BRIGHT_GREEN: "lime",
    WD_COLOR_INDEX.TURQUOISE: "cyan", WD_COLOR_INDEX.PINK: "magenta",
    WD_COLOR_INDEX.BLUE: "blue", WD_COLOR_INDEX.RED: "red",
    WD_COLOR_INDEX.DARK_BLUE: "navy", WD_COLOR_INDEX.TEAL: "teal",
    WD_COLOR_INDEX.GREEN: "green", WD_COLOR_INDEX.VIOLET: "purple",
    WD_COLOR_INDEX.DARK_RED: "maroon", WD_COLOR_INDEX.DARK_YELLOW: "olive",
    WD_COLOR_INDEX.GRAY_50: "gray", WD_COLOR_INDEX.GRAY_25: "silver",
    WD_COLOR_INDEX.BLACK: "black",
}
CSS_TO_HIGHLIGHT = {v: k for k, v in HIGHLIGHT_CSS.items()}
CSS_TO_HIGHLIGHT.update({"#ffff00": WD_COLOR_INDEX.YELLOW, "#00ff00": WD_COLOR_INDEX.BRIGHT_GREEN,
                         "#00ffff": WD_COLOR_INDEX.TURQUOISE, "#ff00ff": WD_COLOR_INDEX.PINK})

ALIGN_CSS = {
    WD_ALIGN_PARAGRAPH.CENTER: "center",
    WD_ALIGN_PARAGRAPH.RIGHT: "right",
    WD_ALIGN_PARAGRAPH.JUSTIFY: "justify",
}
CSS_TO_ALIGN = {"center": WD_ALIGN_PARAGRAPH.CENTER, "right": WD_ALIGN_PARAGRAPH.RIGHT,
                "justify": WD_ALIGN_PARAGRAPH.JUSTIFY, "left": WD_ALIGN_PARAGRAPH.LEFT}


def _esc(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def _text_html(text):
    out = _esc(text).replace("\t", "&emsp;").replace("\n", "<br>")
    # keep runs of spaces visible
    return re.sub(r"  +", lambda m: "&nbsp;" * len(m.group(0)), out)


def _run_html(run, doc):
    pieces = []
    for drawing in run._r.findall(".//" + qn("w:drawing")):
        blip = drawing.find(".//" + qn("a:blip"))
        if blip is None:
            continue
        part = doc.part.related_parts.get(blip.get(qn("r:embed")))
        if part is None:
            continue
        extent = drawing.find(".//" + qn("wp:extent"))
        size = ""
        if extent is not None:
            w = int(int(extent.get("cx", 0)) / 9525)
            h = int(int(extent.get("cy", 0)) / 9525)
            if w and h:
                size = f' width="{w}" height="{h}"'
        data = base64.b64encode(part.blob).decode("ascii")
        pieces.append(f'<img src="data:{part.content_type};base64,{data}"{size}>')

    text = run.text
    if text:
        html = _text_html(text)
        font = run.font
        css = []
        try:
            if font.color is not None and font.color.rgb is not None:
                css.append(f"color:#{font.color.rgb}")
        except Exception:
            pass
        if font.size is not None:
            css.append(f"font-size:{font.size.pt:g}pt")
        if font.name:
            css.append(f"font-family:'{_esc(font.name)}'")
        if font.highlight_color in HIGHLIGHT_CSS:
            css.append(f"background-color:{HIGHLIGHT_CSS[font.highlight_color]}")
        if css:
            html = f'<span style="{";".join(css)}">{html}</span>'
        if font.superscript:
            html = f"<sup>{html}</sup>"
        if font.subscript:
            html = f"<sub>{html}</sub>"
        if font.strike:
            html = f"<s>{html}</s>"
        if font.underline:
            html = f"<u>{html}</u>"
        if font.italic:
            html = f"<em>{html}</em>"
        if font.bold:
            html = f"<strong>{html}</strong>"
        pieces.append(html)
    return "".join(pieces)


def _paragraph_inner_html(p, doc):
    out = []
    for item in p.iter_inner_content():
        if isinstance(item, Hyperlink):
            inner = "".join(_run_html(r, doc) for r in item.runs)
            href = item.address or ""
            out.append(f'<a href="{_esc(href)}">{inner}</a>' if href else inner)
        else:
            out.append(_run_html(item, doc))
    return "".join(out)


def _paragraph_style_css(p):
    css = []
    align = p.alignment
    if align is None:
        try:
            align = p.style.paragraph_format.alignment
        except Exception:
            align = None
    if align in ALIGN_CSS:
        css.append(f"text-align:{ALIGN_CSS[align]}")
    indent = p.paragraph_format.left_indent
    if indent:
        css.append(f"padding-left:{indent.pt:g}pt")
    return f' style="{";".join(css)}"' if css else ""


def _heading_level(p):
    try:
        name = (p.style.name or "").lower()
    except Exception:
        return 0
    if name == "title":
        return 1
    m = re.match(r"heading (\d)", name)
    return min(int(m.group(1)), 6) if m else 0


def _list_info(p, doc):
    """Return (tag, level) if the paragraph is a list item, else None."""
    pPr = p._p.pPr
    numPr = pPr.numPr if pPr is not None else None
    if numPr is None:
        try:
            style_pPr = p.style.element.pPr
            numPr = style_pPr.numPr if style_pPr is not None else None
        except Exception:
            numPr = None
    if numPr is None or numPr.numId is None or numPr.numId.val == 0:
        return None
    level = numPr.ilvl.val if numPr.ilvl is not None else 0
    tag = "ul"
    try:
        numbering = doc.part.numbering_part.element
        num = numbering.num_having_numId(numPr.numId.val)
        abstract_id = num.abstractNumId.val
        for abstract in numbering.findall(qn("w:abstractNum")):
            if int(abstract.get(qn("w:abstractNumId"))) == abstract_id:
                for lvl in abstract.findall(qn("w:lvl")):
                    if int(lvl.get(qn("w:ilvl"))) == level:
                        fmt = lvl.find(qn("w:numFmt"))
                        if fmt is not None and fmt.get(qn("w:val")) != "bullet":
                            tag = "ol"
                break
    except Exception:
        name = (getattr(p.style, "name", "") or "").lower()
        tag = "ol" if "number" in name else "ul"
    return tag, int(level)


def _has_page_break(p):
    return any(br.get(qn("w:type")) == "page" for br in p._p.findall(".//" + qn("w:br")))


def _table_html(table, doc):
    tbl = table._tbl
    grid = []  # rows of (tc, start_col)
    for tr in tbl.tr_lst:
        col, row = 0, []
        for tc in tr.tc_lst:
            row.append((tc, col))
            col += tc.grid_span
        grid.append(row)

    def is_continue(r_idx, col):
        if r_idx >= len(grid):
            return False
        for tc, c in grid[r_idx]:
            if c == col:
                return tc.vMerge == "continue"
        return False

    out = ['<table style="border-collapse:collapse;width:100%">']
    for r_idx, row in enumerate(grid):
        out.append("<tr>")
        for tc, col in row:
            if tc.vMerge == "continue":
                continue
            rowspan = 1
            if tc.vMerge == "restart":
                while is_continue(r_idx + rowspan, col):
                    rowspan += 1
            attrs = ""
            if tc.grid_span > 1:
                attrs += f' colspan="{tc.grid_span}"'
            if rowspan > 1:
                attrs += f' rowspan="{rowspan}"'
            cell = _Cell(tc, table)
            inner = "".join(
                f"<p{_paragraph_style_css(cp)}>{_paragraph_inner_html(cp, doc) or '&nbsp;'}</p>"
                for cp in cell.paragraphs
            )
            out.append(f"<td{attrs}>{inner}</td>")
        out.append("</tr>")
    out.append("</table>")
    return "".join(out)


def docx_to_html(blob):
    doc = DocxDocument(io.BytesIO(blob))
    out = []
    list_stack = []  # open list tags; each has an open <li>

    def close_lists(down_to=0):
        while len(list_stack) > down_to:
            out.append(f"</li></{list_stack.pop()}>")

    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:tbl"):
            close_lists()
            out.append(_table_html(Table(child, doc._body), doc))
            continue
        if child.tag != qn("w:p"):
            continue

        p = Paragraph(child, doc._body)
        inner = _paragraph_inner_html(p, doc)
        page_break = _has_page_break(p)
        info = _list_info(p, doc)

        if info:
            tag, level = info
            if not list_stack:
                out.append(f"<{tag}><li>{inner}")
                list_stack.append(tag)
            elif level + 1 > len(list_stack):
                out.append(f"<{tag}><li>{inner}")
                list_stack.append(tag)
            else:
                close_lists(level + 1)
                if list_stack[-1] != tag:
                    out.append(f"</li></{list_stack.pop()}><{tag}><li>{inner}")
                    list_stack.append(tag)
                else:
                    out.append(f"</li><li>{inner}")
            continue

        close_lists()
        level = _heading_level(p)
        tag = f"h{level}" if level else "p"
        if page_break and not inner.strip():
            out.append("<!-- pagebreak -->")
            continue
        out.append(f"<{tag}{_paragraph_style_css(p)}>{inner or '&nbsp;'}</{tag}>")
        if page_break:
            out.append("<!-- pagebreak -->")

    close_lists()
    return "".join(out)


# ---------------------------------------------------------------------------
# HTML from the editor  ->  Word (.docx)
#
# The original file is opened and only its body content is replaced, so page
# size, margins, headers, footers and the document's styles are kept.
# ---------------------------------------------------------------------------

BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre",
              "ul", "ol", "table", "hr", "li"}


def _parse_style(attr):
    result = {}
    for part in (attr or "").split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            result[k.strip().lower()] = v.strip()
    return result


def _parse_css_color(value):
    if not value:
        return None
    value = value.strip().lower()
    m = re.match(r"^#([0-9a-f]{6})$", value)
    if m:
        return RGBColor.from_string(m.group(1).upper())
    m = re.match(r"^#([0-9a-f]{3})$", value)
    if m:
        return RGBColor.from_string("".join(ch * 2 for ch in m.group(1)).upper())
    m = re.match(r"^rgba?\((\d+),\s*(\d+),\s*(\d+)", value)
    if m:
        return RGBColor(*(min(int(x), 255) for x in m.groups()))
    return None


def _parse_length_pt(value):
    if not value:
        return None
    m = re.match(r"^([\d.]+)\s*(pt|px|em)?$", value.strip().lower())
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2) or "px"
    return num if unit == "pt" else num * 12 if unit == "em" else num * 0.75


class _HtmlToDocx:
    def __init__(self, doc):
        self.doc = doc
        self.fresh_cell_paragraph = {}
        section = doc.sections[-1]
        try:
            self.max_image_width = section.page_width - section.left_margin - section.right_margin
        except Exception:
            self.max_image_width = None
        self.ol_num_ids = {}

    # ----- containers -----
    def new_paragraph(self, container):
        if isinstance(container, _Cell):
            key = id(container._tc)
            if self.fresh_cell_paragraph.get(key):
                self.fresh_cell_paragraph[key] = False
                return container.paragraphs[0]
        return container.add_paragraph()

    def set_style(self, par, name):
        try:
            par.style = self.doc.styles[name]
            return True
        except KeyError:
            return False

    # ----- blocks -----
    def blocks(self, element, container, list_level=0):
        """Convert the children of `element` into paragraphs/tables."""
        pending_inline = []

        def flush_inline():
            if not pending_inline:
                return
            if any((isinstance(x, str) and x.strip()) or not isinstance(x, str) for x in pending_inline):
                par = self.new_paragraph(container)
                for x in pending_inline:
                    if isinstance(x, str):
                        self.add_text(par, x, {})
                    else:
                        self.inline_element(par, x, {})
            pending_inline.clear()

        if element.text:
            pending_inline.append(element.text)
        for child in element:
            if not isinstance(child.tag, str):          # comment
                flush_inline()
                if child.tag is etree.Comment and "pagebreak" in (child.text or ""):
                    self.new_paragraph(container).add_run().add_break(WD_BREAK.PAGE)
                if child.tail:
                    pending_inline.append(child.tail)
                continue
            tag = child.tag.lower()
            if tag in BLOCK_TAGS:
                flush_inline()
                self.block(child, tag, container, list_level)
            else:
                pending_inline.append(child)
            if child.tail:
                pending_inline.append(child.tail)
        flush_inline()

    def block(self, el, tag, container, list_level):
        if tag in ("ul", "ol"):
            self.add_list(el, tag, container, list_level)
        elif tag == "table":
            self.add_table(el, container)
        elif tag == "hr":
            self.new_paragraph(container)
        elif tag == "div" and any(isinstance(c.tag, str) and c.tag.lower() in BLOCK_TAGS for c in el):
            self.blocks(el, container, list_level)
        else:
            par = self.new_paragraph(container)
            if tag.startswith("h") and len(tag) == 2 and tag[1].isdigit():
                if not self.set_style(par, f"Heading {tag[1]}"):
                    fmt = {"bold": True, "size": {1: 20, 2: 16, 3: 14}.get(int(tag[1]), 12)}
                    self.apply_paragraph_css(par, el)
                    self.inline_children(par, el, fmt)
                    return
            elif tag == "blockquote":
                self.set_style(par, "Quote")
            self.apply_paragraph_css(par, el)
            self.inline_children(par, el, {"font": "Courier New"} if tag == "pre" else {}, pre=(tag == "pre"))

    def apply_paragraph_css(self, par, el):
        style = _parse_style(el.get("style"))
        align = style.get("text-align")
        if align in CSS_TO_ALIGN:
            par.alignment = CSS_TO_ALIGN[align]
        indent = _parse_length_pt(style.get("padding-left") or style.get("margin-left"))
        if indent:
            par.paragraph_format.left_indent = Pt(indent)

    def ordered_num_id(self, list_el, level):
        """A fresh numbering instance per <ol>, so each list restarts at 1."""
        key = id(list_el)
        if key in self.ol_num_ids:
            return self.ol_num_ids[key]
        try:
            style = self.doc.styles["List Number"]
            base_num_id = style.element.pPr.numPr.numId.val
            numbering = self.doc.part.numbering_part.element
            abstract_id = numbering.num_having_numId(base_num_id).abstractNumId.val
            num = numbering.add_num(abstract_id)
            num.add_lvlOverride(ilvl=level).add_startOverride(1)
            self.ol_num_ids[key] = num.numId
        except Exception:
            self.ol_num_ids[key] = None
        return self.ol_num_ids[key]

    def add_list(self, el, tag, container, level):
        counter = 0
        for li in el:
            if not isinstance(li.tag, str) or li.tag.lower() != "li":
                continue
            counter += 1
            par = self.new_paragraph(container)
            base = "List Number" if tag == "ol" else "List Bullet"
            name = base if level == 0 else f"{base} {min(level + 1, 3)}"
            styled = self.set_style(par, name) or (level > 0 and self.set_style(par, base))
            if styled and tag == "ol":
                num_id = self.ordered_num_id(el, level)
                if num_id is not None:
                    numPr = par._p.get_or_add_pPr().get_or_add_numPr()
                    numPr.get_or_add_numId().val = num_id
                    numPr.get_or_add_ilvl().val = 0 if name == base else level
            if not styled:
                par.paragraph_format.left_indent = Pt(18 * (level + 1))
                par.add_run("• " if tag == "ul" else f"{counter}. ")
            self.apply_paragraph_css(par, li)
            # inline content of the <li>, then any nested lists
            nested = []
            if li.text:
                self.add_text(par, li.text, {})
            for child in li:
                if isinstance(child.tag, str) and child.tag.lower() in ("ul", "ol"):
                    nested.append(child)
                elif isinstance(child.tag, str) and child.tag.lower() in ("p", "div"):
                    self.inline_children(par, child, {})
                elif isinstance(child.tag, str):
                    self.inline_element(par, child, {})
                if child.tail:
                    self.add_text(par, child.tail, {})
            for sub in nested:
                self.add_list(sub, sub.tag.lower(), container, level + 1)

    def add_table(self, el, container):
        rows = el.xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr")
        if not rows:
            return
        occupied, layout = {}, []
        n_cols = 0
        for r, tr in enumerate(rows):
            c = 0
            for td in tr:
                if not isinstance(td.tag, str) or td.tag.lower() not in ("td", "th"):
                    continue
                while (r, c) in occupied:
                    c += 1
                cs = max(int(td.get("colspan", 1) or 1), 1)
                rs = max(int(td.get("rowspan", 1) or 1), 1)
                rs = min(rs, len(rows) - r)
                for dr in range(rs):
                    for dc in range(cs):
                        occupied[(r + dr, c + dc)] = True
                layout.append((r, c, rs, cs, td))
                c += cs
                n_cols = max(n_cols, c)
        if n_cols == 0:
            return

        if isinstance(container, _Cell):
            table = container.add_table(rows=len(rows), cols=n_cols)
        else:
            table = self.doc.add_table(rows=len(rows), cols=n_cols)
        try:
            table.style = self.doc.styles["Table Grid"]
        except KeyError:
            pass

        for r, c, rs, cs, td in layout:
            cell = table.cell(r, c)
            if rs > 1 or cs > 1:
                cell = cell.merge(table.cell(r + rs - 1, c + cs - 1))
            self.fresh_cell_paragraph[id(cell._tc)] = True
            bold = td.tag.lower() == "th"
            if bold:
                wrapper = lxml_html.Element("div")
                strong = etree.SubElement(wrapper, "strong")
                strong.text = td.text
                for child in td:
                    strong.append(child)
                self.blocks(wrapper, cell)
            else:
                self.blocks(td, cell)

    # ----- inline -----
    def inline_children(self, par, el, fmt, pre=False):
        if el.text:
            self.add_text(par, el.text, fmt, pre)
        for child in el:
            if isinstance(child.tag, str):
                self.inline_element(par, child, fmt, pre)
            if child.tail:
                self.add_text(par, child.tail, fmt, pre)

    def inline_element(self, par, el, fmt, pre=False):
        tag = el.tag.lower()
        if tag == "br":
            par.add_run().add_break()
            return
        if tag == "img":
            self.add_image(par, el)
            return
        if tag in ("ul", "ol", "table"):
            return
        f = dict(fmt)
        if tag in ("b", "strong", "th"):
            f["bold"] = True
        elif tag in ("i", "em"):
            f["italic"] = True
        elif tag == "u":
            f["underline"] = True
        elif tag in ("s", "strike", "del"):
            f["strike"] = True
        elif tag == "sup":
            f["sup"] = True
        elif tag == "sub":
            f["sub"] = True
        elif tag == "a":
            f["underline"] = True
            f.setdefault("color", RGBColor(0x05, 0x63, 0xC1))
        elif tag == "code":
            f["font"] = "Courier New"

        style = _parse_style(el.get("style"))
        color = _parse_css_color(style.get("color"))
        if color is not None:
            f["color"] = color
        size = _parse_length_pt(style.get("font-size"))
        if size:
            f["size"] = size
        family = style.get("font-family")
        if family:
            f["font"] = family.split(",")[0].strip().strip("'\"")
        bg = (style.get("background-color") or "").lower()
        if bg in CSS_TO_HIGHLIGHT:
            f["highlight"] = CSS_TO_HIGHLIGHT[bg]
        weight = style.get("font-weight", "")
        if weight in ("bold", "bolder") or weight.isdigit() and int(weight) >= 600:
            f["bold"] = True
        if style.get("font-style") == "italic":
            f["italic"] = True
        deco = style.get("text-decoration", "") + " " + style.get("text-decoration-line", "")
        if "underline" in deco:
            f["underline"] = True
        if "line-through" in deco:
            f["strike"] = True

        self.inline_children(par, el, f, pre or tag == "pre")

    def add_text(self, par, text, fmt, pre=False):
        if not pre:
            text = re.sub(r"[ \t\r\n]+", " ", text)
            if not par.runs and not par.text:
                text = text.lstrip(" ")
        if not text or text == "\xa0" and not par.text:
            return
        lines = text.split("\n") if pre else [text]
        for i, line in enumerate(lines):
            if i:
                par.add_run().add_break()
            if not line:
                continue
            run = par.add_run(line)
            font = run.font
            if fmt.get("bold"):
                font.bold = True
            if fmt.get("italic"):
                font.italic = True
            if fmt.get("underline"):
                font.underline = True
            if fmt.get("strike"):
                font.strike = True
            if fmt.get("sup"):
                font.superscript = True
            if fmt.get("sub"):
                font.subscript = True
            if fmt.get("color") is not None:
                font.color.rgb = fmt["color"]
            if fmt.get("size"):
                font.size = Pt(fmt["size"])
            if fmt.get("font"):
                font.name = fmt["font"]
            if fmt.get("highlight") is not None:
                font.highlight_color = fmt["highlight"]

    def add_image(self, par, el):
        src = el.get("src") or ""
        m = re.match(r"^data:image/[\w.+-]+;base64,(.+)$", src, re.S)
        if not m:
            return  # external images are not fetched
        try:
            data = base64.b64decode(m.group(1))
        except Exception:
            return
        style = _parse_style(el.get("style"))
        width_px = None
        for value in (el.get("width"), style.get("width")):
            if value:
                try:
                    width_px = float(str(value).replace("px", "").strip())
                    break
                except ValueError:
                    pass
        try:
            run = par.add_run()
            shape = run.add_picture(io.BytesIO(data), width=Pt(width_px * 0.75) if width_px else None)
            if self.max_image_width and shape.width > self.max_image_width:
                ratio = self.max_image_width / shape.width
                shape.width = int(shape.width * ratio)
                shape.height = int(shape.height * ratio)
        except Exception:
            pass  # unsupported image format


def html_to_docx(original_blob, html):
    doc = DocxDocument(io.BytesIO(original_blob))
    body = doc.element.body
    sect_pr = body.find(qn("w:sectPr"))
    for child in list(body):
        if child is not sect_pr:
            body.remove(child)

    root = lxml_html.fragment_fromstring(html or "<p></p>", create_parent="div")
    _HtmlToDocx(doc).blocks(root, doc)

    if not doc.paragraphs and not doc.tables:
        doc.add_paragraph()
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
