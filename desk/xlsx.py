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


def _sheet(rows, header_rows=1):
    out = []
    for i, row in enumerate(rows):
        cells = ''.join(_cell(f'{_col(j)}{i + 1}', v, i < header_rows) for j, v in enumerate(row))
        out.append(f'<row r="{i + 1}">{cells}</row>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + ''.join(out) + '</sheetData></worksheet>')


def workbook(sheets):
    """sheets: list of (name, rows) where rows[0] is the header row. Returns the .xlsx bytes."""
    names = [_ILLEGAL.sub('', re.sub(r'[\[\]:*?/\\]', ' ', n))[:31] or f'Sheet{i + 1}' for i, (n, _) in enumerate(sheets)]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                   + ''.join(f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(len(sheets)))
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
        for i, (_, rows) in enumerate(sheets):
            z.writestr(f'xl/worksheets/sheet{i + 1}.xml', _sheet(rows))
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
