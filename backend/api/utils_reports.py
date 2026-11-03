import openpyxl
from openpyxl.styles import Font, Alignment, Border, Side
from django.http import HttpResponse
from datetime import datetime, date
from django.db.models import Sum, Q, F
from django.db.models.functions import Coalesce
from decimal import Decimal

def get_thai_datetime():
    """Returns current datetime in Thai format: 29/03/2569 18:46:00"""
    now = datetime.now()
    year = now.year + 543
    return f"{now.day:02d}/{now.month:02d}/{year} {now.strftime('%H:%M:%S')}"

def get_thai_month_year(date_obj):
    """Returns Month Year in Thai: ตุลาคม ปี พ.ศ. 2568"""
    if not date_obj: return ""
    thai_months = [
        "", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
        "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"
    ]
    return f"{thai_months[date_obj.month]} ปี พ.ศ. {date_obj.year + 543}"

def _purchase_tax_rows(queryset, credit_notes, report_basis, expenses=None):
    """Purchase orders, expenses with input VAT and credit notes (negative), in date order for the chosen basis."""
    rows = []
    for po in queryset:
        rows.append({
            'sort': po.order_date if report_basis == 'create_date' else po.tax_sender_date,
            'date': po.order_date, 'doc_no': po.vendor_invoice_number or po.po_number, 'vendor': po.vendor,
            'value': po.pre_vat_amount, 'vat': po.tax_amount, 'kind': 'PO',
        })
    for tx in expenses or []:
        rows.append({
            'sort': tx.transaction_date if report_basis == 'create_date' else tx.tax_sender_date,
            'date': tx.transaction_date, 'doc_no': tx.reference or tx.transaction_number, 'vendor': tx.vendor,
            'value': tx.net_amount, 'vat': tx.tax_amount, 'kind': 'EXP',
        })
    for cn in credit_notes or []:
        rows.append({
            'sort': cn.issue_date if report_basis == 'create_date' else cn.tax_sender_date,
            # Just the number: the negative amounts mark it as a credit note (ticket #29)
            'date': cn.issue_date, 'doc_no': cn.credit_note_number,
            'vendor': cn.purchase_order.vendor,
            'value': -cn.pre_vat_amount, 'vat': -cn.tax_amount, 'kind': 'CN',
        })
    rows.sort(key=lambda r: r['sort'] or date.min)  # stable: keeps PO queryset order
    return rows

