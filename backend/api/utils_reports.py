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

def _purchase_tax_rows(queryset, credit_notes, report_basis):
    """Purchase orders plus credit notes (negative), in date order for the chosen basis."""
    rows = []
    for po in queryset:
        rows.append({
            'sort': po.order_date if report_basis == 'create_date' else po.tax_sender_date,
            'date': po.order_date, 'doc_no': po.vendor_invoice_number or po.po_number, 'vendor': po.vendor,
            'value': po.pre_vat_amount, 'vat': po.tax_amount,
        })
    for cn in credit_notes or []:
        rows.append({
            'sort': cn.issue_date if report_basis == 'create_date' else cn.tax_sender_date,
            'date': cn.issue_date, 'doc_no': f"{cn.credit_note_number} (ลดหนี้)",
            'vendor': cn.purchase_order.vendor,
            'value': -cn.pre_vat_amount, 'vat': -cn.tax_amount,
        })
    rows.sort(key=lambda r: r['sort'] or date.min)  # stable: keeps PO queryset order
    return rows

def generate_purchase_tax_report(queryset, company, start_date, end_date, report_basis='create_date', credit_notes=None):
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

    for row in _purchase_tax_rows(queryset, credit_notes, report_basis):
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
                              credit_notes=None, base_url=None):
    """Same rows as the Excel purchase tax report, laid out like the client's PDF sample."""
    import weasyprint
    from django.template.loader import render_to_string

    rows = _purchase_tax_rows(queryset, credit_notes, report_basis)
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
            'date': cn.issue_date, 'doc_no': f"{cn.credit_note_number} (ลดหนี้)", 'invoice': cn.invoice,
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

