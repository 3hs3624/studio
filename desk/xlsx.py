"""Minimal Office Open XML spreadsheet writer (I2, ADR-041): one or more sheets of text and numbers.

No dependency: an .xlsx file is a zip of a few XML parts. Text cells are inline strings (never formulas), so a
value such as "=HYPERLINK(...)" is shown as text and never evaluated.
"""
import io
import re
import zipfile
from xml.sax.saxutils import escape

_ILLEGAL = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f]')


def _col(n):
    name = ''
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        name = chr(65 + r) + name
    return name


def _cell(ref, value, bold=False):
    style = ' s="1"' if bold else ''
    if isinstance(value, bool) or value is None:
        value = '' if value is None else ('예' if value else '아니오')
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"{style}><v>{value}</v></c>'
    text = escape(_ILLEGAL.sub('', str(value))[:32767])
    return f'<c r="{ref}" t="inlineStr"{style}><is><t xml:space="preserve">{text}</t></is></c>'


def _sheet(rows, header_rows=1, drawing=False):
    out = []
    for i, row in enumerate(rows):
        cells = ''.join(_cell(f'{_col(j)}{i + 1}', v, i < header_rows) for j, v in enumerate(row))
        out.append(f'<row r="{i + 1}">{cells}</row>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheetData>' + ''.join(out) + '</sheetData>'
            + ('<drawing r:id="rId1"/>' if drawing else '') + '</worksheet>')


def _place(charts):
    """The drawing of a sheet: its charts, each in a box of cells."""
    from .ooxml_chart import frame
    spot = lambda tag, col, row: f'<xdr:{tag}><xdr:col>{col}</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>{row}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:{tag}>'
    boxes = ''.join('<xdr:twoCellAnchor>' + spot('from', c['at'][0], c['at'][1]) + spot('to', c['at'][0] + c['size'][0], c['at'][1] + c['size'][1])
                    + f'<xdr:graphicFrame macro=""><xdr:nvGraphicFramePr><xdr:cNvPr id="{i + 1}" name="{escape(c["title"], {chr(34): "&quot;"})}"/><xdr:cNvGraphicFramePr/></xdr:nvGraphicFramePr><xdr:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/></xdr:xfrm>{frame(f"rId{i}")}</xdr:graphicFrame><xdr:clientData/></xdr:twoCellAnchor>'
                    for i, c in enumerate(charts, 1))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">' + boxes + '</xdr:wsDr>')


def _chart(sheet, c):
    """The chart part of rows of the sheet: c['head'] is the row of the labels, c['rows'] those of the lines, with the name in column c['name'] and numbers from c['first']."""
    from .ooxml_chart import lines
    quoted = "'" + sheet.replace("'", "''") + "'"
    cell = lambda col, row: f'${_col(col)}${row + 1}'
    span = lambda row, n: f"{quoted}!{cell(c['first'], row)}:{cell(c['first'] + n - 1, row)}"
    return lines(c['title'], (span(c['head'], len(c['labels'])), c['labels']),
                 [(f"{quoted}!{cell(c['name'], row)}", name, span(row, len(values)), values) for row, (name, values) in zip(c['rows'], c['lines'])])


