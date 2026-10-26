"""Shop documents rendered from the client's own Word / Excel files (ticket #25).

The client wants the PDFs to look exactly like the files they sent, so instead of re-drawing them in
HTML we take the original .docx / .xlsx, swap the text, logo and signature, and let LibreOffice
(headless) print them to PDF. Only the XML inside the OOXML zip is touched, so every border, font
size, spacing and image position stays as the client made it.
"""
import io
import os
import re
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from django.conf import settings

TEMPLATE_DIR = Path(__file__).resolve().parent / 'office_templates'
WARRANTY_TEMPLATES = {'GENERAL': 'warranty_general.docx', 'SAMSUNG': 'warranty_samsung.docx',
                      'APPLE': 'warranty_apple.docx'}
LETTER_NAME = 'Namkang Mobile'          # the shop name as written in the client's letters
LETTER_FOOTER = ['  09-224-55555', '  @namkang', '  Namkang.mobile', '  Namkang Mobile']
LOGO_SCALE = 1.3                        # the client asked for a bigger logo on the letter

ITEM_ROWS = (19, 20, 21, 22, 23, 24)    # the 6 item lines of the Excel form
TERMS_ROWS = (28, 29, 30)
TERMS_STYLE = '54'                      # plain Calibri 12 (the template's rows 28-29 use a bullet font)
LINES_PER_PAGE = len(ITEM_ROWS)


class OfficeError(Exception):
    pass


# ─── Images ──────────────────────────────────────────────────────────────────

