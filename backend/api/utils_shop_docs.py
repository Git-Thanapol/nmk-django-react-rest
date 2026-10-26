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

WARRANTY_REASONS = {
    'GENERAL': 'เนื่องจากสินค้ารายการนี้ พบข้อมูลระยะเวลาประกันไม่ตรงกับที่แจ้งไว้ที่หน้าการขายสินค้า',
    'SAMSUNG': 'เนื่องจากสินค้ารายการนี้ พบข้อมูลระยะเวลาการรับประกันที่แสดงในระบบของ Samsung '
               'ซึ่งไม่ตรงกับวันที่ลูกค้าเริ่มเปิดใช้งานจริง ทางร้านขอยืนยันว่าสินค้าดังกล่าวเป็นสินค้าเครื่องใหม่แท้จากศูนย์',
    'APPLE': 'เนื่องจากสินค้ารายการนี้ พบข้อมูลระยะเวลาการรับประกันที่แสดงในระบบของ Apple '
             'ซึ่งไม่ตรงกับวันที่ลูกค้าเริ่มเปิดใช้งานจริง ทางร้านขอยืนยันว่าสินค้าดังกล่าวเป็นสินค้าแท้จากศูนย์ '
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
    import weasyprint
    shop = doc.shop
    ctx = {
        'doc': doc, 'shop': shop,
        'logo': image_data_uri(shop.logo), 'signature': image_data_uri(shop.signature),
        'date_text': thai_date(doc.date, short=True),
        'printed': timezone.localtime().strftime('%d/%m/%Y %H:%M'),
    }
    if doc.is_warranty:
        ctx.update({
            'activated_text': thai_date(doc.activated_on),
            'until_text': thai_date(doc.warranty_until),
        })
        template = 'pdf/shop_warranty.html'
    else:
        items = list(doc.items.all())
        ctx.update({'items': items, 'filler': range(max(0, 8 - sum(2 if i.detail else 1 for i in items)))})
        template = 'pdf/shop_document.html'
    html = render_to_string(template, ctx)
    font_config, css = _font()
    return weasyprint.HTML(string=html, base_url=request.build_absolute_uri('/')).write_pdf(
        stylesheets=[css], font_config=font_config)


def _font():
    """Sarabun from the local static files, so the PDF never depends on an HTTP fetch of the font.

    The FontConfiguration must be shared between the CSS and write_pdf, or WeasyPrint ignores the @font-face.
    """
    import weasyprint
    from django.contrib.staticfiles import finders
    from weasyprint.text.fonts import FontConfiguration
    path = finders.find('fonts/Sarabun-Regular.ttf')
    fc = FontConfiguration()
    css = weasyprint.CSS(string=f"@font-face {{ font-family: 'Sarabun'; src: url('file://{path}'); }}", font_config=fc)
    return fc, css