def workbook(sheets):
    """sheets: list of (name, rows) where rows[0] is the header row, or (name, rows, line charts of those rows). Returns the .xlsx bytes."""
    from .ooxml_chart import TYPE
    drawn = {i: rest[0] for i, (_, _, *rest) in enumerate(sheets, 1) if rest and rest[0]}
    relation = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    names = [_ILLEGAL.sub('', re.sub(r'[\[\]:*?/\\]', ' ', n))[:31] or f'Sheet{i + 1}' for i, (n, *_) in enumerate(sheets)]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                   + ''.join(f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(len(sheets)))
                   + ''.join(f'<Override PartName="/xl/drawings/drawing{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>'
                             + ''.join(f'<Override PartName="/xl/charts/chart{i}_{n}.xml" ContentType="{TYPE}"/>' for n in range(1, len(charts) + 1)) for i, charts in drawn.items())
                   + '</Types>')
        z.writestr('_rels/.rels', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr('xl/workbook.xml', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + ''.join(f'<sheet name="{escape(n, {chr(34): "&quot;"})}" sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, n in enumerate(names)) + '</sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + ''.join(f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i + 1}.xml"/>' for i in range(len(sheets)))
                   + f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
        z.writestr('xl/styles.xml', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
                   '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                   '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
                   '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                   '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
                   '</styleSheet>')
        for i, (_, rows, *_) in enumerate(sheets, 1):
            z.writestr(f'xl/worksheets/sheet{i}.xml', _sheet(rows, drawing=i in drawn))
        links = lambda found: ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                               + ''.join(f'<Relationship Id="rId{n}" Type="{relation}/{kind}" Target="{to}"/>' for n, (kind, to) in enumerate(found, 1)) + '</Relationships>')
        for i, charts in drawn.items():
            z.writestr(f'xl/worksheets/_rels/sheet{i}.xml.rels', links([('drawing', f'../drawings/drawing{i}.xml')]))
            z.writestr(f'xl/drawings/drawing{i}.xml', _place(charts))
            z.writestr(f'xl/drawings/_rels/drawing{i}.xml.rels', links([('chart', f'../charts/chart{i}_{n}.xml') for n in range(1, len(charts) + 1)]))
            for n, c in enumerate(charts, 1): z.writestr(f'xl/charts/chart{i}_{n}.xml', _chart(names[i - 1], c))
    return buf.getvalue()


# ---- reader (L4, ADR-050) ----

MAX_UNCOMPRESSED = 50 * 1024 * 1024
MAX_CELLS = 500000
_NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
_REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'


class ReadError(ValueError):
    pass


def _xml(z, name):
    from xml.etree import ElementTree as ET
    info = z.getinfo(name)
    if info.file_size > MAX_UNCOMPRESSED: raise ReadError('파일이 너무 큽니다.')
    data = z.read(name)
    if b'<!DOCTYPE' in data[:2048].upper() or b'<!ENTITY' in data.upper(): raise ReadError('허용되지 않는 XML 선언이 있습니다.')
    return ET.fromstring(data)  # nosec B314


def _ref_column(ref):
    letters = ''.join(ch for ch in ref if ch.isalpha())
    n = 0
    for ch in letters.upper(): n = n * 26 + ord(ch) - 64
    return n - 1


def read(data):
    """Read the cell values of every sheet: {sheet name: [[str, ...], ...]} in sheet order.

    Values come back as text as shown in the file: shared and inline strings, numbers as written (integers
    without ".0"), booleans as "TRUE"/"FALSE". Formulas are never evaluated; their cached value is used.
    Dates stored as serial numbers stay numbers, so templates ask for dates typed as text (YYYY-MM-DD).
    """
    try: z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile: raise ReadError('xlsx 파일이 아닙니다.') from None
    with z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNCOMPRESSED: raise ReadError('압축을 푼 크기가 너무 큽니다.')
        try:
            book = _xml(z, 'xl/workbook.xml')
            rels = _xml(z, 'xl/_rels/workbook.xml.rels')
        except KeyError: raise ReadError('통합 문서 구조를 찾을 수 없습니다.') from None
        targets = {r.get('Id'): r.get('Target') for r in rels}
        shared = []
        if 'xl/sharedStrings.xml' in z.namelist():
            for si in _xml(z, 'xl/sharedStrings.xml').iter(_NS + 'si'):
                shared.append(''.join(t.text or '' for t in si.iter(_NS + 't')))
        out, cells = {}, 0
        for sheet in book.iter(_NS + 'sheet'):
            target = targets.get(sheet.get(_REL), '')
            path = target.lstrip('/') if target.startswith('/') else 'xl/' + target
            try: root = _xml(z, path)
            except KeyError: raise ReadError(f'시트 {sheet.get("name")}를 찾을 수 없습니다.') from None
            rows = []
            for row in root.iter(_NS + 'row'):
                values = {}
                for c in row.iter(_NS + 'c'):
                    cells += 1
                    if cells > MAX_CELLS: raise ReadError('셀이 너무 많습니다.')
                    kind, v = c.get('t'), c.find(_NS + 'v')
                    if kind == 'inlineStr':
                        text = ''.join(t.text or '' for t in c.iter(_NS + 't'))
                    elif kind == 's' and v is not None:
                        try: text = shared[int(v.text)]
                        except (ValueError, IndexError): raise ReadError('공유 문자열 참조가 잘못되었습니다.') from None
                    elif kind == 'b' and v is not None:
                        text = 'TRUE' if v.text == '1' else 'FALSE'
                    else:
                        text = v.text if v is not None and v.text is not None else ''
                        if kind not in ('str', 'e') and re.fullmatch(r'-?\d+\.0+', text): text = text.split('.')[0]
                    values[_ref_column(c.get('r', '')) if c.get('r') else len(values)] = text
                if values:
                    width = max(values) + 1
                    rows.append([values.get(i, '') for i in range(width)])
                else:
                    rows.append([])
            out[sheet.get('name')] = rows
        return out
