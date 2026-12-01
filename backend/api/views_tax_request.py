"""Customer tax invoice requests: public form, admin-staff portal and accounting list."""
import json
from datetime import timedelta
from functools import lru_cache, wraps
from pathlib import Path

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .forms import TaxInvoiceRequestForm
from .models import Invoice, SellingChannel, TaxInvoiceRequest
from .utils_table_export import export_table
from .utils_tax_request import is_admin_staff, match_request, rematch_open_requests

SUBMITS_PER_HOUR = 10

# Two views of the same requests: the staff portal and the accounting app
PORTALS = {
    # Staff portal is read-only: no rematch, status or note changes
    'staff': {'base': 'staff/base.html', 'list': 'staff_tax_request_list', 'detail': 'staff_tax_request_detail',
              'rematch': None},
    'acc': {'base': 'base.html', 'list': 'tax_request_list', 'detail': 'tax_request_detail',
            'rematch': 'tax_request_rematch'},
}


def _client_ip(request):
    # nginx sets X-Real-IP; the client cannot override it
    return request.META.get('HTTP_X_REAL_IP') or request.META.get('REMOTE_ADDR')


# ─── Public form (no login) ──────────────────────────────────────────────────

def tax_request_public(request):
    """Fill → preview → confirm. 'edit' from the preview returns the filled form."""
    if request.method != 'POST':
        return render(request, 'tax_request/public_form.html', {
            'form': TaxInvoiceRequestForm(), 'done': request.GET.get('done') == '1',
        })

    action = request.POST.get('action', 'preview')
    form = TaxInvoiceRequestForm(request.POST)
    if action == 'edit' or not form.is_valid():
        return render(request, 'tax_request/public_form.html', {'form': form})
    if action != 'confirm':
        return render(request, 'tax_request/public_preview.html', {'form': form, 'req': form.save(commit=False)})

    ip = _client_ip(request)
    recent = TaxInvoiceRequest.objects.filter(
        submitted_ip=ip, created_at__gte=timezone.now() - timedelta(hours=1)).count()
    if ip and recent >= SUBMITS_PER_HOUR:
        form.add_error(None, 'ส่งคำขอบ่อยเกินไป กรุณาลองใหม่ภายหลัง')
        return render(request, 'tax_request/public_form.html', {'form': form})

    _save_request(form, ip)
    return redirect(f"{request.path}?done=1")


@lru_cache(maxsize=1)
def _postcodes():
    # {"10110": [[subdistrict, district, province], ...]}, from jquery.Thailand.js raw_database
    with open(Path(__file__).parent / 'data' / 'thai_postcodes.json', encoding='utf-8') as fh:
        return json.load(fh)


def tax_request_postcode(request):
    """Address autofill for the public form: places that use this postcode."""
    code = request.GET.get('code', '').strip()
    rows = _postcodes().get(code, []) if len(code) == 5 and code.isdigit() else []
    return JsonResponse({'results': [{'subdistrict': s, 'district': d, 'province': p} for s, d, p in rows]})


def _save_request(form, ip):
    """Save, or update the open request for the same order so a resubmit fixes the details."""
    order_id = form.cleaned_data['order_id']
    existing = TaxInvoiceRequest.objects.filter(
        order_id=order_id, status__in=TaxInvoiceRequest.OPEN_STATUSES).first()
    with transaction.atomic():
        if existing:
            old_tax_id, old_branch = existing.tax_id, existing.branch_number
            req = TaxInvoiceRequestForm(form.data, instance=existing)
            req.is_valid()
            req = req.save(commit=False)
            stamp = timezone.localtime().strftime('%d/%m/%Y %H:%M')
            req.staff_note = (req.staff_note + '\n' if req.staff_note else '') + f'ลูกค้าส่งข้อมูลใหม่ {stamp}'
            req.save()
            # The customer we put on the order came from the old details: put the new one on
            Invoice.objects.filter(
                tax_requests=req, vendor__tax_id=old_tax_id, vendor__branch_number=old_branch,
            ).update(vendor=None)
        else:
            req = form.save(commit=False)
            req.submitted_ip = ip
            req.save()
        match_request(req)
    return req


# ─── Lists for staff portal and accounting ───────────────────────────────────

STAFF_LOGIN_URL = '/staff/login/'


def staff_portal_required(view):
    """Logged in; admin staff and accounting users may both use the portal."""
    @wraps(view)
    @login_required(login_url=STAFF_LOGIN_URL)
    def wrapped(request, *args, **kwargs):
        return view(request, *args, **kwargs)
    return wrapped


def accounting_required(view):
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if is_admin_staff(request.user):
            return HttpResponseForbidden()
        return view(request, *args, **kwargs)
    return wrapped