def generate_purchase_tax_report(queryset, company, start_date, end_date, report_basis='create_date', credit_notes=None,
                                 expenses=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Purchase Tax Report"

    font_header = Font(name='Sarabun', size=14, bold=True)
    font_sub = Font(name='Sarabun', size=11)
    font_bold = Font(name='Sarabun', size=11, bold=True)
    border_thin = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))
    align_center = Alignment(horizontal='center', vertical='center')
    align_right = Alignment(horizontal='right', vertical='center')

    ws.merge_cells('A1:B1'); ws['A1'] = get_thai_datetime()
    ws.merge_cells('D1:F1'); ws['D1'] = str(company); ws['D1'].font = font_header; ws['D1'].alignment = align_center
    ws.merge_cells('D2:F2'); ws['D2'] = "รายงานภาษีซื้อ"; ws['D2'].font = font_bold; ws['D2'].alignment = align_center
    
    basis_text = "(ยื่นตามวันที่เอกสาร)" if report_basis == 'create_date' else "(ยื่นตามวันที่จ่ายภาษี)"
    ws['D2'].value = f"รายงานภาษีซื้อ {basis_text}"

    ws.merge_cells('D3:F3')
    ws['D3'] = f"เดือนภาษี {get_thai_month_year(start_date)}" 
    ws['D3'].alignment = align_center

    tax_id = getattr(company, 'tax_id', '-')
    ws['H3'] = f"เลขประจำตัวผู้เสียภาษี {tax_id}"
    ws['H3'].alignment = align_right

    headers = [
        ('A5:A6', 'ลำดับ', 5), ('B5:C5', 'ใบกำกับภาษี', 0), ('B6:B6', 'วัน/เดือน/ปี', 12), ('C6:C6', 'เลขที่', 15),
        ('D5:D6', 'ชื่อผู้ขายสินค้า/ผู้รับบริการ', 30), ('E5:E6', 'เลขประจำตัวผู้เสียภาษี\nของผู้ขายสินค้า', 20),
        ('F5:G5', 'สถานประกอบการ', 0), ('F6:F6', 'สนญ.', 8), ('G6:G6', 'สาขาที่', 8),
        ('H5:H6', 'มูลค่าสินค้าหรือบริการ', 15), ('I5:I6', 'จำนวนเงินภาษีมูลค่าเพิ่ม', 15),
    ]
    for cell_range, text, width in headers:
        ws.merge_cells(cell_range)
        cell = ws[cell_range.split(':')[0]]
        cell.value = text
        cell.font = font_bold
        cell.alignment = align_center
        cell.border = border_thin
        for row in ws[cell_range]:
            for c in row: c.border = border_thin
        if width > 0: ws.column_dimensions[cell_range[0]].width = width

    ws.print_title_rows = '1:6'

    current_row = 7
    seq = 1
    total_value = 0
    total_vat = 0

    for row in _purchase_tax_rows(queryset, credit_notes, report_basis, expenses):
        po_date = row['date']
        thai_date = f"{po_date.day:02d}/{po_date.month:02d}/{po_date.year+543}"
        vendor_name = row['vendor'].name if row['vendor'] else "Unknown"
        vendor_tax = getattr(row['vendor'], 'tax_id', '')
        branch = getattr(row['vendor'], 'branch_number', '')
        val = row['value']
        vat = row['vat']
        total_value += val
        total_vat += vat

        data = [
            (seq, 'center'), (thai_date, 'center'), (row['doc_no'], 'left'), 
            (vendor_name, 'left'), (vendor_tax, 'center'), ('' if branch else 'X', 'center'), (branch, 'center'),
            (val, 'number'), (vat, 'number'),
        ]
        
        col_indices = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H', 'I']
        for i, (value, style_type) in enumerate(data):
            cell = ws[f"{col_indices[i]}{current_row}"]
            cell.value = value
            cell.font = font_sub
            cell.border = border_thin
            if style_type == 'number':
                cell.number_format = '#,##0.00'
                cell.alignment = align_right
            elif style_type == 'center':
                cell.alignment = align_center
            else:
                cell.alignment = Alignment(horizontal='left', vertical='center')
        current_row += 1
        seq += 1

    ws.merge_cells(f'A{current_row}:G{current_row}')
    ws[f'A{current_row}'] = "รวมทั้งสิ้น"
    ws[f'A{current_row}'].alignment = align_right
    ws[f'A{current_row}'].font = font_bold
    ws[f'A{current_row}'].border = border_thin
    for col in ['B','C','D','E','F','G']: ws[f'{col}{current_row}'].border = border_thin

    for col, val in [('H', total_value), ('I', total_vat)]:
        c = ws[f'{col}{current_row}']
        c.value = val
        c.font = font_bold
        c.number_format = '#,##0.00'
        c.alignment = align_right
        c.border = border_thin

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Purchase_Tax_{report_basis}_{start_date}.xlsx"'
    wb.save(response)
    return response

PURCHASE_TAX_PDF_ROWS = 28  # rows per landscape A4 page, as in the client's sample

