"""Stock card report (รายงานบัญชีพิเศษและบัญชีคุมสินค้า): moving-average cost, Excel and PDF."""
from datetime import date
from decimal import Decimal

import openpyxl
from django.http import HttpResponse
from django.utils import timezone
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .models import Invoice, InvoiceItem, Product, PurchaseCreditNoteItem, PurchaseItem, SalesCreditNoteItem

RECEIPTS = ('PUR', 'CN', 'SR')
THAI_SHORT_MONTHS = ['', 'ม.ค.', 'ก.พ.', 'มี.ค.', 'เม.ย.', 'พ.ค.', 'มิ.ย.',
                     'ก.ค.', 'ส.ค.', 'ก.ย.', 'ต.ค.', 'พ.ย.', 'ธ.ค.']
PDF_ROWS_PER_PAGE = 30  # landscape A4, as in the client's sample (ticket #21)
ZERO = Decimal('0')


def thai_date(d):
    return f"{d.day:02d}/{d.month:02d}/{d.year + 543}"


def thai_long_date(d):
    return f"{d.day} {THAI_SHORT_MONTHS[d.month]} {d.year + 543}"


def _pre_vat_factor(subtotal, total, tax):
    """Unit cost x factor = cost before VAT, after the PO discount."""
    if not subtotal:
        return Decimal('1')
    return (Decimal(total or 0) - Decimal(tax or 0)) / Decimal(subtotal)


def _batch_cost(prefix, row):
    return Decimal(row[f'{prefix}unit_cost'] or 0) * _pre_vat_factor(
        row[f'{prefix}purchase_order__subtotal'], row[f'{prefix}purchase_order__total_amount'],
        row[f'{prefix}purchase_order__tax_amount'])


def _po_cost_fields(prefix):
    return [f'{prefix}unit_cost', f'{prefix}purchase_order__subtotal',
            f'{prefix}purchase_order__total_amount', f'{prefix}purchase_order__tax_amount']


def _movements(company, end_date, product_ids):
    """Every stock movement up to end_date, keyed by product: the rows that move PurchaseItem.remaining_quantity."""
    purchases = PurchaseItem.objects.filter(purchase_order__status='PAID', purchase_order__order_date__lte=end_date)
    returns = PurchaseCreditNoteItem.objects.filter(credit_note__status='ISSUED', credit_note__issue_date__lte=end_date)
    sales_returns = SalesCreditNoteItem.objects.filter(credit_note__status='ISSUED', credit_note__issue_date__lte=end_date,
                                                       invoice_item__purchase_item__isnull=False)
    # Any sale document holding a batch cuts stock, printed or not
    sales = (InvoiceItem.objects.filter(purchase_item__isnull=False, invoice__invoice_date__lte=end_date)
             .exclude(invoice__status__in=Invoice.STOCK_RELEASED_STATUSES))
    if company:
        purchases = purchases.filter(purchase_order__company=company)
        returns = returns.filter(credit_note__company=company)
        sales_returns = sales_returns.filter(credit_note__company=company)
        sales = sales.filter(invoice__company=company)
    if product_ids:
        purchases = purchases.filter(product_id__in=product_ids)
        returns = returns.filter(purchase_item__product_id__in=product_ids)
        sales_returns = sales_returns.filter(invoice_item__purchase_item__product_id__in=product_ids)
        sales = sales.filter(purchase_item__product_id__in=product_ids)

    by_product = {}

    def add(pid, **tx):
        by_product.setdefault(pid, []).append(tx)

    for r in purchases.values('id', 'product_id', 'quantity', 'purchase_order__order_date', 'purchase_order__po_number',
                              'purchase_order__vendor_invoice_number', *_po_cost_fields('')):
        add(r['product_id'], date=r['purchase_order__order_date'], type='PUR', id=r['id'],
            ref=r['purchase_order__vendor_invoice_number'] or r['purchase_order__po_number'],
            qty=Decimal(r['quantity']), cost=_batch_cost('', r))
    for r in returns.values('id', 'purchase_item__product_id', 'quantity', 'credit_note__issue_date',
                            'credit_note__credit_note_number', *_po_cost_fields('purchase_item__')):
        # Goods sent back to the vendor: a negative receipt
        add(r['purchase_item__product_id'], date=r['credit_note__issue_date'], type='CN', id=r['id'],
            ref=r['credit_note__credit_note_number'], qty=-Decimal(r['quantity']), cost=_batch_cost('purchase_item__', r))
    for r in sales_returns.values('id', 'invoice_item__purchase_item__product_id', 'quantity', 'credit_note__issue_date',
                                  'credit_note__credit_note_number', *_po_cost_fields('invoice_item__purchase_item__')):
        add(r['invoice_item__purchase_item__product_id'], date=r['credit_note__issue_date'], type='SR', id=r['id'],
            ref=r['credit_note__credit_note_number'], qty=Decimal(r['quantity']),
            cost=_batch_cost('invoice_item__purchase_item__', r))
    for r in sales.values('id', 'purchase_item__product_id', 'quantity', 'invoice__invoice_date', 'invoice__invoice_number'):
        add(r['purchase_item__product_id'], date=r['invoice__invoice_date'], type='SAL', id=r['id'],
            ref=r['invoice__invoice_number'], qty=Decimal(r['quantity'] or 0), cost=ZERO)
    return by_product