def fit_png(data, ratio, scale=1.0):
    """Centre an image on a transparent canvas of the given width/height ratio, so it fills the
    template's picture frame without being stretched. Returns PNG bytes; a blank frame when data is empty."""
    from PIL import Image
    if not data:
        img = Image.new('RGBA', (int(400 * ratio), 400), (0, 0, 0, 0))
    else:
        img = Image.open(io.BytesIO(data)).convert('RGBA')
        img = _trim(img)
        w, h = img.size
        cw, ch = (w, int(round(w / ratio))) if w / h >= ratio else (int(round(h * ratio)), h)
        canvas = Image.new('RGBA', (cw, ch), (0, 0, 0, 0))
        canvas.paste(img, ((cw - w) // 2, (ch - h) // 2), img)
        img = canvas
    out = io.BytesIO()
    img.save(out, 'PNG')
    return out.getvalue()


def _trim(img):
    """Cut transparent (or white) padding around a logo so it fills its frame like the client's did."""
    from PIL import Image, ImageChops
    alpha = img.getchannel('A')
    box = alpha.getbbox()
    if box is None:
        bg = img.convert('RGB').getpixel((0, 0))
        diff = ImageChops.difference(img.convert('RGB'), Image.new('RGB', img.size, bg))
        box = diff.getbbox()
    return img.crop(box) if box else img


def _field_bytes(field):
    if not field:
        return b''
    try:
        with field.open('rb') as fh:
            return fh.read()
    except (FileNotFoundError, ValueError, OSError):
        return b''


# ─── LibreOffice ─────────────────────────────────────────────────────────────

def soffice_to_pdf(src_path):
    """Convert one office file to PDF bytes with a private LibreOffice profile (safe to run in parallel)."""
    exe = shutil.which('soffice') or shutil.which('libreoffice')
    if not exe:
        raise OfficeError('LibreOffice (soffice) is not installed')
    workdir = Path(src_path).parent
    profile = workdir / 'profile'
    cmd = [exe, f'-env:UserInstallation=file://{profile}', '--headless', '--norestore', '--nologo',
           '--convert-to', 'pdf', '--outdir', str(workdir), str(src_path)]
    env = dict(os.environ, HOME=str(workdir))
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
    except subprocess.TimeoutExpired as e:
        raise OfficeError('LibreOffice timed out') from e
    pdf = Path(src_path).with_suffix('.pdf')
    if not pdf.exists():
        raise OfficeError(f'LibreOffice produced no PDF: {proc.stderr[-500:] or proc.stdout[-500:]}')
    return pdf.read_bytes()


def merge_pdfs(parts):
    if len(parts) == 1:
        return parts[0]
    import pypdfium2 as pdfium
    out = pdfium.PdfDocument.new()
    for data in parts:
        src = pdfium.PdfDocument(data)
        out.import_pages(src)
    buf = io.BytesIO()
    out.save(buf)
    return buf.getvalue()


def _rewrite_zip(template, replace):
    """Copy a zip, replacing members by name with the bytes in `replace`."""
    out = io.BytesIO()
    with zipfile.ZipFile(template) as zin, zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = replace[info.filename] if info.filename in replace else zin.read(info.filename)
            zout.writestr(info, data)
    return out.getvalue()


# ─── Warranty letter (.docx) ─────────────────────────────────────────────────

_RUN = re.compile(r'<w:r\b[^>]*>.*?</w:r>|<w:r\b[^>]*/>', re.S)
_P = re.compile(r'<w:p\b[^>]*>.*?</w:p>', re.S)
_T = re.compile(r'<w:t\b[^>]*>(.*?)</w:t>', re.S)


def _p_text(p):
    return ''.join(_T.findall(p))


def _set_paragraph_text(p, text):
    """Keep the paragraph properties and the first run's formatting (and a leading tab run); replace
    the rest with one run holding `text`."""
    runs = _RUN.findall(p)
    if not runs:
        return p
    head = p[:p.index(runs[0])]
    lead = ''
    first = runs[0]
    if '<w:tab/>' in first and not _T.search(first):
        lead, first = first, runs[1] if len(runs) > 1 else first
    rpr = re.search(r'<w:rPr>.*?</w:rPr>', first, re.S)
    rpr = rpr.group(0) if rpr else ''
    run = f'<w:r>{rpr}<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'
    return head + lead + run + '</w:p>'


def _replace_text_everywhere(xml, old, new):
    """Replace `old` inside w:t text nodes (never touching tags)."""
    return _T.sub(lambda m: m.group(0).replace(old, escape(new)), xml) if old != new else xml


def _scale_extents(xml, embed_id, scale):
    """Enlarge the picture frame of the drawing that embeds `embed_id` (wp:extent and a:ext)."""
    for m in re.finditer(r'<w:drawing>.*?</w:drawing>', xml, re.S):
        d = m.group(0)
        if f'r:embed="{embed_id}"' not in d:
            continue
        d2 = re.sub(r'(<wp:extent|<a:ext) cx="(\d+)" cy="(\d+)"',
                    lambda mm: f'{mm.group(1)} cx="{int(int(mm.group(2)) * scale)}" cy="{int(int(mm.group(3)) * scale)}"', d)
        return xml.replace(d, d2)
    return xml


def _replace_footer_contact(footer, old, value):
    """Swap one footer contact; a blank value empties that cell (icon included)."""
    def fix(m):
        p = m.group(0)
        if old not in _p_text(p):
            return p
        if not value:
            return p[:p.index('>') + 1] + (re.search(r'<w:pPr>.*?</w:pPr>', p, re.S) or re.match('', '')).group(0) + '</w:p>'
        return _replace_text_everywhere(p, old, '  ' + value)
    return _P.sub(fix, footer)


def _docx_image_targets(rels_xml, document_xml):
    """Map the logo and the signature to their media file names by how they are used."""
    rels = dict(re.findall(r'<Relationship Id="(\w+)"[^>]*Target="media/([^"]+)"', rels_xml))
    inline_ids = [m.group(1) for m in re.finditer(r'<wp:inline\b.*?r:embed="(\w+)"', document_xml, re.S)]
    logo = rels.get(inline_ids[0]) if inline_ids else None          # first inline picture: the logo on top
    sig = rels.get(inline_ids[-1]) if len(inline_ids) > 1 else None  # last inline picture: the signature
    return logo, sig, inline_ids


def render_warranty_docx(doc):
    """Fill the client's letter for this warranty document and print it to PDF."""
    from .utils_shop_docs import thai_date
    shop = doc.shop
    template = TEMPLATE_DIR / WARRANTY_TEMPLATES.get(doc.warranty_type or 'GENERAL', 'warranty_general.docx')
    with zipfile.ZipFile(template) as z:
        document = z.read('word/document.xml').decode('utf-8')
        rels = z.read('word/_rels/document.xml.rels').decode('utf-8')
        footer_name = next((n for n in z.namelist() if re.match(r'word/footer\d*\.xml$', n)), None)
        footer = z.read(footer_name).decode('utf-8') if footer_name else ''
        media_sizes = {n: z.getinfo(n).file_size for n in z.namelist() if n.startswith('word/media/')}

    values = {
        'รุ่นสินค้า :': f'รุ่นสินค้า : {doc.product_text}',
        'Serial Number :': f'Serial Number :   {doc.serial_no}',
        'วันที่เปิดใช้งานจริง :': f'วันที่เปิดใช้งานจริง :  {thai_date(doc.activated_on)}',
        'วันสิ้นสุดการรับประกันที่ทางร้านรับรอง :': f'วันสิ้นสุดการรับประกันที่ทางร้านรับรอง :  {thai_date(doc.warranty_until)}',
    }

    def fill(m):
        p = m.group(0)
        text = _p_text(p).strip()
        for label, value in values.items():
            if text.startswith(label):
                return _set_paragraph_text(p, value)
        return p
    document = _P.sub(fill, document)
    document = _replace_text_everywhere(document, LETTER_NAME, shop.letter_title)

    logo_name, sig_name, inline_ids = _docx_image_targets(rels, document)
    if inline_ids:
        document = _scale_extents(document, inline_ids[0], LOGO_SCALE)

    replace = {'word/document.xml': document.encode('utf-8')}
    if logo_name:
        replace[f'word/media/{logo_name}'] = fit_png(_field_bytes(shop.logo), 25.4 / 20.4)
    if sig_name:
        replace[f'word/media/{sig_name}'] = fit_png(_field_bytes(shop.signature), 48.0 / 10.8)

    if footer_name:
        contacts = dict(shop.footer_contacts)
        for old, key in zip(LETTER_FOOTER, ('phone', 'line', 'tiktok', 'shop')):
            footer = _replace_footer_contact(footer, old, contacts.get(key, ''))
        replace[footer_name] = footer.encode('utf-8')

    with tempfile.TemporaryDirectory(prefix='shopdoc_') as tmp:
        src = Path(tmp) / f'{uuid.uuid4().hex}.docx'
        src.write_bytes(_rewrite_zip(template, replace))
        return soffice_to_pdf(src)


# ─── Quotation / receipt (.xlsx) ─────────────────────────────────────────────

XLSX_TEMPLATE = TEMPLATE_DIR / 'shop_document.xlsx'
SHEET = 'xl/worksheets/sheet2.xml'          # the receipt sheet; the quotation differs only in its title
SHEET_RELS = 'xl/worksheets/_rels/sheet2.xml.rels'
KEEP_SHEET_ID = 'rId2'
LOGO_MEDIA = 'xl/media/image2.png'
SIGNATURE_MEDIA = 'xl/media/image1.png'
DRAWING = 'xl/drawings/drawing2.xml'
LOGO_RATIO = 1072971 / 877673
SIGNATURE_RATIO = 881742 / 337457

_CELL = re.compile(r'<c r="([A-Z]+)(\d+)"([^>]*?)(?:/>|>(.*?)</c>)', re.S)
_ROW = re.compile(r'<row r="(\d+)"[^>]*?(?:/>|>.*?</row>)', re.S)


def _col_index(col):
    n = 0
    for ch in col:
        n = n * 26 + ord(ch) - 64
    return n


def _cell_xml(ref, style, value):
    s = f' s="{style}"' if style else ''
    if value is None or value == '':
        return f'<c r="{ref}"{s}/>'
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f'<c r="{ref}"{s}><v>{value}</v></c>'
    return f'<c r="{ref}"{s} t="inlineStr"><is><t xml:space="preserve">{escape(str(value))}</t></is></c>'


def set_cells(sheet_xml, values, style_from=None, fixed_styles=None):
    """Write values into cells (creating rows/cells as needed). Existing cell styles are kept; a new cell
    copies the style of the same column in `style_from[row]` when given; `fixed_styles[ref]` forces one."""
    fixed_styles = fixed_styles or {}
    by_row = {}
    for ref, value in values.items():
        m = re.match(r'([A-Z]+)(\d+)$', ref)
        by_row.setdefault(int(m.group(2)), {})[m.group(1)] = value

    def styles_of(row_xml):
        out = {}
        for col, _, attrs, _ in _CELL.findall(row_xml):
            m = re.search(r's="(\d+)"', attrs)
            if m:
                out[col] = m.group(1)
        return out

    rows = {int(m.group(1)): m.group(0) for m in _ROW.finditer(sheet_xml)}
    for rnum, cols in by_row.items():
        row_xml = rows.get(rnum)
        if row_xml is None:
            row_xml = f'<row r="{rnum}"></row>'
        if row_xml.endswith('/>'):
            row_xml = row_xml[:-2] + '></row>'
        styles = styles_of(row_xml)
        ref_styles = styles_of(rows.get(style_from.get(rnum), '')) if style_from and rnum in style_from else {}
        cells = {c: (c, attrs, body) for c, _, attrs, body in _CELL.findall(row_xml)}
        for col, value in cols.items():
            style = fixed_styles.get(f'{col}{rnum}') or styles.get(col) or ref_styles.get(col)
            cells[col] = (col, None, _cell_xml(f'{col}{rnum}', style, value))
        rebuilt = ''.join(
            (x[2] if x[1] is None else _rebuild_cell(col, rnum, x[1], x[2]))
            for col, x in sorted(cells.items(), key=lambda kv: _col_index(kv[0])))
        head = row_xml[:row_xml.index('>') + 1]
        new_row = head + rebuilt + '</row>'
        if rnum in rows:
            sheet_xml = sheet_xml.replace(rows[rnum], new_row)
        else:
            # Insert before the first row with a bigger number (rows are sorted in the sheet)
            later = sorted(n for n in rows if n > rnum)
            if later:
                sheet_xml = sheet_xml.replace(rows[later[0]], new_row + rows[later[0]])
            else:
                sheet_xml = sheet_xml.replace('</sheetData>', new_row + '</sheetData>')
        rows[rnum] = new_row
    return sheet_xml


def _rebuild_cell(col, rnum, attrs, body):
    return f'<c r="{col}{rnum}"{attrs}>{body}</c>' if body else f'<c r="{col}{rnum}"{attrs}/>'


def _single_sheet(workbook, wb_rels, content_types, keep_id):
    """Drop every worksheet but `keep_id` from workbook.xml, its rels and the content types."""
    sheets = re.findall(r'<sheet [^>]*/>', workbook)
    for s in sheets:
        if f'r:id="{keep_id}"' not in s:
            workbook = workbook.replace(s, '')
    workbook = re.sub(r'<definedNames>.*?</definedNames>', '', workbook, flags=re.S)
    workbook = re.sub(r'activeTab="\d+"', 'activeTab="0"', workbook)
    for rel in re.findall(r'<Relationship [^>]*/>', wb_rels):
        if 'relationships/worksheet' in rel and f'Id="{keep_id}"' not in rel:
            target = re.search(r'Target="([^"]+)"', rel).group(1)
            wb_rels = wb_rels.replace(rel, '')
            content_types = re.sub(rf'<Override PartName="/xl/{re.escape(target)}"[^>]*/>', '', content_types)
        if 'relationships/calcChain' in rel:
            wb_rels = wb_rels.replace(rel, '')
            content_types = re.sub(r'<Override PartName="/xl/calcChain.xml"[^>]*/>', '', content_types)
    return workbook, wb_rels, content_types


def _drop_bullet_shapes(drawing_xml):
    """The template draws two small circle shapes as bullets in the terms rows; the terms are written as
    plain text lines instead, so the shapes go."""
    return re.sub(r'<xdr:(oneCellAnchor|twoCellAnchor)\b[^>]*>(?:(?!</xdr:\1>).)*?</xdr:\1>',
                  lambda m: '' if '<a:blip' not in m.group(0) else m.group(0), drawing_xml, flags=re.S)


def _page_setup_a5(sheet_xml):
    """Half-A4 paper: A5 portrait, the form scaled to fit one page, small margins."""
    sheet_xml = re.sub(r'<pageMargins [^>]*/>', '<pageMargins left="0.3" right="0.3" top="0.25" bottom="0.3" header="0.1" footer="0.1"/>', sheet_xml)
    sheet_xml = re.sub(r'<pageSetup [^>]*/>', lambda m: re.sub(r' scale="\d+"', '', m.group(0)).replace(
        'paperSize="9"', 'paperSize="11" fitToWidth="1" fitToHeight="1"'), sheet_xml)
    if '<sheetPr' in sheet_xml:
        if 'pageSetUpPr' not in sheet_xml:
            sheet_xml = re.sub(r'<sheetPr([^>]*)/>', r'<sheetPr\1><pageSetUpPr fitToPage="1"/></sheetPr>', sheet_xml, count=1)
            sheet_xml = re.sub(r'<sheetPr([^>]*)>(?!<pageSetUpPr)', r'<sheetPr\1><pageSetUpPr fitToPage="1"/>', sheet_xml, count=1)
    else:
        sheet_xml = sheet_xml.replace('<dimension', '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr><dimension', 1)
    return sheet_xml


def paginate_items(items, per_page=LINES_PER_PAGE):
    """Pages of at most per_page printed lines; an item with a detail line takes two and never splits."""
    pages, page, used = [], [], 0
    for it in items:
        need = 2 if it.detail else 1
        if page and used + need > per_page:
            pages.append(page)
            page, used = [], 0
        page.append(it)
        used += need
    pages.append(page)
    return pages


def _page_values(doc, items, last, number_from):
    from .utils_shop_docs import thai_date
    shop = doc.shop
    addr = (doc.customer_address or '').replace('\r', '').split('\n')
    title = 'ใบเสนอราคา Quotation' if doc.doc_type == 'QUOTATION' else 'ใบเสร็จรับเงิน Receipt'
    v = {
        'D6': title, 'A7': shop.name, 'A8': shop.address,
        'A9': f'โทร : {shop.phone}' + (f'   E-mail :  {shop.email}' if shop.email else ''),
        'B11': doc.customer_name, 'H11': doc.number, 'B12': addr[0] if addr else '',
        'B13': ' '.join(addr[1:]), 'H12': thai_date(doc.date, short=True), 'B14': doc.customer_phone,
        'G15': 'โอนชำระ : ' + doc.payment_note if doc.payment_note else 'โอนชำระ :',
    }
    rows = iter(ITEM_ROWS)
    for i, it in enumerate(items, start=number_from):
        r = next(rows)
        v[f'A{r}'] = i
        v[f'B{r}'] = it.product_name
        v[f'G{r}'] = int(it.quantity)
        v[f'H{r}'] = float(it.unit_price)
        v[f'I{r}'] = float(it.amount)
        if it.detail:
            r = next(rows)
            v[f'B{r}'] = it.detail
    for r in rows:                      # blank the unused lines of the template
        for col in 'ABGHI':
            v[f'{col}{r}'] = ''
    v['I25'] = float(doc.total) if last else ''
    v['G25'] = 'จำนวนเงินรวมทั้งสิ้น' if last else '(ต่อหน้าถัดไป)'
    terms = (doc.terms or '').replace('\r', '').split('\n')
    for r, line in zip(TERMS_ROWS, terms + [''] * len(TERMS_ROWS)):
        v[f'A{r}'] = line
    return v


def render_shop_xlsx(doc):
    """Fill the client's Excel form (one page per 6 lines) and print it to PDF."""
    items = list(doc.items.all())
    pages = paginate_items(items)
    with zipfile.ZipFile(XLSX_TEMPLATE) as z:
        sheet = z.read(SHEET).decode('utf-8')
        workbook = z.read('xl/workbook.xml').decode('utf-8')
        wb_rels = z.read('xl/_rels/workbook.xml.rels').decode('utf-8')
        content_types = z.read('[Content_Types].xml').decode('utf-8')
        drawing = z.read(DRAWING).decode('utf-8')
    workbook, wb_rels, content_types = _single_sheet(workbook, wb_rels, content_types, KEEP_SHEET_ID)
    base = {
        'xl/workbook.xml': workbook.encode('utf-8'), 'xl/_rels/workbook.xml.rels': wb_rels.encode('utf-8'),
        '[Content_Types].xml': content_types.encode('utf-8'),
        DRAWING: _drop_bullet_shapes(drawing).encode('utf-8'),
        LOGO_MEDIA: fit_png(_field_bytes(doc.shop.logo), LOGO_RATIO),
        SIGNATURE_MEDIA: fit_png(_field_bytes(doc.shop.signature), SIGNATURE_RATIO),
    }
    style_from = {20: 19, 22: 19, 23: 19, 24: 19, 30: 29}   # new cells on sub-lines copy the main line's style
    parts = []
    number_from = 1
    with tempfile.TemporaryDirectory(prefix='shopdoc_') as tmp:
        for i, page_items in enumerate(pages):
            values = _page_values(doc, page_items, last=(i == len(pages) - 1), number_from=number_from)
            number_from += len(page_items)
            page_sheet = _page_setup_a5(set_cells(sheet, values, style_from, {f'A{r}': TERMS_STYLE for r in TERMS_ROWS}))
            data = _rewrite_zip(XLSX_TEMPLATE, {**base, SHEET: page_sheet.encode('utf-8')})
            src = Path(tmp) / f'{uuid.uuid4().hex}.xlsx'
            src.write_bytes(_strip_members(data, {'xl/calcChain.xml'}))
            parts.append(soffice_to_pdf(src))
    return merge_pdfs(parts)


def _strip_members(zip_bytes, names):
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zin, zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            if info.filename not in names:
                zout.writestr(info, zin.read(info.filename))
    return out.getvalue()
