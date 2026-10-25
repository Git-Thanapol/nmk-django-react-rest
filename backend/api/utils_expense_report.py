"""Company expense report (รายงานค่าใช้จ่ายบริษัท): expenses grouped by category, Excel and PDF (ticket #23)."""
from decimal import Decimal

import openpyxl
from django.http import HttpResponse
from django.utils import timezone
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .models import Transaction

MONEY_KEYS = ('amount', 'discount', 'net', 'vat', 'total')
PDF_ROWS_PER_PAGE = 28


def thai_date(d):
    return f"{d.day:02d}/{d.month:02d}/{d.year + 543}"


def _sums(rows):
    return {k: sum((r[k] for r in rows), Decimal('0')) for k in MONEY_KEYS}


def expense_groups(company, start_date, end_date):
    """Expenses in the period, one group per category (in the category list order), each with its subtotal."""
    qs = (Transaction.objects.filter(type='EXPENSE', transaction_date__range=[start_date, end_date])
          .select_related('vendor').order_by('transaction_date', 'transaction_number'))
    if company:
        qs = qs.filter(company=company)
    by_cat = {}
    for tx in qs:
        by_cat.setdefault(tx.category, []).append({
            'date': tx.transaction_date, 'thai_date': thai_date(tx.transaction_date), 'number': tx.transaction_number,
            'reference': tx.reference, 'vendor': tx.vendor.name if tx.vendor else '', 'description': tx.description,
            'amount': tx.amount, 'discount': tx.discount_amount, 'net': tx.net_amount, 'vat': tx.tax_amount,
            'total': tx.total_amount,
        })
    groups = []
    for code, label in Transaction.CATEGORY_CHOICES:
        rows = by_cat.get(code)
        if rows:
            groups.append({'label': label, 'rows': rows, 'sum': _sums(rows)})
    grand = {k: sum((g['sum'][k] for g in groups), Decimal('0')) for k in MONEY_KEYS}
    return groups, grand


def _header(company, start_date, end_date):
    now = timezone.localtime()
    return {
        'company_name': str(company) if company else 'รวมทุกบริษัท (All Companies)',
        'company_tax_id': (getattr(company, 'tax_id', '') or '-') if company else '-',
        'period': f"ตั้งแต่วันที่ {thai_date(start_date)} ถึงวันที่ {thai_date(end_date)}",
        'printed_date': now.strftime('%d/%m/%Y'), 'printed_time': now.strftime('%H:%M:%S'),
    }