def stock_card(company, start_date, end_date, product_ids=None):
    """One block per product: brought forward, movements in the period, totals and the closing balance."""
    by_product = _movements(company, end_date, product_ids)
    wanted = set(by_product) | set(product_ids or [])
    products = Product.objects.filter(pk__in=wanted).order_by('sku', 'id')

    blocks = []
    for product in products:
        txs = sorted(by_product.get(product.pk, []),
                     key=lambda t: (t['date'] or date.min, t['type'] not in RECEIPTS, t['id']))
        qty = amount = avg = ZERO
        bf = {'qty': ZERO, 'cost': ZERO, 'amount': ZERO}
        rows = []
        for tx in txs:
            if tx['type'] in RECEIPTS:
                tx['amount'] = tx['qty'] * tx['cost']
                qty += tx['qty']
                amount += tx['amount']
                if qty > 0:
                    avg = amount / qty
            else:
                # Issued at the moving average of what is on hand
                tx['cost'] = avg
                tx['amount'] = tx['qty'] * avg
                qty -= tx['qty']
                amount -= tx['amount']
            tx.update(bal_qty=qty, bal_cost=avg, bal_amount=amount)
            if (tx['date'] or date.min) < start_date:
                bf = {'qty': qty, 'cost': avg, 'amount': amount}
            else:
                rows.append(tx)
        if not rows and not bf['qty'] and product.pk not in (product_ids or []):
            continue

        ins = [t for t in rows if t['type'] in RECEIPTS]
        outs = [t for t in rows if t['type'] not in RECEIPTS]
        in_qty, in_amount = sum((t['qty'] for t in ins), ZERO), sum((t['amount'] for t in ins), ZERO)
        out_qty, out_amount = sum((t['qty'] for t in outs), ZERO), sum((t['amount'] for t in outs), ZERO)
        end = ({'qty': rows[-1]['bal_qty'], 'cost': rows[-1]['bal_cost'], 'amount': rows[-1]['bal_amount']}
               if rows else dict(bf))
        blocks.append({
            'product': product, 'sku': product.sku, 'name': product.name, 'bf': bf, 'rows': rows,
            'in_qty': in_qty, 'in_amount': in_amount, 'in_cost': in_amount / in_qty if in_qty else ZERO,
            'out_qty': out_qty, 'out_amount': out_amount, 'out_cost': out_amount / out_qty if out_qty else ZERO,
            'end': end,
        })
    return blocks


def _header_info(company, start_date, end_date):
    now = timezone.localtime()
    return {
        'company_name': str(company) if company else 'รวมทุกบริษัท (All Companies)',
        'company_tax_id': (getattr(company, 'tax_id', '') or '-') if company else '-',
        'period': f"ตั้งแต่วันที่ {thai_long_date(start_date)} จนถึงวันที่ {thai_long_date(end_date)}",
        'printed_date': now.strftime('%d/%m/%Y'), 'printed_time': now.strftime('%H:%M:%S'),
    }


# --- Excel ---

