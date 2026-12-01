"""Shop-front documents (ticket #25): numbering, warranty letter text, PDF rendering."""
import base64
import mimetypes
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import Max
from django.template.loader import render_to_string
from django.utils import timezone

from .models import ShopDocument

THAI_MONTH_NAMES = ['', 'มกราคม', 'กุมภาพันธ์', 'มีนาคม', 'เมษายน', 'พฤษภาคม', 'มิถุนายน',
                    'กรกฎาคม', 'สิงหาคม', 'กันยายน', 'ตุลาคม', 'พฤศจิกายน', 'ธันวาคม']

# Line breaks are where the shop's Word letters break the line (printed as-is in the PDF)
WARRANTY_REASONS = {
    'GENERAL': 'เนื่องจากสินค้ารายการนี้ พบข้อมูลระยะเวลาประกันไม่ตรงกับที่แจ้งไว้ที่หน้าการขายสินค้า',
    'SAMSUNG': 'เนื่องจากสินค้ารายการนี้ พบข้อมูลระยะเวลาการรับประกันที่แสดงในระบบของ  Samsung\n'
               'ซึ่งไม่ตรงกับวันที่ลูกค้าเริ่มเปิดใช้งานจริง ทางร้านขอยืนยันว่าสินค้าดังกล่าวเป็นสินค้าเครื่องใหม่แท้จากศูนย์',
    'APPLE': 'เนื่องจากสินค้ารายการนี้พบข้อมูลระยะเวลาการรับประกันที่แสดงในระบบของ Apple\n'
             'ซึ่งไม่ตรงกับวันที่ลูกค้าเริ่มเปิดใช้งานจริง ทางร้านขอยืนยันว่าสินค้าดังกล่าวเป็นสินค้าแท้จากศูนย์\n'
             'และก่อนส่งมอบให้ลูกค้า ทางร้านไม่มีการเปิดใช้งาน (Activate) หรือลงทะเบียนใช้งานมาก่อนแต่อย่างใด',
}
WARRANTY_PERIODS = [(1, '1 เดือน'), (3, '3 เดือน'), (6, '6 เดือน'), (12, '1 ปี'), (24, '2 ปี')]


def thai_date(d, short=False):
    """09 ตุลาคม 2569 (or 09/10/2569 when short)."""
    if not d:
        return ''
    if short:
        return f'{d.day:02d}/{d.month:02d}/{d.year + 543}'
    return f'{d.day:02d} {THAI_MONTH_NAMES[d.month]} {d.year + 543}'


def add_months(d, months):
    """Same day N months later; clamps to the month's last day (31 Jan + 1 → 28/29 Feb)."""
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    return date(year, month, 28)


def number_prefix(doc_type, d):
    """SV690526- : series + 2-digit Buddhist year + month + day."""
    return f'{ShopDocument.SERIES[doc_type]}{(d.year + 543) % 100:02d}{d.month:02d}{d.day:02d}-'


def next_number(shop, doc_type, d):
    """Per shop, per day, per series (quotations and receipts share SV). Call inside a transaction."""
    prefix = number_prefix(doc_type, d)
    last = (ShopDocument.objects.select_for_update().filter(shop=shop, number__startswith=prefix)
            .aggregate(m=Max('number'))['m'])
    seq = int(last[len(prefix):]) + 1 if last else 1
    return f'{prefix}{seq:03d}'


def image_data_uri(field):
    """Embed a private-storage image in the PDF HTML (WeasyPrint cannot fetch private files by URL)."""
    if not field:
        return ''
    try:
        with field.open('rb') as fh:
            data = fh.read()
    except (FileNotFoundError, ValueError, OSError):
        return ''
    mime = mimetypes.guess_type(field.name)[0] or 'image/png'
    return f'data:{mime};base64,{base64.b64encode(data).decode()}'


def static_data_uri(name):
    """A static image (letter icons) as a data URI, so the PDF needs no HTTP fetch."""
    from django.contrib.staticfiles import finders
    path = finders.find(name)
    if not path:
        return ''
    with open(path, 'rb') as fh:
        data = fh.read()
    return f'data:{mimetypes.guess_type(path)[0] or "image/png"};base64,{base64.b64encode(data).decode()}'


ITEMS_PER_PAGE = 6  # half-A4 form: the item table has 6 fixed rows on every page (S/N sits inside the row)