def generate_expense_report(company, start_date, end_date):
    groups, grand = expense_groups(company, start_date, end_date)
    info = _header(company, start_date, end_date)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'ค่าใช้จ่ายบริษัท'
    font = Font(name='Sarabun', size=10)
    bold = Font(name='Sarabun', size=10, bold=True)
    title = Font(name='Sarabun', size=14, bold=True)
    thin = Side(style='thin')
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal='center', vertical='center', wrap_text=True)
    right = Alignment(horizontal='right', vertical='center')
    group_fill = PatternFill('solid', fgColor='F2F2F2')
    money = '#,##0.00'

    headers = ['ลำดับ', 'วันที่', 'เลขที่เอกสาร', 'เลขที่ใบกำกับ/ใบเสร็จ', 'ผู้ขาย / ผู้ให้บริการ', 'รายละเอียด',
               'จำนวนเงิน', 'ส่วนลด', 'ยอดเงินสุทธิ', 'ภาษีมูลค่าเพิ่ม', 'รวมเป็นเงิน']
    for col, width in enumerate([6, 11, 15, 18, 30, 34, 14, 12, 14, 13, 14], start=1):
        ws.column_dimensions[get_column_letter(col)].width = width

    ws['A1'] = f"{info['printed_date']} {info['printed_time']}"
    for row, text, f in ((1, info['company_name'], title), (2, '- รายงานค่าใช้จ่ายบริษัท -', bold), (3, info['period'], font)):
        ws.merge_cells(start_row=row, start_column=4, end_row=row, end_column=8)
        c = ws.cell(row=row, column=4, value=text)
        c.font, c.alignment = f, center
    ws.merge_cells('I3:K3')
    ws['I3'] = f"เลขประจำตัวผู้เสียภาษี {info['company_tax_id']}"
    ws['I3'].alignment = right
    for col, text in enumerate(headers, start=1):
        c = ws.cell(row=5, column=col, value=text)
        c.font, c.alignment, c.border = bold, center, box
    ws.row_dimensions[5].height = 30
    ws.print_title_rows = '1:5'
    ws.freeze_panes = 'A6'

    def money_cells(row, sums, f):
        for col, key in zip(range(7, 12), MONEY_KEYS):
            c = ws.cell(row=row, column=col, value=sums[key])
            c.font, c.number_format, c.alignment, c.border = f, money, right, box

    row = 6
    for g in groups:
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=11)
        c = ws.cell(row=row, column=1, value=f"หมวด : {g['label']}")
        c.font = bold
        for col in range(1, 12):
            ws.cell(row=row, column=col).fill = group_fill
            ws.cell(row=row, column=col).border = box
        row += 1
        for i, r in enumerate(g['rows'], 1):
            for col, value in enumerate([i, r['thai_date'], r['number'], r['reference'], r['vendor'], r['description']], 1):
                c = ws.cell(row=row, column=col, value=value)
                c.font, c.border = font, box
                c.alignment = Alignment(horizontal='center' if col <= 2 else 'left', vertical='center')
            money_cells(row, r, font)
            row += 1
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        c = ws.cell(row=row, column=1, value=f"รวม {g['label']} ({len(g['rows'])} รายการ)")
        c.font, c.alignment = bold, right
        for col in range(1, 7):
            ws.cell(row=row, column=col).border = box
        money_cells(row, g['sum'], bold)
        row += 1

    if not groups:
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=11)
        ws.cell(row=row, column=1, value='ไม่มีรายการค่าใช้จ่ายในช่วงที่เลือก').alignment = center
        row += 1
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
    c = ws.cell(row=row, column=1, value='รวมค่าใช้จ่ายทั้งสิ้น')
    c.font, c.alignment = bold, right
    for col in range(1, 7):
        ws.cell(row=row, column=col).border = box
    money_cells(row, grand, bold)

    ws.page_setup.orientation = 'landscape'
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Expense_Report_{start_date}_{end_date}.xlsx"'
    wb.save(response)
    return response


def _pdf_pages(groups):
    """Lines in print order; a category carried over repeats its heading on the next page."""
    pages, page = [], []
    for g in groups:
        if len(page) + 3 > PDF_ROWS_PER_PAGE:  # heading, one row and the subtotal together
            pages.append(page)
            page = []
        page.append({'kind': 'group', 'g': g})
        for i, r in enumerate(g['rows'], 1):
            if len(page) >= PDF_ROWS_PER_PAGE:
                pages.append(page)
                page = [{'kind': 'group', 'g': g, 'cont': True}]
            page.append({'kind': 'row', 'r': r, 'seq': i})
        if len(page) >= PDF_ROWS_PER_PAGE:
            pages.append(page)
            page = [{'kind': 'group', 'g': g, 'cont': True}]
        page.append({'kind': 'sum', 'g': g})
    if len(page) >= PDF_ROWS_PER_PAGE:  # the grand total needs a line of its own
        pages.append(page)
        page = []
    pages.append(page)
    return pages


def generate_expense_report_pdf(company, start_date, end_date, base_url=None):
    import weasyprint
    from django.template.loader import render_to_string

    groups, grand = expense_groups(company, start_date, end_date)
    html = render_to_string('pdf/expense_report.html', {
        **_header(company, start_date, end_date), 'pages': _pdf_pages(groups), 'grand': grand,
        'row_count': sum(len(g['rows']) for g in groups),
    })
    pdf = weasyprint.HTML(string=html, base_url=base_url).write_pdf()
    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="Expense_Report_{start_date}_{end_date}.pdf"'
    return response