def generate_purchase_tax_pdf(queryset, company, start_date, end_date, report_basis='create_date',
                              credit_notes=None, base_url=None, expenses=None):
    """Same rows as the Excel purchase tax report, laid out like the client's PDF sample."""
    import weasyprint
    from django.template.loader import render_to_string

    rows = _purchase_tax_rows(queryset, credit_notes, report_basis, expenses)
    for i, r in enumerate(rows, 1):
        r['seq'] = i
        r['thai_date'] = f"{r['date'].day:02d}/{r['date'].month:02d}/{r['date'].year + 543}"
        r['branch'] = getattr(r['vendor'], 'branch_number', '') or ''
    pages = [rows[i:i + PURCHASE_TAX_PDF_ROWS] for i in range(0, len(rows), PURCHASE_TAX_PDF_ROWS)] or [[]]
    now = datetime.now()
    html = render_to_string('pdf/purchase_tax_report.html', {
        'company_name': str(company),
        'company_tax_id': getattr(company, 'tax_id', None) or '-',
        'tax_month': get_thai_month_year(start_date),
        'printed_date': now.strftime('%d/%m/%Y'),
        'printed_time': now.strftime('%H:%M:%S'),
        'pages': pages,
        'page_count': len(pages),
        'row_count': len(rows),
        'total_value': sum((r['value'] for r in rows), Decimal('0')),
        'total_vat': sum((r['vat'] for r in rows), Decimal('0')),
    })
    pdf = weasyprint.HTML(string=html, base_url=base_url).write_pdf()
    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="Purchase_Tax_{report_basis}_{start_date}.pdf"'
    return response

def _sales_tax_rows(queryset, credit_notes, report_basis):
    """Tax invoices (pre-VAT value) plus sales credit notes (negative), in date order for the chosen basis."""
    rows = []
    for inv in queryset:
        rows.append({
            'sort': inv.invoice_date if report_basis == 'create_date' else inv.tax_sender_date,
            'date': inv.invoice_date, 'doc_no': inv.invoice_number, 'invoice': inv,
            'value': inv.grand_total - inv.tax_amount, 'vat': inv.tax_amount, 'is_credit': False,
        })
    for cn in credit_notes or []:
        rows.append({
            'sort': cn.issue_date if report_basis == 'create_date' else cn.tax_sender_date,
            'date': cn.issue_date, 'doc_no': cn.credit_note_number, 'invoice': cn.invoice,
            'credit_number': cn.credit_note_number,
            'value': -cn.pre_vat_amount, 'vat': -cn.tax_amount, 'is_credit': True,
        })
    rows.sort(key=lambda r: r['sort'] or date.min)  # stable: keeps invoice queryset order
    return rows