def paginate_items(items, per_page=ITEMS_PER_PAGE):
    """Split items into pages of per_page rows. Each page is (items, filler_count) so the table keeps its size."""
    items = list(items)
    pages = [items[i:i + per_page] for i in range(0, len(items), per_page)] or [[]]
    return [(page, per_page - len(page)) for page in pages]


def recalc_total(doc):
    doc.total = sum((it.amount for it in doc.items.all()), Decimal('0'))
    return doc.total


@transaction.atomic
def copy_document(src, doc_type, user):
    """A receipt from a quotation (or a fresh copy); items are copied and a new number is issued."""
    today = timezone.localdate()
    doc = ShopDocument(
        shop=src.shop, doc_type=doc_type, date=today, number=next_number(src.shop, doc_type, today),
        customer_name=src.customer_name, customer_address=src.customer_address, customer_phone=src.customer_phone,
        payment_note=src.payment_note, terms=src.terms, remark=src.remark, total=src.total,
        source=src, created_by=user,
    )
    doc.save()
    for it in src.items.all():
        it.pk = None
        it.document = doc
        it.save()
    return doc


def render_pdf(request, doc):
    """Warranty letter: the client's own Word file filled in and printed by LibreOffice (the HTML letter is
    only the fallback when LibreOffice fails). Quotation / receipt: the A5 HTML form the client specified."""
    if doc.is_warranty:
        import logging
        from .utils_office import render_warranty_docx
        try:
            return render_warranty_docx(doc)
        except Exception as e:  # noqa: BLE001 - any failure falls back to the HTML layout, but is logged
            logging.getLogger(__name__).exception('Office render failed for %s: %s', doc, e)
    return render_html_pdf(request, doc)


def issuer_name(user):
    """The person who issued the document, as printed under the shop's signature."""
    if not user:
        return ''
    return user.get_full_name().strip() or user.get_username()


def render_html_pdf(request, doc):
    import weasyprint
    shop = doc.shop
    ctx = {
        'doc': doc, 'shop': shop,
        'logo': image_data_uri(shop.logo), 'signature': image_data_uri(shop.signature),
        'date_text': thai_date(doc.date, short=True),
        'issuer': issuer_name(doc.created_by),
        'printed': timezone.localtime().strftime('%d/%m/%Y %H:%M'),
    }
    if doc.is_warranty:
        ctx.update({
            'activated_text': thai_date(doc.activated_on),
            'until_text': thai_date(doc.warranty_until),
            'divider': static_data_uri('shop_docs/divider.png'), 'alert': static_data_uri('shop_docs/alert.png'),
            'contacts': [(static_data_uri(f'shop_docs/icon_{icon}.png'), text) for icon, text in shop.footer_contacts],
        })
        template = 'pdf/shop_warranty.html'
    else:
        pages = paginate_items(list(doc.items.all()))
        ctx.update({'pages': [{'items': its, 'filler': range(fill), 'last': i == len(pages) - 1}
                              for i, (its, fill) in enumerate(pages)], 'page_count': len(pages)})
        template = 'pdf/shop_document.html'
    html = render_to_string(template, ctx)
    font_config, css = _font()
    return weasyprint.HTML(string=html, base_url=request.build_absolute_uri('/')).write_pdf(
        stylesheets=[css], font_config=font_config)


def _font():
    """Sarabun and TH Sarabun New from the local static files, so the PDF never depends on an HTTP fetch.

    The FontConfiguration must be shared between the CSS and write_pdf, or WeasyPrint ignores the @font-face.
    """
    import weasyprint
    from django.contrib.staticfiles import finders
    from weasyprint.text.fonts import FontConfiguration
    faces = [('Sarabun', 'normal', 'fonts/Sarabun-Regular.ttf'),
             ('Sarabun', 'bold', 'fonts/Sarabun-Bold.ttf'),
             ('TH Sarabun New', 'normal', 'fonts/THSarabunNew.ttf'),
             ('TH Sarabun New', 'bold', 'fonts/THSarabunNew-Bold.ttf')]
    css = ''.join(f"@font-face {{ font-family: '{fam}'; font-weight: {w}; src: url('file://{finders.find(name)}'); }}"
                  for fam, w, name in faces)
    fc = FontConfiguration()
    return fc, weasyprint.CSS(string=css, font_config=fc)
