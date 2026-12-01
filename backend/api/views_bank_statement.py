"""Bank statements: upload PDFs, browse rows with notes, accounts, PDF/Excel reports (ticket #24)."""
import calendar
from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Max, Min, Q, Sum
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from .models import BankAccount, BankStatementFile, BankTransaction, Company
from .utils_bank_statement import (
    BANK_NAMES, StatementError, balance_gaps, document_candidates, encrypt_password, expand_uploads,
    import_notes, import_statement, opening_balance, ordered,
)
from .utils_table_export import export_xlsx

PAGE_SIZE = 200
THAI_MONTHS = ['', 'มกราคม', 'กุมภาพันธ์', 'มีนาคม', 'เมษายน', 'พฤษภาคม', 'มิถุนายน',
               'กรกฎาคม', 'สิงหาคม', 'กันยายน', 'ตุลาคม', 'พฤศจิกายน', 'ธันวาคม']


def thai_date(d):
    return f'{d.day:02d}/{d.month:02d}/{d.year + 543}' if d else ''


def _filters(request):
    g = request.GET
    return {k: g.get(k, '').strip() for k in ('account', 'company', 'date_from', 'date_to', 'type', 'q', 'noted')}


def _filtered(f):
    qs = BankTransaction.objects.select_related('account')
    if f['account'].isdigit():
        qs = qs.filter(account_id=f['account'])
    if f['company'].isdigit():
        qs = qs.filter(account__company_id=f['company'])
    if parse_date(f['date_from'] or ''):
        qs = qs.filter(date__gte=f['date_from'])
    if parse_date(f['date_to'] or ''):
        qs = qs.filter(date__lte=f['date_to'])
    if f['type'] == 'IN':
        qs = qs.filter(deposit__isnull=False)
    elif f['type'] == 'OUT':
        qs = qs.filter(withdrawal__isnull=False)
    if f['noted'] == '1':
        qs = qs.exclude(note='')
    elif f['noted'] == '0':
        qs = qs.filter(note='')
    if f['q']:
        q = f['q']
        cond = Q(description__icontains=q) | Q(code__icontains=q) | Q(channel__icontains=q) | Q(note__icontains=q)
        num = q.replace(',', '')
        try:
            val = Decimal(num)
            cond |= Q(withdrawal=val) | Q(deposit=val) | Q(balance=val)
        except ArithmeticError:
            pass
        qs = qs.filter(cond)
    return ordered(qs)


def _period_text(f, rows):
    start, end = parse_date(f['date_from'] or ''), parse_date(f['date_to'] or '')
    if start and end and start.day == 1 and start.year == end.year and start.month == end.month \
            and end.day == calendar.monthrange(end.year, end.month)[1]:
        return f'ประจำเดือน {THAI_MONTHS[start.month]} / {start.year + 543}'
    start = start or (rows[0].date if rows else None)
    end = end or (rows[-1].date if rows else None)
    return f'ตั้งแต่วันที่ {thai_date(start)} ถึงวันที่ {thai_date(end)}' if start else ''


@login_required
def bank_statement_list(request):
    f = _filters(request)
    qs = _filtered(f)
    account = BankAccount.objects.filter(pk=f['account']).first() if f['account'].isdigit() else None

    export = request.GET.get('export')
    if export in ('xlsx', 'pdf'):
        return _export(request, export, f, qs, account)

    totals = qs.aggregate(n=Count('id'), dep=Sum('deposit'), wd=Sum('withdrawal'))
    page = Paginator(qs, PAGE_SIZE).get_page(request.GET.get('page'))
    bf = None
    if account and page.number == 1:
        start = parse_date(f['date_from'] or '') or (page.object_list[0].date if page.object_list else None)
        bf = opening_balance(account, start) if start else None
    params = request.GET.copy()
    params.pop('page', None)
    params.pop('export', None)
    return render(request, 'bank_statement/list.html', {
        'f': f, 'page': page, 'totals': totals, 'account': account, 'bf': bf,
        'accounts': BankAccount.objects.filter(is_active=True), 'companies': Company.objects.all(),
        'params': params.urlencode(), 'results': request.session.pop('bank_upload_results', None),
    })