def generate_sales_tax_report(queryset, company, start_date, end_date, report_basis='create_date', credit_notes=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales Tax Report"

    font_header = Font(name='Sarabun', size=14, bold=True)
    font_sub = Font(name='Sarabun', size=11)
    font_bold = Font(name='Sarabun', size=11, bold=True)
    border_thin = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))
    align_center = Alignment(horizontal='center', vertical='center')
    align_right = Alignment(horizontal='right', vertical='center')

    ws.merge_cells('A1:B1'); ws['A1'] = get_thai_datetime()
    ws.merge_cells('D1:F1'); ws['D1'] = str(company); ws['D1'].font = font_header; ws['D1'].alignment = align_center
    ws.merge_cells('D2:F2')
    basis_text = "(ยื่นตามวันที่เอกสาร)" if report_basis == 'create_date' else "(ยื่นตามวันที่จ่ายภาษี)"
    ws['D2'].value = f"รายงานภาษีขาย {basis_text}"
    ws['D2'].font = font_bold; ws['D2'].alignment = align_center

    ws.merge_cells('D3:F3')
    ws['D3'] = f"เดือนภาษี {get_thai_month_year(start_date)}" 
    ws['D3'].alignment = align_center

    tax_id = getattr(company, 'tax_id', '-')
    ws['H3'] = f"เลขประจำตัวผู้เสียภาษี {tax_id}"
    ws['H3'].alignment = align_right

    headers = [
        ('A5:A6', 'ลำดับ', 5), ('B5:C5', 'ใบกำกับภาษี', 0), ('B6:B6', 'วัน/เดือน/ปี', 12), ('C6:C6', 'เลขที่', 15),
        ('D5:D6', 'ชื่อผู้ซื้อสินค้า/ผู้รับบริการ', 30), ('E5:E6', 'เลขประจำตัวผู้เสียภาษี\nของผู้ซื้อสินค้า', 20),
        ('F5:G5', 'สถานประกอบการ', 0), ('F6:F6', 'สนญ.', 8), ('G6:G6', 'สาขาที่', 8),
        ('H5:H6', 'มูลค่าสินค้าหรือบริการ', 15), ('I5:I6', 'จำนวนเงินภาษีมูลค่าเพิ่ม', 15),
    ]
    for cell_range, text, width in headers:
        ws.merge_cells(cell_range)
        cell = ws[cell_range.split(':')[0]]
        cell.value = text
        cell.font = font_bold
        cell.alignment = align_center
        cell.border = border_thin
        for row in ws[cell_range]:
            for c in row: c.border = border_thin
        if width > 0: ws.column_dimensions[cell_range[0]].width = width

    ws.print_title_rows = '1:6'

    current_row = 7
    seq = 1
    total_value = 0
    total_vat = 0

    for row in _sales_tax_rows(queryset, credit_notes, report_basis):
        inv = row['invoice']
        inv_date = row['date']
        thai_date = f"{inv_date.day:02d}/{inv_date.month:02d}/{inv_date.year+543}"
        cust_name = inv.recipient_name if inv.recipient_name else (inv.vendor.name if inv.vendor else "เงินสด/ไม่ระบุ")
        cust_tax = inv.vendor.tax_id if (inv.vendor and hasattr(inv.vendor, 'tax_id')) else ""
        # Value before VAT, after discount (same as the purchase tax report)
        val = row['value']
        vat = row['vat']
        total_value += val
        total_vat += vat

        data = [
            (seq, 'center'), (thai_date, 'center'), (row['doc_no'], 'left'),
            (cust_name, 'left'), (cust_tax, 'center'), ('X', 'center'), ('', 'center'),
            (val, 'number'), (vat, 'number'),
        ]

        col_indices = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H', 'I']
        for i, (value, style_type) in enumerate(data):
            cell = ws[f"{col_indices[i]}{current_row}"]
            cell.value = value
            cell.font = font_sub
            cell.border = border_thin
            if style_type == 'number':
                cell.number_format = '#,##0.00'
                cell.alignment = align_right
            elif style_type == 'center':
                cell.alignment = align_center
            else:
                cell.alignment = Alignment(horizontal='left', vertical='center')
        current_row += 1
        seq += 1

    ws.merge_cells(f'A{current_row}:G{current_row}')
    ws[f'A{current_row}'] = "รวมทั้งสิ้น"
    ws[f'A{current_row}'].alignment = align_right
    ws[f'A{current_row}'].font = font_bold
    ws[f'A{current_row}'].border = border_thin
    for col in ['B','C','D','E','F','G']: ws[f'{col}{current_row}'].border = border_thin

    for col, val in [('H', total_value), ('I', total_vat)]:
        c = ws[f'{col}{current_row}']
        c.value = val
        c.font = font_bold
        c.number_format = '#,##0.00'
        c.alignment = align_right
        c.border = border_thin

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Sales_Tax_{report_basis}_{start_date}.xlsx"'
    wb.save(response)
    return response

SALES_TAX_PDF_ROWS = 28  # rows per landscape A4 page, as in the client's sample