def generate_stock_report(company, start_date, end_date, product_ids=None):
    """Stock card sheet laid out like the client's sample, plus a closing-balance summary sheet."""
    blocks = stock_card(company, start_date, end_date, product_ids)
    info = _header_info(company, start_date, end_date)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'บัญชีคุมสินค้า'

    font = Font(name='Sarabun', size=10)
    bold = Font(name='Sarabun', size=10, bold=True)
    title = Font(name='Sarabun', size=13, bold=True)
    thin, medium = Side(style='thin'), Side(style='medium')
    center = Alignment(horizontal='center', vertical='center')
    right = Alignment(horizontal='right', vertical='center')
    left = Alignment(horizontal='left', vertical='center')
    product_fill = PatternFill('solid', fgColor='F2F2F2')
    num = '#,##0.0000;-#,##0.0000;-'

    for i, width in enumerate([12, 6, 22, 11, 14, 16, 11, 14, 16, 11, 14, 17], start=1):
        ws.column_dimensions[get_column_letter(i)].width = width

    def border(row, top=None, bottom=None):
        for col in range(1, 13):
            ws.cell(row=row, column=col).border = Border(
                left=medium if col in (1, 4, 7, 10) else None, right=medium if col == 12 else None,
                top=top, bottom=bottom)

    def put(row, col, value, fmt=None, align=None, f=font):
        c = ws.cell(row=row, column=col, value=value)
        c.font = f
        if fmt:
            c.number_format = fmt
            c.alignment = right
        elif align:
            c.alignment = align
        return c

    put(1, 1, info['printed_date'])
    put(2, 1, info['printed_time'])
    put(3, 1, f"เลขประจำตัวผู้เสียภาษี : {info['company_tax_id']}")
    for row, text, f in ((1, info['company_name'], title), (2, '- รายงานบัญชีพิเศษและบัญชีคุมสินค้า -', bold),
                         (3, info['period'], font)):
        ws.merge_cells(start_row=row, start_column=4, end_row=row, end_column=9)
        put(row, 4, text, align=center, f=f)

    for col, text in ((1, ''), (4, 'รายการรับ'), (7, 'รายการจ่าย'), (10, 'คงเหลือ')):
        ws.merge_cells(start_row=5, start_column=col, end_row=5, end_column=col + 2)
        put(5, col, text, align=center, f=bold)
    for col, text in enumerate(['วันที่', 'T/C', 'เลขที่ใบกำกับ'] + ['จำนวน', 'ต้นทุนเฉลี่ย', 'รวมเป็นเงิน'] * 3, start=1):
        put(6, col, text, align=center, f=bold)
    border(5, top=medium, bottom=thin)
    border(6, bottom=medium)
    ws.print_title_rows = '1:6'
    ws.freeze_panes = 'A7'

    row = 7
    for b in blocks:
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=3)
        put(row, 1, f"รหัสสินค้า : {b['sku']}", f=bold)
        ws.merge_cells(start_row=row + 1, start_column=1, end_row=row + 1, end_column=3)
        put(row + 1, 1, f"ชื่อสินค้า : {b['name']}", f=bold)
        for r in (row, row + 1):
            for col in range(1, 13):
                ws.cell(row=r, column=col).fill = product_fill
            border(r, top=thin if r == row else None)
        row += 2

        put(row, 1, thai_date(start_date), align=left)
        put(row, 2, 'B/F', align=center)
        for col, key in ((10, 'qty'), (11, 'cost'), (12, 'amount')):
            put(row, col, b['bf'][key], num)
        border(row)
        row += 1

        for tx in b['rows']:
            put(row, 1, thai_date(tx['date']), align=left)
            put(row, 2, tx['type'], align=center)
            put(row, 3, tx['ref'], align=left)
            base = 4 if tx['type'] in RECEIPTS else 7
            put(row, base, tx['qty'], num)
            put(row, base + 1, tx['cost'], num)
            put(row, base + 2, tx['amount'], num)
            put(row, 10, tx['bal_qty'], num)
            put(row, 11, tx['bal_cost'], num)
            put(row, 12, tx['bal_amount'], num)
            border(row)
            row += 1

        for col, value in ((4, b['in_qty']), (5, b['in_cost']), (6, b['in_amount']),
                           (7, b['out_qty']), (8, b['out_cost']), (9, b['out_amount']),
                           (10, b['end']['qty']), (11, b['end']['cost']), (12, b['end']['amount'])):
            put(row, col, value, num, f=bold)
        border(row, top=thin, bottom=medium)
        row += 1

    if not blocks:
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=12)
        put(row, 1, 'ไม่มีความเคลื่อนไหวของสินค้าในช่วงที่เลือก', align=center)
        row += 1
    put(row + 1, 1, '*** จบรายงาน ***', f=bold)

    ws.page_setup.orientation = 'landscape'
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.oddHeader.right.text = 'Page &P / &N'

    _summary_sheet(wb, blocks, info, start_date, font, bold, title, num)

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Stock_Report_{start_date}_{end_date}.xlsx"'
    wb.save(response)
    return response