@login_required
@require_POST
def bank_statement_upload(request):
    files = request.FILES.getlist('files')
    if not files:
        messages.error(request, 'กรุณาเลือกไฟล์ PDF หรือ ZIP')
        return redirect('bank_statement_list')
    account = BankAccount.objects.filter(pk=request.POST.get('account') or 0).first()
    password = request.POST.get('password', '').strip()
    results = []
    for name, data, note in expand_uploads(files):
        if data is None:
            results.append({'name': name, 'ok': False, 'error': note})
            continue
        r = import_statement(name, data, request.user, account=account, password=password)
        acc = r.get('account')
        period = r.get('period') or (None, None)
        results.append({
            'name': note or name, 'ok': r['ok'], 'error': r.get('error', ''), 'already': r.get('already', False),
            'created': r.get('created', False), 'account': str(acc) if acc else '', 'account_id': acc.pk if acc else None,
            'rows': r['rows'], 'new': r['new'], 'dup': r['dup'], 'warnings': r.get('warnings', []),
            'notes': r.get('notes', 0),
            'period': f'{thai_date(period[0])} - {thai_date(period[1])}' if period[0] else '',
        })
    request.session['bank_upload_results'] = results
    added = sum(r['new'] for r in results if r['ok'])
    failed = sum(1 for r in results if not r['ok'])
    messages.success(request, f'อ่าน {len(results)} ไฟล์ เพิ่มรายการใหม่ {added:,} รายการ'
                              + (f' (มี {failed} ไฟล์ที่อ่านไม่ได้)' if failed else ''))
    return redirect('bank_statement_list')


@login_required
@require_POST
def bank_statement_note(request, pk):
    tx = get_object_or_404(BankTransaction, pk=pk)
    tx.note = request.POST.get('note', '').strip()[:500]
    tx.note_updated_by, tx.note_updated_at = request.user, timezone.now()
    tx.save(update_fields=['note', 'note_updated_by', 'note_updated_at'])
    return JsonResponse({'ok': True, 'note': tx.note})


@login_required
@require_POST
def bank_notes_import(request):
    """Notes from the old Google Sheet (xlsx download of the master sheet)."""
    f = request.FILES.get('notes_file')
    if not f:
        messages.error(request, 'กรุณาเลือกไฟล์ Excel ของหมายเหตุ')
        return redirect('bank_statement_list')
    try:
        st = import_notes(f.read(), overwrite=request.POST.get('overwrite') == 'on')
    except StatementError as e:
        messages.error(request, str(e))
        return redirect('bank_statement_list')
    messages.success(request, f"หมายเหตุในไฟล์ {st['notes']:,} รายการ: ใส่ให้แล้ว {st['applied']:,} รายการ"
                              + (f", คงหมายเหตุเดิมไว้ {st['kept']:,} รายการ" if st['kept'] else '')
                              + (f", รอ statement ที่ยังไม่ได้อัปโหลด {st['pending']:,} รายการ (จะใส่ให้เองเมื่ออัปโหลด)" if st['pending'] else ''))
    return redirect('bank_statement_list')


@login_required
def bank_statement_candidates(request, pk):
    """Documents whose total is close to this row's amount, for the note."""
    tx = get_object_or_404(BankTransaction.objects.select_related('account'), pk=pk)
    try:
        tol = Decimal(request.GET.get('tol', '5'))
    except ArithmeticError:
        tol = Decimal('5')
    tol = min(max(tol, Decimal('0')), Decimal('50'))
    rows = document_candidates(tx, tolerance_pct=tol)[:50]
    return JsonResponse({'amount': f'{(tx.withdrawal if tx.withdrawal is not None else tx.deposit):,.2f}', 'rows': [
        {**c, 'date': thai_date(c['date']), 'total': f"{c['total']:,.2f}", 'diff': f"{c['diff']:+,.2f}",
         'exact': c['diff'] == 0} for c in rows]})