def generate_sales_tax_pdf(queryset, company, start_date, end_date, report_basis='create_date',
                           credit_notes=None, base_url=None):
    """Same rows as the Excel sales tax report, laid out like the purchase tax PDF (ticket #11)."""
    import weasyprint
    from django.template.loader import render_to_string

    rows = _sales_tax_rows(queryset, credit_notes, report_basis)
    for r in rows:
        inv = r['invoice']
        vendor = inv.vendor
        r['doc_no'] = r['credit_number'] if r['is_credit'] else r['doc_no']
        r['name'] = inv.recipient_name or (vendor.name if vendor else "เงินสด/ไม่ระบุ")
        r['tax_id'] = (vendor.tax_id if vendor else '') or ''
        r['branch'] = (getattr(vendor, 'branch_number', '') if vendor else '') or ''
        r['thai_date'] = f"{r['date'].day:02d}/{r['date'].month:02d}/{r['date'].year + 543}"
        r['value_abs'], r['vat_abs'] = abs(r['value']), abs(r['vat'])
    pages = [rows[i:i + SALES_TAX_PDF_ROWS] for i in range(0, len(rows), SALES_TAX_PDF_ROWS)] or [[]]
    total_value = sum((r['value'] for r in rows), Decimal('0'))
    total_vat = sum((r['vat'] for r in rows), Decimal('0'))
    now = datetime.now()
    html = render_to_string('pdf/sales_tax_report.html', {
        'company_name': str(company),
        'company_tax_id': getattr(company, 'tax_id', None) or '-',
        'tax_month': get_thai_month_year(start_date),
        'printed_date': now.strftime('%d/%m/%Y'),
        'printed_time': now.strftime('%H:%M:%S'),
        'pages': pages,
        'row_count': len(rows),
        'total_value': total_value, 'total_value_abs': abs(total_value),
        'total_vat': total_vat, 'total_vat_abs': abs(total_vat),
    })
    pdf = weasyprint.HTML(string=html, base_url=base_url).write_pdf()
    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="Sales_Tax_{report_basis}_{start_date}.pdf"'
    return response

COMBINED_TAX_PDF_ROWS = 28  # same page size as the purchase and sales tax PDFs


def _combined_tax_rows(po_qs, inv_qs, credit_notes, sales_credit_notes, report_basis, expenses=None):
    """Purchase and sales tax rows in one date-ordered list, built from the same rows as the two tax reports."""
    rows = []
    for r in _purchase_tax_rows(po_qs, credit_notes, report_basis, expenses):
        vendor = r['vendor']
        rows.append({
            'sort': r['sort'], 'date': r['date'], 'side': 0, 'doc_no': r['doc_no'],
            'type': {'PO': 'ซื้อ', 'EXP': 'ค่าใช้จ่าย', 'CN': 'ลดหนี้ซื้อ'}[r['kind']],
            'name': vendor.name if vendor else 'Unknown', 'tax_id': (getattr(vendor, 'tax_id', '') or ''),
            'branch': (getattr(vendor, 'branch_number', '') or ''),
            'buy_value': r['value'], 'buy_vat': r['vat'], 'sell_value': None, 'sell_vat': None,
        })
    for r in _sales_tax_rows(inv_qs, sales_credit_notes, report_basis):
        inv, vendor = r['invoice'], r['invoice'].vendor
        rows.append({
            'sort': r['sort'], 'date': r['date'], 'side': 1,
            'doc_no': r['credit_number'] if r['is_credit'] else r['doc_no'],
            'type': 'ลดหนี้ขาย' if r['is_credit'] else 'ขาย',
            'name': inv.recipient_name or (vendor.name if vendor else 'เงินสด/ไม่ระบุ'),
            'tax_id': (vendor.tax_id if vendor else '') or '',
            'branch': (getattr(vendor, 'branch_number', '') if vendor else '') or '',
            'buy_value': None, 'buy_vat': None, 'sell_value': r['value'], 'sell_vat': r['vat'],
        })
    rows.sort(key=lambda r: (r['sort'] or date.min, r['side'], str(r['doc_no'])))
    for i, r in enumerate(rows, 1):
        r['seq'] = i
        r['thai_date'] = f"{r['date'].day:02d}/{r['date'].month:02d}/{r['date'].year + 543}"
    return rows


def _combined_totals(rows):
    total = lambda key: sum((r[key] for r in rows if r[key] is not None), Decimal('0'))
    t = {k: total(k) for k in ('buy_value', 'buy_vat', 'sell_value', 'sell_vat')}
    t['net_vat'] = t['sell_vat'] - t['buy_vat']
    return t