def generate_combined_tax_report(po_qs, inv_qs, company_name, start_date, end_date, report_basis='create_date', credit_notes=None,
                                 sales_credit_notes=None):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Combined VAT Report"
    font_header = Font(name='Sarabun', size=14, bold=True)
    font_sub = Font(name='Sarabun', size=11)
    font_bold = Font(name='Sarabun', size=11, bold=True)
    border_thin = Border(left=Side(style='thin'), right=Side(style='thin'), top=Side(style='thin'), bottom=Side(style='thin'))
    align_center = Alignment(horizontal='center', vertical='center')
    align_right = Alignment(horizontal='right', vertical='center')

    ws.merge_cells('A1:B1'); ws['A1'] = get_thai_datetime()
    ws.merge_cells('E1:G1'); ws['E1'] = str(company_name); ws['E1'].font = font_header; ws['E1'].alignment = align_center
    ws.merge_cells('E2:G2')
    basis_text = "(ยื่นตามวันที่เอกสาร)" if report_basis == 'create_date' else "(ยื่นตามวันที่จ่ายภาษี)"
    ws['E2'] = f"รายงานสรุปภาษีซื้อ - ขาย {basis_text}"; ws['E2'].font = font_bold; ws['E2'].alignment = align_center
    ws.merge_cells('E3:G3'); ws['E3'] = f"เดือนภาษี {get_thai_month_year(start_date)}"; ws['E3'].alignment = align_center

    headers = [('A5:A6', 'ลำดับ', 5), ('B5:B6', 'วัน/เดือน/ปี', 12), ('C5:C6', 'เลขที่เอกสาร', 15), ('D5:D6', 'ประเภท', 10), ('E5:E6', 'ชื่อผู้ซื้อ / ผู้ขาย', 30), ('F5:F6', 'เลขผู้เสียภาษี', 18), ('G5:H5', 'ภาษีซื้อ (Purchase Tax)', 0), ('G6:G6', 'มูลค่า', 15), ('H6:H6', 'ภาษี', 12), ('I5:J5', 'ภาษีขาย (Sales Tax)', 0), ('I6:I6', 'มูลค่า', 15), ('J6:J6', 'ภาษี', 12)]
    for cell_range, text, width in headers:
        if ':' in cell_range and cell_range.split(':')[0] != cell_range.split(':')[1]: ws.merge_cells(cell_range)
        cell = ws[cell_range.split(':')[0]]; cell.value = text; cell.font = font_bold; cell.alignment = align_center; cell.border = border_thin
        for row in ws[cell_range]:
            for c in row: c.border = border_thin
        if width > 0: ws.column_dimensions[cell_range[0]].width = width

    combined_data = []
    for po in po_qs:
        combined_data.append({'sort_date': po.order_date if report_basis == 'create_date' else po.tax_sender_date, 'priority': 1, 'doc_no': po.vendor_invoice_number or po.po_number, 'type': 'ซื้อ (Buy)', 'name': po.vendor.name if po.vendor else '-', 'tax_id': getattr(po.vendor, 'tax_id', '-'), 'buy_base': po.pre_vat_amount, 'buy_vat': po.tax_amount, 'sell_base': 0, 'sell_vat': 0})
    for cn in credit_notes or []:
        combined_data.append({'sort_date': cn.issue_date if report_basis == 'create_date' else cn.tax_sender_date, 'priority': 1, 'doc_no': cn.credit_note_number, 'type': 'ลดหนี้ซื้อ', 'name': cn.purchase_order.vendor.name, 'tax_id': cn.purchase_order.vendor.tax_id or '-', 'buy_base': -cn.pre_vat_amount, 'buy_vat': -cn.tax_amount, 'sell_base': 0, 'sell_vat': 0})
    for row in _sales_tax_rows(inv_qs, sales_credit_notes, report_basis):
        inv = row['invoice']
        combined_data.append({'sort_date': row['sort'], 'priority': 2, 'doc_no': row['doc_no'], 'type': 'ลดหนี้ขาย' if row['is_credit'] else 'ขาย (Sell)', 'name': inv.recipient_name if inv.recipient_name else (inv.vendor.name if inv.vendor else "เงินสด"), 'tax_id': inv.vendor.tax_id if (inv.vendor and hasattr(inv.vendor, 'tax_id')) else "", 'buy_base': 0, 'buy_vat': 0, 'sell_base': row['value'], 'sell_vat': row['vat']})
    combined_data.sort(key=lambda x: (x['sort_date'], x['priority'], x['doc_no']))

    current_row, seq, tbb, tbv, tsb, tsv = 7, 1, 0, 0, 0, 0
    for item in combined_data:
        d = item['sort_date']; thai_date = f"{d.day:02d}/{d.month:02d}/{d.year+543}" if d else "-"
        tbb += item['buy_base']; tbv += item['buy_vat']; tsb += item['sell_base']; tsv += item['sell_vat']
        row_cells = [(seq, 'center'), (thai_date, 'center'), (item['doc_no'], 'left'), (item['type'], 'center'), (item['name'], 'left'), (item['tax_id'], 'center'), (item['buy_base'], 'number'), (item['buy_vat'], 'number'), (item['sell_base'], 'number'), (item['sell_vat'], 'number')]
        col_indices = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H', 'I', 'J']
        for i, (val, style) in enumerate(row_cells):
            cell = ws[f"{col_indices[i]}{current_row}"]; cell.value = val; cell.border = border_thin; cell.font = font_sub
            if style == 'number':
                cell.number_format = '#,##0.00'; cell.alignment = align_right
                if val == 0: cell.font = Font(color="D3D3D3")
            elif style == 'center': cell.alignment = align_center
            else: cell.alignment = Alignment(horizontal='left', vertical='center')
        current_row += 1; seq += 1

    ws.merge_cells(f'A{current_row}:F{current_row}'); ws[f'A{current_row}'] = "รวมทั้งสิ้น"; ws[f'A{current_row}'].alignment = align_right; ws[f'A{current_row}'].font = font_bold
    for c in ['A','B','C','D','E','F']: ws[f'{c}{current_row}'].border = border_thin
    for i, val in enumerate([tbb, tbv, tsb, tsv]):
        cell = ws[f"{['G','H','I','J'][i]}{current_row}"]; cell.value = val; cell.number_format = '#,##0.00'; cell.font = font_bold; cell.alignment = align_right; cell.border = border_thin
    
    current_row += 2; ws[f'H{current_row}'] = "ภาษีขายสุทธิ:"; ws[f'I{current_row}'] = tsv
    ws[f'H{current_row+1}'] = "หัก ภาษีซื้อ:"; ws[f'I{current_row+1}'] = tbv
    ws[f'H{current_row+2}'] = "ภาษีที่ต้องชำระ:"; net_vat = tsv - tbv
    cell = ws[f'I{current_row+2}']; cell.value = net_vat; cell.number_format = '#,##0.00'; cell.font = font_bold
    if net_vat < 0: cell.font = Font(bold=True, color="FF0000")

    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Combined_VAT_{report_basis}_{start_date}.xlsx"'
    wb.save(response)
    return response