def _list(request, portal):
    qs = TaxInvoiceRequest.objects.select_related('channel').prefetch_related('invoices')
    q = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')
    channel = request.GET.get('channel', '')
    date_from = request.GET.get('date_from', '')
    date_to = request.GET.get('date_to', '')
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(order_id__icontains=q) | Q(tax_id__icontains=q)
                       | Q(phone__icontains=q) | Q(email__icontains=q))
    if status:
        qs = qs.filter(status=status)
    if channel:
        qs = qs.filter(channel_id=channel)
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)
    fmt = request.GET.get('export')
    if fmt in ('xlsx', 'pdf'):
        return _export(request, qs, fmt)
    counts = dict(TaxInvoiceRequest.objects.values_list('status').annotate(n=Count('id')))
    return render(request, 'tax_request/list.html', {
        'base_template': PORTALS[portal]['base'], 'urls': PORTALS[portal], 'portal': portal,
        'requests': qs[:500], 'export_params': request.GET.urlencode(), 'status_choices': TaxInvoiceRequest.STATUS_CHOICES,
        'status_counts': [(k, label, counts.get(k, 0)) for k, label in TaxInvoiceRequest.STATUS_CHOICES],
        'channels': SellingChannel.objects.all(),
        'f': {'q': q, 'status': status, 'channel': channel, 'date_from': date_from, 'date_to': date_to},
    })


def _export(request, qs, fmt):
    headers = [('วันที่ส่ง', 'c'), ('หมายเลขออเดอร์', 'l'), ('ช่องทาง', 'l'), ('ประเภท', 'c'), ('ชื่อ / นามบริษัท', 'l'),
               ('เลขผู้เสียภาษี', 'l'), ('สาขา', 'c'), ('เบอร์โทร', 'l'), ('E-mail', 'l'), ('ที่อยู่', 'l'),
               ('เอกสารที่ Match', 'l'), ('สถานะ', 'c'), ('หมายเหตุ', 'l')]
    rows = [[r.created_at, r.order_id, r.channel.name, r.get_customer_type_display(), r.name, r.tax_id,
             r.branch_label, r.phone, r.email, r.full_address,
             ', '.join(i.invoice_number for i in r.invoices.all()), r.get_status_display(), r.staff_note]
            for r in qs]
    return export_table(request, fmt, 'Tax_Invoice_Requests', 'คำขอใบกำกับภาษีจากลูกค้า', headers, rows)


def _detail(request, pk, portal):
    req = get_object_or_404(TaxInvoiceRequest.objects.select_related('channel', 'updated_by'), pk=pk)
    if request.method == 'POST' and portal == 'staff':
        return HttpResponseForbidden()
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'rematch':
            n = match_request(req)
            messages.info(request, f'พบเอกสาร {n} รายการ' if n else 'ยังไม่พบออเดอร์นี้ในระบบ')
        else:
            new_status = request.POST.get('status', req.status)
            if new_status in dict(TaxInvoiceRequest.STATUS_CHOICES):
                req.status = new_status
            req.staff_note = request.POST.get('staff_note', req.staff_note).strip()
            req.updated_by = request.user
            req.save()
            messages.success(request, 'บันทึกแล้ว')
        return redirect(PORTALS[portal]['detail'], pk=req.pk)
    return render(request, 'tax_request/detail.html', {
        'base_template': PORTALS[portal]['base'], 'urls': PORTALS[portal], 'portal': portal,
        'req': req, 'invoices': req.invoices.select_related('company', 'vendor'),
        'status_choices': TaxInvoiceRequest.STATUS_CHOICES,
    })


def _rematch(request, portal):
    n = rematch_open_requests()
    messages.info(request, f'Match ได้เพิ่ม {n} คำขอ' if n else 'ไม่มีคำขอที่ Match ได้เพิ่ม')
    return redirect(PORTALS[portal]['list'])


def staff_login(request):
    """The staff portal's own login page; lands on the staff homepage."""
    next_url = request.POST.get('next') or request.GET.get('next') or ''
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = ''
    if request.user.is_authenticated and request.method != 'POST':
        return redirect(next_url or 'staff_home')
    error = ''
    if request.method == 'POST':
        user = authenticate(request, username=request.POST.get('username', ''),
                            password=request.POST.get('password', ''))
        if user is not None:
            login(request, user)
            return redirect(next_url or 'staff_home')
        error = 'Username หรือ Password ไม่ถูกต้อง'
    return render(request, 'staff/login.html', {'error': error, 'next': next_url,
                                                'username': request.POST.get('username', '')})


def staff_logout(request):
    logout(request)
    return redirect('staff_login')


@staff_portal_required
def staff_home(request):
    return render(request, 'staff/home.html', {
        'tax_new': TaxInvoiceRequest.objects.filter(status__in=TaxInvoiceRequest.OPEN_STATUSES).count(),
    })


@staff_portal_required
def staff_tax_request_list(request):
    return _list(request, 'staff')


@staff_portal_required
def staff_tax_request_detail(request, pk):
    return _detail(request, pk, 'staff')


@staff_portal_required
def staff_tax_request_invoice_pdf(request, pk, invoice_pk):
    """Tax invoice PDF of a document matched to this request. Viewing does not mark it printed."""
    from .views import invoice_pdf_response
    req = get_object_or_404(TaxInvoiceRequest, pk=pk)
    invoice = get_object_or_404(req.invoices.select_related('company', 'vendor', 'source'), pk=invoice_pk)
    return invoice_pdf_response(request, invoice, mark_printed=False)


@accounting_required
def tax_request_list(request):
    return _list(request, 'acc')


@accounting_required
def tax_request_detail(request, pk):
    return _detail(request, pk, 'acc')


@require_POST
@accounting_required
def tax_request_rematch(request):
    return _rematch(request, 'acc')