def _summary_sheet(wb, blocks, info, start_date, font, bold, title, num):
    """One line per product: brought forward, in, out, closing balance — with a grand total."""
    ws = wb.create_sheet('สรุปคงเหลือ')
    ws['A1'] = info['company_name']
    ws['A1'].font = title
    ws['A2'] = f"สรุปสินค้าคงเหลือ {info['period']}"
    ws['A2'].font = bold
    headers = ['รหัสสินค้า', 'ชื่อสินค้า', f"ยกมา {thai_date(start_date)}", 'มูลค่ายกมา', 'รับ (จำนวน)', 'รับ (มูลค่า)',
               'จ่าย (จำนวน)', 'จ่าย (มูลค่า)', 'คงเหลือ', 'ต้นทุนเฉลี่ย', 'มูลค่าคงเหลือ']
    thin = Side(style='thin')
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    for col, text in enumerate(headers, start=1):
        c = ws.cell(row=4, column=col, value=text)
        c.font, c.border = bold, box
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        ws.column_dimensions[get_column_letter(col)].width = 40 if col == 2 else 15
    ws.freeze_panes = 'A5'

    row = 5
    for b in blocks:
        values = [b['sku'], b['name'], b['bf']['qty'], b['bf']['amount'], b['in_qty'], b['in_amount'],
                  b['out_qty'], b['out_amount'], b['end']['qty'], b['end']['cost'], b['end']['amount']]
        for col, value in enumerate(values, start=1):
            c = ws.cell(row=row, column=col, value=value)
            c.font, c.border = font, box
            if col > 2:
                c.number_format = num
        row += 1
    ws.cell(row=row, column=2, value='รวมทั้งสิ้น').font = bold
    for col, key in ((4, lambda b: b['bf']['amount']), (6, lambda b: b['in_amount']),
                     (8, lambda b: b['out_amount']), (11, lambda b: b['end']['amount'])):
        c = ws.cell(row=row, column=col, value=sum((key(b) for b in blocks), ZERO))
        c.font, c.border, c.number_format = bold, box, num


# --- PDF ---

def _pdf_pages(blocks):
    """Split the blocks into pages; a product carried over repeats its header at the top of the next page."""
    pages, page, used = [], [], 0

    def new_page():
        nonlocal page, used
        pages.append(page)
        page, used = [], 0

    for b in blocks:
        lines = [{'kind': 'bf', 'start': True}] + [{'kind': 'tx', 'tx': t} for t in b['rows']] + [{'kind': 'total'}]
        if used and used + 4 > PDF_ROWS_PER_PAGE:  # header, B/F and at least one more line
            new_page()
        page.append({'kind': 'product', 'block': b})
        used += 2
        for line in lines:
            if used >= PDF_ROWS_PER_PAGE:
                new_page()
                page.append({'kind': 'product', 'block': b})
                used = 2
            line['block'] = b
            page.append(line)
            used += 1
    pages.append(page)
    return pages


def generate_stock_report_pdf(company, start_date, end_date, product_ids=None, base_url=None):
    import weasyprint
    from django.template.loader import render_to_string

    blocks = stock_card(company, start_date, end_date, product_ids)
    for b in blocks:
        for tx in b['rows']:
            tx['thai_date'] = thai_date(tx['date'])
            tx['is_in'] = tx['type'] in RECEIPTS
    html = render_to_string('pdf/stock_report.html', {
        **_header_info(company, start_date, end_date),
        'start_thai': thai_date(start_date), 'pages': _pdf_pages(blocks), 'empty': not blocks,
    })
    pdf = weasyprint.HTML(string=html, base_url=base_url).write_pdf()
    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="Stock_Report_{start_date}_{end_date}.pdf"'
    return response
