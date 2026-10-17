"""Download a plain table as Excel or PDF (staff portal and list pages)."""
from datetime import date, datetime
from decimal import Decimal

import openpyxl
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


def _pdf_cell(value):
    if value is None:
        return ''
    if isinstance(value, Decimal):
        return f'{value:,.2f}'
    if isinstance(value, datetime):
        return timezone.localtime(value).strftime('%d/%m/%Y %H:%M') if timezone.is_aware(value) else value.strftime('%d/%m/%Y %H:%M')
    if isinstance(value, date):
        return value.strftime('%d/%m/%Y')
    return str(value)


def export_xlsx(filename, title, headers, rows):
    """headers: list of (label, align) where align is 'l', 'c' or 'r'."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Data'
    ws.append([title])
    ws['A1'].font = Font(bold=True, size=13)
    ws.append([f"พิมพ์เมื่อ {timezone.localtime().strftime('%d/%m/%Y %H:%M')}"])
    ws.append([])
    ws.append([label for label, _ in headers])
    for cell in ws[4]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill('solid', fgColor='DDE6F3')
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    for row in rows:
        out = []
        for v in row:
            if isinstance(v, datetime) and timezone.is_aware(v):
                v = timezone.localtime(v).replace(tzinfo=None)
            out.append(v)
        ws.append(out)
    widths = [len(label) + 4 for label, _ in headers]
    for row in rows:
        for i, v in enumerate(row):
            widths[i] = min(max(widths[i], len(_pdf_cell(v)) + 2), 60)
    for i, (_, align) in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(i)].width = widths[i - 1]
        for (cell,) in ws.iter_rows(min_row=5, min_col=i, max_col=i):
            if isinstance(cell.value, Decimal):
                cell.number_format = '#,##0.00'
            elif isinstance(cell.value, datetime):
                cell.number_format = 'dd/mm/yyyy hh:mm'
            elif isinstance(cell.value, date):
                cell.number_format = 'dd/mm/yyyy'
            elif align == 'l':
                cell.number_format = '@'
    ws.freeze_panes = 'A5'
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="{filename}.xlsx"'
    wb.save(response)
    return response


def export_pdf(request, filename, title, headers, rows, subtitle=''):
    import weasyprint
    html = render_to_string('pdf/table_export.html', {
        'title': title, 'subtitle': subtitle,
        'printed': timezone.localtime().strftime('%d/%m/%Y %H:%M'),
        'headers': headers,
        'rows': [[(_pdf_cell(v), headers[i][1]) for i, v in enumerate(row)] for row in rows],
    })
    pdf = weasyprint.HTML(string=html, base_url=request.build_absolute_uri('/')).write_pdf()
    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="{filename}.pdf"'
    return response


def export_table(request, fmt, filename, title, headers, rows, subtitle=''):
    if fmt == 'pdf':
        return export_pdf(request, filename, title, headers, rows, subtitle)
    return export_xlsx(filename, title, headers, rows)