def _basis_text(report_basis):
    return "(ยื่นตามวันที่เอกสาร)" if report_basis == 'create_date' else "(ยื่นตามวันที่จ่ายภาษี)"


def generate_combined_tax_report(po_qs, inv_qs, company, start_date, end_date, report_basis='create_date', credit_notes=None,
                                 sales_credit_notes=None, expenses=None):
    """One date-ordered table of purchase and sales tax, laid out like the purchase/sales tax reports (ticket #22)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Combined VAT Report"
    font_header = Font(name='Sarabun', size=14, bold=True)
    font_sub = Font(name='Sarabun', size=11)
    font_bold = Font(name='Sarabun', size=11, bold=True)
    border_thin = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))
    align_center = Alignment(horizontal='center', vertical='center', wrap_text=True)
    align_right = Alignment(horizontal='right', vertical='center')
    align_left = Alignment(horizontal='left', vertical='center')

    ws.merge_cells('A1:C1'); ws['A1'] = get_thai_datetime()
    ws.merge_cells('D1:I1'); ws['D1'] = str(company); ws['D1'].font = font_header; ws['D1'].alignment = align_center
    ws.merge_cells('D2:I2'); ws['D2'] = f"รายงานสรุปภาษีซื้อ - ขาย {_basis_text(report_basis)}"
    ws['D2'].font = font_bold; ws['D2'].alignment = align_center
    ws.merge_cells('D3:I3'); ws['D3'] = f"เดือนภาษี {get_thai_month_year(start_date)}"; ws['D3'].alignment = align_center
    ws.merge_cells('J3:L3'); ws['J3'] = f"เลขประจำตัวผู้เสียภาษี {getattr(company, 'tax_id', None) or '-'}"
    ws['J3'].alignment = align_right

    headers = [
        ('A5:A6', 'ลำดับ', 6), ('B5:C5', 'ใบกำกับภาษี', 0), ('B6:B6', 'วัน/เดือน/ปี', 12), ('C6:C6', 'เลขที่', 18),
        ('D5:D6', 'ประเภท', 10), ('E5:E6', 'ชื่อผู้ขาย / ผู้ซื้อสินค้าหรือผู้รับบริการ', 34),
        ('F5:F6', 'เลขประจำตัวผู้เสียภาษีอากร', 18),
        ('G5:H5', 'สถานประกอบการ', 0), ('G6:G6', 'สนญ.', 7), ('H6:H6', 'สาขาที่', 8),
        ('I5:J5', 'ภาษีซื้อ', 0), ('I6:I6', 'มูลค่าสินค้าหรือบริการ', 16), ('J6:J6', 'จำนวนเงินภาษี', 14),
        ('K5:L5', 'ภาษีขาย', 0), ('K6:K6', 'มูลค่าสินค้าหรือบริการ', 16), ('L6:L6', 'จำนวนเงินภาษี', 14),
    ]
    for cell_range, text, width in headers:
        first, last = cell_range.split(':')
        if first != last:
            ws.merge_cells(cell_range)
        cell = ws[first]
        cell.value, cell.font, cell.alignment = text, font_bold, align_center
        for row in ws[cell_range]:
            for c in row: c.border = border_thin
        if width > 0: ws.column_dimensions[first[0]].width = width
    ws.row_dimensions[6].height = 30
    ws.print_title_rows = '1:6'
    ws.freeze_panes = 'A7'

    rows = _combined_tax_rows(po_qs, inv_qs, credit_notes, sales_credit_notes, report_basis, expenses)
    current_row = 7
    for r in rows:
        data = [
            (r['seq'], 'center'), (r['thai_date'], 'center'), (r['doc_no'], 'left'), (r['type'], 'center'),
            (r['name'], 'left'), (r['tax_id'], 'center'), ('' if r['branch'] else 'X', 'center'), (r['branch'], 'center'),
            (r['buy_value'], 'number'), (r['buy_vat'], 'number'), (r['sell_value'], 'number'), (r['sell_vat'], 'number'),
        ]
        for col, (value, style) in enumerate(data, start=1):
            cell = ws.cell(row=current_row, column=col, value=value)
            cell.font, cell.border = font_sub, border_thin
            if style == 'number':
                cell.number_format, cell.alignment = '#,##0.00', align_right
            else:
                cell.alignment = Alignment(horizontal=style, vertical='center')
        current_row += 1

    t = _combined_totals(rows)
    ws.merge_cells(f'A{current_row}:H{current_row}')
    ws[f'A{current_row}'] = f"รวมทั้งสิ้น {len(rows):,} รายการ"
    ws[f'A{current_row}'].alignment, ws[f'A{current_row}'].font = align_right, font_bold
    for col in range(1, 9): ws.cell(row=current_row, column=col).border = border_thin
    for col, key in ((9, 'buy_value'), (10, 'buy_vat'), (11, 'sell_value'), (12, 'sell_vat')):
        c = ws.cell(row=current_row, column=col, value=t[key])
        c.font, c.number_format, c.alignment, c.border = font_bold, '#,##0.00', align_right, border_thin

    current_row += 2
    summary = [("ภาษีขาย", t['sell_vat']), ("หัก ภาษีซื้อ", t['buy_vat']),
               ("ภาษีที่ต้องชำระ" if t['net_vat'] >= 0 else "ภาษีที่ชำระเกิน", abs(t['net_vat']))]
    for i, (label, value) in enumerate(summary):
        ws.merge_cells(f'I{current_row + i}:K{current_row + i}')
        lc = ws[f'I{current_row + i}']; lc.value, lc.alignment = label, align_right
        vc = ws[f'L{current_row + i}']; vc.value, vc.number_format, vc.alignment = value, '#,##0.00', align_right
        lc.font = vc.font = font_bold if i == 2 else font_sub
        for col in range(9, 13): ws.cell(row=current_row + i, column=col).border = border_thin

    ws.page_setup.orientation = 'landscape'
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Combined_VAT_{report_basis}_{start_date}.xlsx"'
    wb.save(response)
    return response


def generate_combined_tax_pdf(po_qs, inv_qs, company, start_date, end_date, report_basis='create_date', credit_notes=None,
                              sales_credit_notes=None, base_url=None, expenses=None):
    """Same rows as the combined Excel, laid out like the purchase/sales tax PDFs."""
    import weasyprint
    from django.template.loader import render_to_string

    money = lambda v: '' if v is None else f"{v:,.2f}"
    rows = _combined_tax_rows(po_qs, inv_qs, credit_notes, sales_credit_notes, report_basis, expenses)
    for r in rows:
        r['fmt'] = {k: money(r[k]) for k in ('buy_value', 'buy_vat', 'sell_value', 'sell_vat')}
    t = _combined_totals(rows)
    t_fmt = {k: money(v) for k, v in t.items()}
    t_fmt['net_abs'] = money(abs(t['net_vat']))
    pages = [rows[i:i + COMBINED_TAX_PDF_ROWS] for i in range(0, len(rows), COMBINED_TAX_PDF_ROWS)] or [[]]
    if len(pages[-1]) > COMBINED_TAX_PDF_ROWS - 6:
        pages.append([])  # totals and the VAT summary need room of their own
    now = datetime.now()
    html = render_to_string('pdf/combined_tax_report.html', {
        'company_name': str(company),
        'company_tax_id': getattr(company, 'tax_id', None) or '-',
        'basis_text': _basis_text(report_basis),
        'tax_month': get_thai_month_year(start_date),
        'printed_date': now.strftime('%d/%m/%Y'),
        'printed_time': now.strftime('%H:%M:%S'),
        'pages': pages,
        'row_count': len(rows),
        't': t, 't_fmt': t_fmt,
    })
    pdf = weasyprint.HTML(string=html, base_url=base_url).write_pdf()
    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="Combined_VAT_{report_basis}_{start_date}.pdf"'
    return response