def _export(request, fmt, f, qs, account):
    rows = list(qs)
    period = _period_text(f, rows)
    title_acc = account.name if account else 'ทุกบัญชี'
    bf = None
    if account and rows:
        bf = opening_balance(account, parse_date(f['date_from'] or '') or rows[0].date)
    dep = sum((r.deposit or 0 for r in rows), Decimal('0'))
    wd = sum((r.withdrawal or 0 for r in rows), Decimal('0'))
    stamp = f"{account.account_number if account else 'all'}_{f['date_from'] or 'start'}_{f['date_to'] or 'end'}"

    if fmt == 'pdf':
        if not account:
            messages.error(request, 'กรุณาเลือกบัญชีก่อนดาวน์โหลด PDF')
            return redirect(f"{request.path}?{request.GET.urlencode().replace('export=pdf', '')}")
        import weasyprint
        html = render_to_string('pdf/bank_statement.html', {
            'account': account, 'bank': BANK_NAMES.get(account.bank, account.bank), 'period': period,
            'rows': [{'r': r, 'date': thai_date(r.date)} for r in rows], 'bf': bf,
            'dep': dep, 'wd': wd, 'end': rows[-1].balance if rows else bf, 'count': len(rows),
            'printed': timezone.localtime().strftime('%d/%m/%Y %H:%M'),
        })
        pdf = weasyprint.HTML(string=html, base_url=request.build_absolute_uri('/')).write_pdf()
        from django.http import HttpResponse
        resp = HttpResponse(pdf, content_type='application/pdf')
        resp['Content-Disposition'] = f'attachment; filename="Statement_{stamp}.pdf"'
        return resp

    headers = [('บัญชี', 'l'), ('วันที่', 'c'), ('เวลา', 'c'), ('รายการ', 'l'), ('ช่องทาง', 'l'), ('เลขที่เช็ค', 'l'),
               ('ยอดเงินออก', 'r'), ('ยอดเงินเข้า', 'r'), ('คงเหลือ', 'r'), ('คำอธิบาย', 'l'), ('หมายเหตุ', 'l')]
    out = []
    if bf is not None:
        out.append([account.name, None, '', 'ยอดยกมา', '', '', None, None, bf, '', ''])
    for r in rows:
        out.append([r.account.name, r.date, r.time.strftime('%H:%M') if r.time else '', r.code, r.channel, r.cheque_no,
                    r.withdrawal, r.deposit, r.balance, r.description, r.note])
    out.append(['รวม', None, '', f'{len(rows)} รายการ', '', '', wd, dep, None, '', ''])
    return export_xlsx(f'Statement_{stamp}', f'รายการเดินบัญชี {title_acc} {period}', headers, out)


# ─── Accounts ────────────────────────────────────────────────────────────────

@login_required
def bank_account_list(request):
    accounts = BankAccount.objects.select_related('company').annotate(
        n=Count('transactions'), first=Min('transactions__date'), last=Max('transactions__date'),
        files_n=Count('files', distinct=True))
    data = []
    for a in accounts:
        last_tx = ordered(a.transactions.all()).last()
        data.append({'a': a, 'balance': last_tx.balance if last_tx else None, 'gaps': balance_gaps(a)})
    return render(request, 'bank_statement/accounts.html', {
        'rows': data, 'companies': Company.objects.all(), 'bank_choices': BankAccount.BANK_CHOICES,
    })


@login_required
@require_POST
def bank_account_save(request, pk=None):
    acc = get_object_or_404(BankAccount, pk=pk) if pk else BankAccount()
    p = request.POST
    number = ''.join(ch for ch in p.get('account_number', '') if ch.isdigit())
    if not pk:
        if not number or BankAccount.objects.filter(account_number=number).exists():
            messages.error(request, 'เลขที่บัญชีว่าง หรือมีอยู่แล้ว')
            return redirect('bank_account_list')
        acc.account_number = number
    if p.get('bank') in dict(BankAccount.BANK_CHOICES):
        acc.bank = p['bank']
    acc.name = p.get('name', '').strip()[:120] or acc.name or number
    acc.owner_name = p.get('owner_name', '').strip()[:200]
    acc.company = Company.objects.filter(pk=p.get('company') or 0).first()
    acc.is_active = p.get('is_active') == 'on'
    if p.get('clear_password') == 'on':
        acc.pdf_password = ''
    elif p.get('password', '').strip():
        acc.pdf_password = encrypt_password(p['password'].strip())
    acc.save()
    messages.success(request, f'บันทึกบัญชี {acc.name} แล้ว')
    return redirect('bank_account_list')


@login_required
def bank_account_files(request, pk):
    acc = get_object_or_404(BankAccount, pk=pk)
    return render(request, 'bank_statement/files.html', {
        'a': acc, 'files': acc.files.select_related('uploaded_by'), 'gaps': balance_gaps(acc),
    })


@login_required
def bank_file_download(request, pk):
    sf = get_object_or_404(BankStatementFile, pk=pk)
    if not sf.file:
        raise Http404
    return FileResponse(sf.file.open('rb'), as_attachment=True, filename=sf.original_name)


@login_required
@require_POST
def bank_file_delete(request, pk):
    sf = get_object_or_404(BankStatementFile, pk=pk)
    acc = sf.account
    n = sf.transactions.count()
    sf.transactions.all().delete()
    if sf.file:
        sf.file.delete(save=False)
    sf.delete()
    messages.success(request, f'ลบไฟล์ {sf.original_name} และ {n} รายการจากไฟล์นี้แล้ว')
    return redirect('bank_account_files', pk=acc.pk)
