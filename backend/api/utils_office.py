"""Warranty letters rendered from the client's own Word files (ticket #25).

The client approved the letter only when it was printed from their .docx, so we take the original
file, swap the text, logo and signature inside its XML, and let LibreOffice (headless) print it to
PDF. Every border, font size, spacing and image position stays as the client made it.
The quotation / receipt form is a separate HTML layout (templates/pdf/shop_document.html).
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

TEMPLATE_DIR = Path(__file__).resolve().parent / 'office_templates'
WARRANTY_TEMPLATES = {'GENERAL': 'warranty_general.docx', 'SAMSUNG': 'warranty_samsung.docx',
                      'APPLE': 'warranty_apple.docx'}
LETTER_NAME = 'Namkang Mobile'          # the shop name as written in the client's letters
LETTER_FOOTER = ['  09-224-55555', '  @namkang', '  Namkang.mobile', '  Namkang Mobile']
LOGO_SCALE = 1.3                        # the client asked for a bigger logo on the letter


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


def _letter_media(shop, logo_name, sig_name):
    """Media files to swap in the letter: the shop's logo, and its letter signature only when one is set
    (the client wants the handwritten-script signature inside the Word file otherwise)."""
    media = {}
    if logo_name:
        media[f'word/media/{logo_name}'] = fit_png(_field_bytes(shop.logo), 25.4 / 20.4)
    if sig_name and shop.letter_signature:
        media[f'word/media/{sig_name}'] = fit_png(_field_bytes(shop.letter_signature), 48.0 / 10.8)
    return media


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

    replace = {'word/document.xml': document.encode('utf-8'), **_letter_media(shop, logo_name, sig_name)}

    if footer_name:
        contacts = dict(shop.footer_contacts)
        for old, key in zip(LETTER_FOOTER, ('phone', 'line', 'tiktok', 'shop')):
            footer = _replace_footer_contact(footer, old, contacts.get(key, ''))
        replace[footer_name] = footer.encode('utf-8')

    with tempfile.TemporaryDirectory(prefix='shopdoc_') as tmp:
        src = Path(tmp) / f'{uuid.uuid4().hex}.docx'
        src.write_bytes(_rewrite_zip(template, replace))
        return soffice_to_pdf(src)
