# Django core
import json
import os

from django import forms
from django.forms import inlineformset_factory
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.files.storage import FileSystemStorage
from django.db import transaction
from django.db.models import Count, F, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string,get_template
from django.http import JsonResponse,HttpResponseRedirect
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

# Third-party
import weasyprint
from xhtml2pdf import pisa
from rest_framework import generics
from rest_framework.permissions import AllowAny, IsAuthenticated
from pybaht import bahttext
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from datetime import datetime
from decimal import Decimal
import threading

# Local apps – models
from .models import (
    Company,
    Invoice,
    InvoiceItem,
    Note,
    Product,
    ProductAlias,
    PurchaseItem,
    PurchaseOrder,
    PurchaseAttachment,
    PurchaseCreditNote,
    PurchaseCreditNoteItem,
    PurchaseCreditNoteAttachment,
    SalesCreditNote,
    SalesCreditNoteItem,
    Transaction,
    TransactionAttachment,
    Vendor,
    ImportLog,
    WithholdingTaxCert,
    BugReport,
    BugReportImage,
    BugReportAttachment,
)

# Local apps – forms
from .forms import (
    ImportFileForm,
    InvoiceForm,
    InvoiceItemFormSet,
    ProductForm,
    PurchaseItemForm,
    PurchaseItemFormSet,
    PurchaseOrderForm,
    PurchaseCreditNoteForm,
    SalesCreditNoteForm,
    ReportFilterForm,
    TransactionForm,
    VendorForm,
    CompanyForm,
)

# Local apps – serializers
from .serializers import NoteSerializer, UserSerializer

# Local apps – utilities
from .utils_import_core import universal_invoice_import
from .utils_pdf import link_callback, generate_wht_pdf_4_copies
from .utils_wht import generate_wht_xlsx
from .utils_processors import (
    process_lazada_orders,
    process_shopee_orders,
    process_tiktok_orders,
)
from .utils_reports import (
    generate_purchase_tax_report,
    generate_purchase_tax_pdf,
    generate_sales_tax_pdf,
    generate_sales_tax_report,
    generate_combined_tax_report,
    generate_combined_tax_pdf,
)
from .utils_stock_report import generate_stock_report, generate_stock_report_pdf
from .utils_expense_report import generate_expense_report, generate_expense_report_pdf
from .utils_tax_request import is_admin_staff
from .tasks import run_import_background, run_purchase_pdf_import
from .utils_llm import chat as llm_chat, help_ask as llm_help_ask, suggest_product_matches, LLMUnavailable
from .utils_dashboard import (
    resolve_date_range,
    get_kpi_summary,
    get_sales_trend,
    get_top_skus,
    get_purchase_vs_sales,
    get_stock_alerts,
)


def _apply_cancel_suffix(obj, fields):
    """Suffix specified fields with -Cancelled-DDMMYYHHMMSSffffff to free up unique keys."""
    now = timezone.localtime()
    suffix = f"-Cancelled-{now.strftime('%d%m%y%H%M%S')}{now.microsecond:06d}"
    for field_name in fields:
        val = getattr(obj, field_name, None)
        if val and '-Cancelled-' not in val:
            max_len = obj._meta.get_field(field_name).max_length or 255
            # Truncate original value first so suffix is never cut off
            setattr(obj, field_name, val[:max_len - len(suffix)] + suffix)


def _reverse_po_stock(po):
    """Cancel PO → subtract back the qty that was added when PO was created."""
    for item in po.purchase_items.select_for_update().order_by('id'):
        if item.remaining_quantity < item.quantity:
            raise Exception(
                f"ไม่สามารถยกเลิก: สินค้า '{item.product.name}' มีการขายไปแล้วบางส่วน "
                f"(เหลือ {item.remaining_quantity}/{item.quantity}). "
                f"กรุณายกเลิกใบขายที่ใช้ batch นี้ก่อน"
            )
        # Use .update() to bypass PurchaseItem.save() which triggers PO recalc cascade
        PurchaseItem.objects.filter(pk=item.pk).update(remaining_quantity=item.remaining_quantity - item.quantity)


def _restore_invoice_stock(invoice):
    """Cancel Invoice → add qty back to the source purchase batch."""
    for inv_item in invoice.invoice_items.select_related('purchase_item').order_by('id'):
        if inv_item.purchase_item_id:
            # Use .update() to bypass PurchaseItem.save() which triggers PO recalc cascade
            PurchaseItem.objects.select_for_update().filter(pk=inv_item.purchase_item_id).update(
                remaining_quantity=F('remaining_quantity') + inv_item.quantity
            )


def _apply_cancellation(obj, request, suffix_fields, stock_reverser):
    """Orchestrate cancellation: set audit fields → suffix keys → save → reverse stock."""
    obj.cancelled_at = timezone.now()
    obj.cancelled_by = request.user
    obj.cancel_reason = request.POST.get('cancel_reason', '')[:255]
    _apply_cancel_suffix(obj, suffix_fields)
    obj.save()
    stock_reverser(obj)




class NoteListCreateView(generics.ListCreateAPIView):
    queryset = Note.objects.all()
    serializer_class = NoteSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return self.queryset.filter(user=self.request.user)

    def perform_create(self, serializer):
        if serializer.is_valid():
            serializer.save(user=self.request.user)
        else:
            raise serializer.errors.ValidationError("Invalid data")

class NoteDeleteView(generics.DestroyAPIView):
    queryset = Note.objects.all()
    serializer_class = NoteSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return self.queryset.filter(user=self.request.user)

# Create your views here.
class CreateUserView(generics.CreateAPIView):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    permission_classes = [AllowAny]  # Allow anyone to create a user
    
def home(request):
    # Get all Posts
    # Render app template with context
    return render(request, 'base.html')

def help(request):
    return render(request, 'help.html')


@login_required
def help_ask_view(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    import json as _json
    try:
        body = _json.loads(request.body)
    except _json.JSONDecodeError:
        return JsonResponse({'error': 'invalid JSON'}, status=400)
    question = body.get('question', '').strip()
    if not question:
        return JsonResponse({'error': 'question required'}, status=400)
    try:
        result = llm_help_ask(question)
        return JsonResponse(result)
    except LLMUnavailable as e:
        from django.conf import settings as dj_settings
        resp = {'degraded': True, 'answer': 'ขออภัย ระบบ AI ไม่พร้อมใช้งานตอนนี้ กรุณาดูคำตอบในคู่มือด้านบนได้เลย'}
        if dj_settings.DEBUG:
            resp['debug_reason'] = str(e)
        return JsonResponse(resp)


# ─── Dashboard ──────────────────────────────────────────────────────────────

@login_required
def dashboard_view(request):
    companies = Company.objects.filter(is_active=True).order_by('name')
    return render(request, 'api/dashboard.html', {'companies': companies})


@login_required
def dashboard_kpi_summary(request):
    company_id = request.GET.get('company') or None
    period = request.GET.get('period', 'this_month')
    from_date_str = request.GET.get('from')
    to_date_str = request.GET.get('to')
    from_date_obj = None
    to_date_obj = None
    if from_date_str:
        try:
            from datetime import date
            from_date_obj = date.fromisoformat(from_date_str)
        except ValueError:
            pass
    if to_date_str:
        try:
            from datetime import date
            to_date_obj = date.fromisoformat(to_date_str)
        except ValueError:
            pass
    start, end = resolve_date_range(period, from_date_obj, to_date_obj)
    data = get_kpi_summary(company_id=company_id, from_date=start, to_date=end)
    return JsonResponse(data)


@login_required
def dashboard_sales_trend(request):
    company_id = request.GET.get('company') or None
    try:
        days = int(request.GET.get('days', 30))
    except ValueError:
        days = 30
    data = get_sales_trend(company_id=company_id, days=days)
    return JsonResponse(data, safe=False)


@login_required
def dashboard_top_skus(request):
    company_id = request.GET.get('company') or None
    period = request.GET.get('period', 'this_month')
    from_date_str = request.GET.get('from')
    to_date_str = request.GET.get('to')
    from_date_obj = to_date_obj = None
    if from_date_str:
        try:
            from datetime import date
            from_date_obj = date.fromisoformat(from_date_str)
        except ValueError:
            pass
    if to_date_str:
        try:
            from datetime import date
            to_date_obj = date.fromisoformat(to_date_str)
        except ValueError:
            pass
    start, end = resolve_date_range(period, from_date_obj, to_date_obj)
    try:
        limit = int(request.GET.get('limit', 10))
    except ValueError:
        limit = 10
    data = get_top_skus(company_id=company_id, from_date=start, to_date=end, limit=limit)
    return JsonResponse(data, safe=False)


@login_required
def dashboard_purchase_vs_sales(request):
    company_id = request.GET.get('company') or None
    try:
        months = int(request.GET.get('months', 6))
    except ValueError:
        months = 6
    data = get_purchase_vs_sales(company_id=company_id, months=months)
    return JsonResponse(data, safe=False)


@login_required
def dashboard_stock_alerts(request):
    company_id = request.GET.get('company') or None
    try:
        threshold = int(request.GET.get('threshold', 5))
    except ValueError:
        threshold = 5
    data = get_stock_alerts(company_id=company_id, threshold=threshold)
    return JsonResponse(data, safe=False)


# ─── Bug / Feature Request ───────────────────────────────────────────────────

@login_required
def bug_report_chat(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    import json as _json
    try:
        body = _json.loads(request.body)
    except _json.JSONDecodeError:
        return JsonResponse({'degraded': True})
    history = body.get('history', [])
    message = body.get('message', '').strip()
    if not message:
        return JsonResponse({'degraded': True})
    try:
        result = llm_chat(history, message)
        return JsonResponse(result)
    except LLMUnavailable as e:
        from django.conf import settings as dj_settings
        resp = {'degraded': True}
        if dj_settings.DEBUG:
            resp['debug_reason'] = str(e)
        return JsonResponse(resp)


@login_required
def bug_report_upload_image(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    image_file = request.FILES.get('image')
    if not image_file:
        return JsonResponse({'error': 'no image'}, status=400)
    _purge_stale_bug_report_uploads()
    img = BugReportImage.objects.create(
        image=image_file,
        session_key=_ensure_session_key(request),
    )
    return JsonResponse({'id': img.pk, 'url': img.image.url})


def _ensure_session_key(request):
    """Session key used to scope draft uploads to one browser session; never empty."""
    if not request.session.session_key:
        request.session.create()
    return request.session.session_key


def _purge_stale_bug_report_uploads(max_age_hours=24):
    """Drop never-submitted uploads (rows and files via post_delete)."""
    from datetime import timedelta
    cutoff = timezone.now() - timedelta(hours=max_age_hours)
    BugReportImage.objects.filter(bug_report__isnull=True, uploaded_at__lt=cutoff).delete()
    BugReportAttachment.objects.filter(bug_report__isnull=True, uploaded_at__lt=cutoff).delete()


def _int_ids(value):
    """Coerce a JSON value to a list of ints; anything else is dropped."""
    if not isinstance(value, list):
        return []
    return [i for i in value if isinstance(i, int) and not isinstance(i, bool)]


@login_required
def bug_report_upload_file(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    f = request.FILES.get('file')
    if not f:
        return JsonResponse({'error': 'ไม่พบไฟล์'}, status=400)
    ext = os.path.splitext(f.name)[1].lower()
    if ext not in BugReportAttachment.ALLOWED_EXTENSIONS:
        allowed = ', '.join(BugReportAttachment.ALLOWED_EXTENSIONS)
        return JsonResponse({'error': f'ไม่รองรับไฟล์ {ext or "นี้"} (รองรับ: {allowed})'}, status=400)
    if f.size > BugReportAttachment.MAX_SIZE:
        return JsonResponse({'error': 'ไฟล์ใหญ่เกิน 20 MB'}, status=400)
    _purge_stale_bug_report_uploads()
    att = BugReportAttachment.objects.create(
        file=f,
        original_name=os.path.basename(f.name)[:255],
        size=f.size,
        session_key=_ensure_session_key(request),
    )
    return JsonResponse({'id': att.pk, 'name': att.original_name, 'size': att.size})


@login_required
def bug_report_attachment_download(request, pk):
    from django.http import FileResponse
    att = get_object_or_404(BugReportAttachment, pk=pk, bug_report__isnull=False)
    report = att.bug_report
    if not (request.user.is_staff or report.created_by_id == request.user.id):
        return JsonResponse({'error': 'forbidden'}, status=403)
    try:
        fh = att.file.open('rb')
    except FileNotFoundError:
        return JsonResponse({'error': 'file missing'}, status=404)
    return FileResponse(fh, as_attachment=True, filename=att.original_name)


@login_required
def bug_report_attachment_discard(request, pk):
    """Remove a draft (not yet submitted) attachment uploaded in this session."""
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    att = get_object_or_404(
        BugReportAttachment, pk=pk, bug_report__isnull=True,
        session_key=request.session.session_key or '-',
    )
    att.delete()
    return JsonResponse({'ok': True})


@login_required
def bug_report_submit(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    import json as _json
    try:
        body = _json.loads(request.body)
    except _json.JSONDecodeError:
        return JsonResponse({'error': 'invalid JSON'}, status=400)

    title = body.get('title', '').strip()
    summary = body.get('summary', '').strip()
    report_type = body.get('type', 'BUG')
    conversation = body.get('conversation', [])
    is_degraded = body.get('degraded', False)
    image_ids = _int_ids(body.get('image_ids', []))
    attachment_ids = _int_ids(body.get('attachment_ids', []))

    if not title or not summary:
        return JsonResponse({'error': 'title and summary required'}, status=400)

    report = BugReport.objects.create(
        title=title,
        summary=summary,
        report_type=report_type if report_type in ('BUG', 'FEATURE') else 'BUG',
        conversation=conversation,
        degraded=bool(is_degraded),
        created_by=request.user,
    )

    # Claim only this session's own draft uploads; delete the rest of this session's drafts
    session_key = request.session.session_key
    if session_key:
        for model, ids in ((BugReportImage, image_ids), (BugReportAttachment, attachment_ids)):
            drafts = model.objects.filter(session_key=session_key, bug_report__isnull=True)
            drafts.filter(pk__in=ids).update(bug_report=report, session_key='')
            drafts.delete()

    return JsonResponse({'id': report.pk, 'url': f'/bug-reports/{report.pk}/'})


@login_required
def bug_report_list(request):
    status_filter = request.GET.get('status', '')
    if request.user.is_staff:
        qs = BugReport.objects.all()
    else:
        qs = BugReport.objects.filter(created_by=request.user)
    if status_filter:
        qs = qs.filter(status=status_filter)
    return render(request, 'api/bug_reports/list.html', {
        'reports': qs,
        'status_filter': status_filter,
    })


@login_required
def bug_report_detail(request, pk):
    if request.user.is_staff:
        report = get_object_or_404(BugReport, pk=pk)
    else:
        report = get_object_or_404(BugReport, pk=pk, created_by=request.user)
    return render(request, 'api/bug_reports/detail.html', {
        'report': report,
        'status_choices': BugReport.STATUS_CHOICES,
    })


@login_required
def bug_report_update_status(request, pk):
    if not request.user.is_staff:
        return JsonResponse({'error': 'forbidden'}, status=403)
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    report = get_object_or_404(BugReport, pk=pk)
    new_status = request.POST.get('status')
    admin_notes = request.POST.get('admin_notes', '')
    if new_status in dict(BugReport.STATUS_CHOICES):
        report.status = new_status
    report.admin_notes = admin_notes
    if new_status == 'RESOLVED' and not report.resolved_at:
        from django.utils import timezone as tz
        report.resolved_at = tz.now()
    report.save()
    messages.success(request, 'อัปเดตสถานะเรียบร้อยแล้ว')
    return redirect('bug_report_detail', pk=pk)


def login_view(request):
    if request.method == 'POST':
        username = request.POST['username']
        password = request.POST['password']
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            next_url = request.POST.get('next') or request.GET.get('next')
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            if is_admin_staff(user):
                return redirect('staff_home')
            return redirect('dashboard')
        else:
            messages.error(request, 'Username หรือ Password ไม่ถูกต้อง')
    return render(request, 'login.html')

def logout_view(request):
    logout(request)
    return redirect('login')


# ─── Global Search ───────────────────────────────────────────────────────────

@login_required
def global_search_view(request):
    q = request.GET.get('q', '').strip()
    if len(q) < 2:
        return JsonResponse({
            'products': [], 'vendors': [], 'invoices': [], 'purchases': [], 'companies': []
        })

    def _fmt_products():
        qs = Product.objects.filter(
            Q(sku__icontains=q) | Q(name__icontains=q) | Q(category__icontains=q)
        ).order_by('-created_at')[:5]
        return [{'id': p.pk, 'label': f'{p.sku} — {p.name}', 'url': f'/products/edit/{p.pk}/'} for p in qs]

    def _fmt_vendors():
        qs = Vendor.objects.filter(
            Q(name__icontains=q) | Q(phone__icontains=q)
        ).order_by('-created_at')[:5]
        return [{'id': v.pk, 'label': v.name, 'url': f'/vendors/edit/{v.pk}/'} for v in qs]

    def _fmt_invoices():
        qs = Invoice.objects.filter(
            Q(invoice_number__icontains=q) | Q(recipient_name__icontains=q) | Q(vendor__name__icontains=q)
        ).order_by('-invoice_date')[:5]
        return [{'id': i.pk, 'label': f'{i.invoice_number} — {i.recipient_name or ""}', 'url': f'/invoices/edit/{i.pk}/'} for i in qs]

    def _fmt_purchases():
        qs = PurchaseOrder.objects.filter(
            Q(po_number__icontains=q) | Q(vendor__name__icontains=q)
        ).order_by('-order_date')[:5]
        return [{'id': p.pk, 'label': f'{p.po_number} — {p.vendor.name}', 'url': f'/purchases/edit/{p.pk}/'} for p in qs]

    def _fmt_companies():
        qs = Company.objects.filter(name__icontains=q).order_by('name')[:5]
        return [{'id': c.pk, 'label': c.name, 'url': f'/companies/{c.pk}/edit/'} for c in qs]

    return JsonResponse({
        'products': _fmt_products(),
        'vendors': _fmt_vendors(),
        'invoices': _fmt_invoices(),
        'purchases': _fmt_purchases(),
        'companies': _fmt_companies(),
    })

@login_required
def purchase_form(request):
    return render(request, 'purchase_form.html')

@login_required
def invoice_form(request):
    """Render the invoice form page."""
    return render(request, 'invoice_form.html')

@login_required
def transaction_form(request):
    return render(request, 'transaction_form.html')

@login_required
def vendor_list(request):
    # 1. Handle Form Submission (POST)
    if request.method == 'POST':
        form = VendorForm(request.POST)
        if form.is_valid():
            vendor = form.save(commit=False)
            
            # --- Logic: Select or Create Company ---
            company_name_input = form.cleaned_data.get('company_selection')
            
            if company_name_input:
                # 'get_or_create' tries to find a company with this name.
                # If not found, it creates a new one.
                company_obj, created = Company.objects.get_or_create(
                    name=company_name_input,
                    defaults={'is_active': True} # Default values for new company
                )
                vendor.company = company_obj
            
            vendor.save()
            return redirect('vendor_list')
    else:
        form = VendorForm()

    # 2. Get Data for Lists
    # We need all companies for the datalist dropdown
    all_companies = Company.objects.filter(is_active=True)
    
    # We need vendors for the table
    vendors = Vendor.objects.all().select_related('company').order_by('-created_at')

    # 3. Search & Filter Logic
    search_query = request.GET.get('q')
    if search_query:
        vendors = vendors.filter(
            Q(name__icontains=search_query) |
            Q(contact_person__icontains=search_query) |
            Q(phone__icontains=search_query) |
            Q(company__name__icontains=search_query) # Search by related company name too
        )

    status_filter = request.GET.get('status')
    if status_filter == 'active':
        vendors = vendors.filter(is_active=True)
    elif status_filter == 'inactive':
        vendors = vendors.filter(is_active=False)

    context = {
        'form': form,
        'vendors': vendors,
        'all_companies': all_companies, # Passed to template for <datalist>
        'search_query': search_query
    }
    return render(request, 'vendor_list.html', context)

@login_required
def vendor_view(request, pk=None):
    # 1. Determine Context (Create vs Edit)
    if pk:
        vendor_instance = get_object_or_404(Vendor, pk=pk)
        is_editing = True
    else:
        vendor_instance = None
        is_editing = False

    # 2. Handle Form Submission (POST)
    if request.method == 'POST':
        # Pass the instance if we are editing, otherwise None
        form = VendorForm(request.POST, instance=vendor_instance)
        
        if form.is_valid():
            vendor = form.save(commit=False)
            
            # Logic: Select or Create Company
            company_name_input = form.cleaned_data.get('company_selection')
            if company_name_input:
                company_obj, created = Company.objects.get_or_create(
                    name=company_name_input,
                    defaults={'is_active': True}
                )
                vendor.company = company_obj
            
            vendor.save()
            
            # Redirect to the main list (clears the form)
            return redirect('vendor_list')
    else:
        # Load form with instance (if editing) or blank (if creating)
        form = VendorForm(instance=vendor_instance)

    # 3. Get Data for Table & Search
    all_companies = Company.objects.filter(is_active=True)
    vendors = Vendor.objects.all().select_related('company').order_by('-created_at')

    search_query = request.GET.get('q')
    if search_query:
        vendors = vendors.filter(
            Q(name__icontains=search_query) |
            Q(contact_person__icontains=search_query) |
            Q(company__name__icontains=search_query)
        )
    
    # Status Filter
    status_filter = request.GET.get('status')
    if status_filter == 'active':
        vendors = vendors.filter(is_active=True)
    elif status_filter == 'inactive':
        vendors = vendors.filter(is_active=False)

    context = {
        'form': form,
        'vendors': vendors,
        'all_companies': all_companies,
        'search_query': search_query,
        'is_editing': is_editing, # Pass this flag to template
        'editing_vendor': vendor_instance # Pass the object being edited
    }
    return render(request, 'vendor_list.html', context)

@login_required
def product_view(request, pk=None):
    # ---------------------------------------------------------
    # 1. Determine Context (Create vs Edit)
    # ---------------------------------------------------------
    if pk:
        product_instance = get_object_or_404(Product, pk=pk)
        is_editing = True
    else:
        product_instance = None
        is_editing = False

    # ---------------------------------------------------------
    # 2. Handle Form Submission (POST)
    # ---------------------------------------------------------
    if request.method == 'POST':
        form = ProductForm(request.POST, instance=product_instance)
        if form.is_valid():
            form.save()
            return redirect('product_list')
    else:
        form = ProductForm(instance=product_instance)

    # ---------------------------------------------------------
    # 3. Get Data & Filter (GET)
    # ---------------------------------------------------------
    products = Product.objects.all().select_related('company').order_by('-created_at')
    
    # Search Logic
    search_query = request.GET.get('q')
    if search_query:
        products = products.filter(
            Q(name__icontains=search_query) | 
            Q(sku__icontains=search_query) |
            Q(category__icontains=search_query)
        )

    # Filter by Category (Optional extra filter)
    cat_filter = request.GET.get('category')
    if cat_filter:
        products = products.filter(category=cat_filter)

    # Filter by Status
    status_filter = request.GET.get('status')
    if status_filter == 'active':
        products = products.filter(is_active=True)
    elif status_filter == 'inactive':
        products = products.filter(is_active=False)

    # Get unique categories for the datalist suggestion
    # This combines the defaults from model + any new ones existing in DB
    existing_categories = Product.objects.values_list('category', flat=True).distinct()
    
    context = {
        'form': form,
        'products': products,
        'search_query': search_query,
        'existing_categories': set(existing_categories), # Use set to remove duplicates
        'is_editing': is_editing,
        'editing_product': product_instance
    }
    return render(request, 'product_list.html', context)

@login_required
def transaction_view(request, pk=None):
    # ---------------------------------------------------------
    # 1. Determine Context (Create vs Edit)
    # ---------------------------------------------------------
    if pk:
        transaction_instance = get_object_or_404(Transaction, pk=pk)
        is_editing = True
    else:
        transaction_instance = None
        is_editing = False

    # ---------------------------------------------------------
    # 2. Handle Form Submission (POST)
    # ---------------------------------------------------------
    if request.method == 'POST':
        form = TransactionForm(request.POST, instance=transaction_instance)
        if form.is_valid():
            transaction = form.save(commit=False)
            if not transaction.pk:
                transaction.created_by = request.user
            # The company picked in the form is kept (it used to be forced to the first company)
            transaction.save()
            for f in request.FILES.getlist('attachments'):
                TransactionAttachment.objects.create(transaction=transaction, file=f)
            messages.success(request, "บันทึกรายการเรียบร้อยแล้ว")
            return redirect('transaction_list')
    else:
        form = TransactionForm(instance=transaction_instance)

    # ---------------------------------------------------------
    # 3. Get Data & Filter (GET)
    # ---------------------------------------------------------
    transactions = Transaction.objects.all().order_by('-transaction_date', '-created_at')

    # --- A. Search (Number, Ref, Desc, Amount) ---
    search_query = request.GET.get('q')
    if search_query:
        transactions = transactions.filter(
            Q(transaction_number__icontains=search_query) | 
            Q(reference__icontains=search_query) |
            Q(description__icontains=search_query) |
            Q(amount__icontains=search_query) |
            Q(total_amount__icontains=search_query) |
            Q(tax_sequence_number__icontains=search_query)
        )

    # --- B. Dropdown Filters (Type & Category) ---
    type_filter = request.GET.get('type')
    if type_filter:
        transactions = transactions.filter(type=type_filter)

    cat_filter = request.GET.get('category')
    if cat_filter:
        transactions = transactions.filter(category=cat_filter)

    # --- C. Date Range Filter ---
    start_date = request.GET.get('start_date')
    end_date = request.GET.get('end_date')
    
    if start_date and end_date:
        transactions = transactions.filter(transaction_date__range=[start_date, end_date])
    elif start_date:
        transactions = transactions.filter(transaction_date__gte=start_date)
    elif end_date:
        transactions = transactions.filter(transaction_date__lte=end_date)

    # Pass choices to template for the filter dropdowns
    # (Using the model choices directly)
    type_choices = Transaction.TRANSACTION_TYPES
    category_choices = Transaction.CATEGORY_CHOICES

    attachments = transaction_instance.attachments.all() if transaction_instance else []

    context = {
        'form': form,
        'transactions': transactions,
        'search_query': search_query,
        'type_choices': type_choices,
        'category_choices': category_choices,
        'is_editing': is_editing,
        'editing_transaction': transaction_instance,
        'attachments': attachments,
    }
    return render(request, 'transaction_list.html', context)

@login_required
def transaction_attachment_delete(request, pk):
    attachment = get_object_or_404(TransactionAttachment, pk=pk)
    transaction_pk = attachment.transaction.pk
    attachment.file.delete(save=False)
    attachment.delete()
    return redirect('transaction_edit', pk=transaction_pk)

@login_required
def purchase_order_view(request, pk=None):
    # 1. Setup Context
    if pk:
        po_instance = get_object_or_404(PurchaseOrder, pk=pk)
        is_editing = True
    else:
        po_instance = None
        is_editing = False
    old_status = po_instance.status if is_editing else None

    # --- RULE 1: If CANCELLED -> Completely Locked (Read-Only) ---
    if is_editing and po_instance.status == 'CANCELLED': # 'Cancelled' in Thai
        # If user tries to POST (Save) to a cancelled order, block it
        if request.method == 'POST':
            messages.error(request, "Cannot edit a Cancelled order.")
            return redirect('purchase_edit', pk=pk) # Reload page

    # PDF-imported orders awaiting review: AI-read lines prefill the item rows
    pdf_lines = []
    if old_status == 'PENDING_REVIEW' and not po_instance.purchase_items.exists():
        pdf_lines = (po_instance.extracted_data or {}).get('items', [])
    pdf_hints = [line.get('description', '') for line in pdf_lines]

    # 2. Handle POST (Save Data)
    if request.method == 'POST':
        form = PurchaseOrderForm(request.POST, request.FILES, instance=po_instance)
        formset = PurchaseItemFormSet(request.POST, request.FILES, instance=po_instance)

        if form.is_valid() and formset.is_valid() and form.cleaned_data.get('status') == 'PENDING_REVIEW':
            # Pending orders hold no items/stock — they can only be confirmed or cancelled
            messages.error(request, "รายการนี้รอการตรวจสอบ: เลือกสินค้าให้ครบ แล้วเปลี่ยนสถานะเป็น 'ชำระเงินแล้ว' เพื่อยืนยัน")
        elif form.is_valid() and formset.is_valid():
            # --- RULE 2: If 'PAID' -> Allow ONLY 'CANCELLED' or Adding Attachments ---
            is_paid = is_editing and po_instance.status == 'PAID'
            new_status = form.cleaned_data.get('status')
            has_new_files = bool(request.FILES.getlist('attachments'))
            
            # If it's PAID and they changed something other than status to CANCELLED 
            # (Note: adding files is handled separately below)
            if is_paid and new_status != 'CANCELLED':
                # Check if any other data changed besides status? 
                # ModelForm.has_changed() checks all fields.
                # If they ONLY added files, we want to allow it.
                # But Django's form.save() will save everything.
                # To be safe, if it's PAID, we only allow saving if status is CANCELLED OR they are just adding files.
                # However, the user wants the record to update.
                pass 

            try:
                with transaction.atomic():
                    # A. Save Header
                    po = form.save(commit=False)
                    if not is_editing:
                        po.created_by = request.user

                    just_cancelled = is_editing and (new_status == 'CANCELLED' and old_status != 'CANCELLED')

                    if just_cancelled:
                        wht = getattr(po_instance, 'wht_cert', None)
                        if wht and wht.status == 'ISSUED':
                            raise Exception(
                                f"ไม่สามารถยกเลิก: มีใบหัก ณ ที่จ่ายสถานะ ISSUED ผูกอยู่ "
                                f"(เล่ม {wht.book_number} เลขที่ {wht.cert_number}). กรุณาจัดการ WHT ก่อน"
                            )
                        if po_instance.credit_notes.filter(status='ISSUED').exists():
                            raise Exception("ไม่สามารถยกเลิก: มีใบลดหนี้ผูกอยู่ กรุณายกเลิกใบลดหนี้ก่อน")
                        _apply_cancellation(po, request,
                                            suffix_fields=['po_number', 'tax_sequence_number'],
                                            stock_reverser=_reverse_po_stock)
                        messages.success(request, "ยกเลิกรายการซื้อเรียบร้อย — Stock ถูกลดกลับแล้ว")
                        return redirect('purchase_list')

                    po.save()

                    # B. Save Items
                    formset.instance = po
                    formset.save()

                    if old_status == 'PENDING_REVIEW':
                        saved = po.purchase_items.count()
                        if saved == 0:
                            raise Exception("กรุณาเลือกสินค้าอย่างน้อย 1 รายการก่อนยืนยัน")
                        expected = len(pdf_hints)
                        if saved < expected:
                            messages.warning(request, f"ยืนยันแล้ว {saved} จาก {expected} รายการใน PDF — รายการที่ไม่ได้เลือกสินค้าถูกข้าม")

                    # B2. Save Attachments (Always process if present)
                    files = request.FILES.getlist('attachments')
                    for f in files:
                        PurchaseAttachment.objects.create(purchase_order=po, file=f)
                    
                    # C. Recalculate Totals
                    po.calculate_totals()
                    
                    if files:
                        messages.success(request, f"เพิ่มไฟล์แนบ {len(files)} ไฟล์ และบันทึกข้อมูลเรียบร้อยแล้ว")
                    else:
                        messages.success(request, f"บันทึกข้อมูล '{po.po_number}' เรียบร้อยแล้ว")
                        
                    return redirect('purchase_list')
            except Exception as e:
                messages.error(request, f"เกิดข้อผิดพลาดในการบันทึก: {str(e)}")
        else:
            # Better error reporting
            for error in form.non_field_errors():
                messages.error(request, f"Form error: {error}")
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f"{field}: {error}")
            
            if not formset.is_valid():
                for error in formset.non_form_errors():
                    messages.error(request, f"Items error: {error}")
                for i, f in enumerate(formset.forms):
                    for field, errors in f.errors.items():
                        for error in errors:
                            messages.error(request, f"รายการที่ {i+1} - {field}: {error}")
    else:
        form = PurchaseOrderForm(instance=po_instance)
        if pdf_lines:
            ReviewFormSet = inlineformset_factory(
                PurchaseOrder, PurchaseItem, form=PurchaseItemForm, extra=len(pdf_lines), can_delete=True
            )
            formset = ReviewFormSet(instance=po_instance, initial=[
                {'quantity': line.get('quantity', 1), 'unit_cost': line.get('unit_price')} for line in pdf_lines
            ])
        else:
            formset = PurchaseItemFormSet(instance=po_instance)

    for item_form, hint in zip(formset.forms, pdf_hints):
        item_form.pdf_hint = hint

    # 3. List View Logic (If viewing list)
    orders = PurchaseOrder.objects.all().order_by('-order_date')
    if request.GET.get('show_cancelled') != '1':
        orders = orders.exclude(status='CANCELLED')
    
    # Simple Filters
    if request.GET.get('q'):
        q = request.GET.get('q')
        orders = orders.filter(Q(po_number__icontains=q) | Q(vendor__name__icontains=q))
    if request.GET.get('status') == 'PENDING_REVIEW':
        orders = orders.filter(status='PENDING_REVIEW')

    context = {
        'form': form,
        'formset': formset,
        'orders': orders,
        'is_editing': is_editing,
        'editing_po': po_instance,
        'attachments': po_instance.attachments.all() if po_instance else []
    }
    return render(request, 'purchase_form.html', context)

# --- Sales document chain (ใบเสนอราคา → ใบแจ้งหนี้ → ใบส่งของ → ใบเสร็จ) ---

def _sale_base(doc):
    """The document of the sale that carries the products; a deposit carries only money."""
    return doc.source if doc and doc.doc_type == 'DEPOSIT' else doc


def _deposit_used(deposit, exclude_invoice=None):
    """True when an active document already deducts this deposit."""
    qs = InvoiceItem.objects.filter(deposit_invoice=deposit).exclude(invoice__status='CANCELLED')
    if exclude_invoice is not None and exclude_invoice.pk:
        qs = qs.exclude(invoice=exclude_invoice)
    return qs.exists()


def _conversion_targets(doc):
    """Document types this one can be converted into."""
    if doc.status in Invoice.STOCK_RELEASED_STATUSES or doc.doc_type not in Invoice.CONVERTIBLE_DOC_TYPES:
        return []
    if doc.doc_type == 'DEPOSIT':
        return [] if _deposit_used(doc) else ['RECEIPT', 'ABBREVIATED']
    return [t for t, _ in Invoice.DOC_TYPE_CHOICES if t not in ('QUOTATION', doc.doc_type)]


def _conversion_initial(source, target_type):
    """(header initial, item rows) for a new document converted from `source`."""
    base = _sale_base(source) or source
    header = {
        'doc_type': target_type, 'company': base.company_id, 'vendor': base.vendor_id,
        'saleperson': base.saleperson, 'platform_name': base.platform_name,
        'tax_include': base.tax_include, 'tax_percent': base.tax_percent,
        'payment_terms': base.payment_terms, 'due_date': base.due_date, 'notes': base.notes,
    }
    if target_type == 'DEPOSIT':
        return header, [{'sku': 'DPS1', 'item_name': 'เงินมัดจำ', 'quantity': 1}]

    rows = []
    if base.doc_type != 'DEPOSIT':
        for it in base.invoice_items.filter(deposit_invoice__isnull=True).order_by('id'):
            rows.append({'product': it.product_id, 'purchase_item': it.purchase_item_id, 'sku': it.sku,
                         'item_name': it.item_name, 'quantity': it.quantity, 'unit_price': it.unit_price,
                         'note': it.note})
    if target_type in ('RECEIPT', 'ABBREVIATED'):
        deposits = [source] if source.doc_type == 'DEPOSIT' else []
        if base.doc_type != 'DEPOSIT':
            deposits += list(base.derived_docs.filter(doc_type='DEPOSIT').exclude(status='CANCELLED')
                             .exclude(pk=source.pk).order_by('invoice_date', 'id'))
        for dep in deposits:
            if _deposit_used(dep):
                continue
            # A VAT-exclusive bill deducts the deposit before VAT
            amount = dep.grand_total if base.tax_include else dep.grand_total - dep.tax_amount
            first = dep.invoice_items.order_by('id').first()
            rows.append({'sku': (first.sku if first and first.sku else 'DPS1'),
                         'item_name': f'หักเงินมัดจำ ตามใบ {dep.invoice_number}', 'quantity': 1,
                         'unit_price': -amount, 'deposit_invoice': dep.pk})
    return header, rows


def _take_over_stock(source):
    """The new document now holds the sale's stock: release it from the earlier one."""
    base = _sale_base(source)
    if base and base.doc_type in Invoice.CONVERTIBLE_DOC_TYPES and base.status not in Invoice.STOCK_RELEASED_STATUSES:
        _restore_invoice_stock(base)
        Invoice.objects.filter(pk=base.pk).update(status='CONVERTED')


def _check_deposit_lines(invoice, items):
    """Validate "หักเงินมัดจำ" lines and lines of a deposit document."""
    for item in items:
        if invoice.doc_type == 'DEPOSIT' and item.product_id:
            raise Exception("ใบรับเงินมัดจำใส่ได้เฉพาะรายการเงินมัดจำ (ไม่ต้องเลือกสินค้าในระบบ)")
        dep = item.deposit_invoice
        if not dep:
            continue
        if invoice.doc_type not in ('RECEIPT', 'ABBREVIATED'):
            raise Exception("หักเงินมัดจำได้เฉพาะในใบเสร็จรับเงิน / ใบกำกับภาษี")
        if dep.doc_type != 'DEPOSIT' or dep.status == 'CANCELLED' or dep.company_id != invoice.company_id:
            raise Exception(f"ใบมัดจำ {dep.invoice_number} ใช้หักไม่ได้")
        if _deposit_used(dep, exclude_invoice=invoice):
            raise Exception(f"ใบมัดจำ {dep.invoice_number} ถูกหักในเอกสารอื่นไปแล้ว")
        if item.product_id or item.unit_price >= 0 or item.quantity * -item.unit_price > dep.grand_total:
            raise Exception(f"ยอดหักมัดจำต้องติดลบ และไม่เกิน {dep.grand_total:,.2f} บาท (ใบ {dep.invoice_number})")


def _held_quantities(doc):
    """{batch id: units} this document has taken out of stock."""
    held = {}
    for batch_id, qty in doc.invoice_items.exclude(purchase_item=None).values_list('purchase_item_id', 'quantity'):
        held[batch_id] = held.get(batch_id, 0) + (qty or 0)
    return held


def _widen_batch_choices(formset, batch_ids, held_qty=None):
    """Let rows keep batches this sale already holds, even when they show 0 left, and (on a conversion)
    count the units the earlier document holds as available to the rows."""
    if not batch_ids:
        return
    qs = PurchaseItem.objects.filter(Q(remaining_quantity__gt=0) | Q(pk__in=batch_ids))
    for f in formset.forms:
        f.fields['purchase_item'].queryset = qs
        if held_qty:
            f.instance.stock_credit = held_qty


def _first_form_error(form, formset):
    """' — <field>: <message>' for the first validation error, so the user learns what to fix."""
    for label, errors in form.errors.items():
        name = form.fields[label].label if label in form.fields else label
        return f" — {name}: {errors[0]}"
    for i, errors in enumerate(formset.errors):
        for label, msgs in errors.items():
            name = 'รายการที่ %d' % (i + 1) + ('' if label == '__all__' else f' ({label})')
            return f" — {name}: {msgs[0]}"
    for msg in formset.non_form_errors():
        return f" — {msg}"
    return ''


@login_required
def invoice_view(request, pk=None):
    """
    Combined List + Create + Edit View.
    Handles complex Stock Logic (FIFO, Manual Batch, Restore on Edit).
    """
    # 1. Determine Mode (Create vs Edit)
    if pk:
        invoice_instance = get_object_or_404(Invoice, pk=pk)
        is_editing = True
    else:
        invoice_instance = None
        is_editing = False
    old_status = invoice_instance.status if is_editing else None

    # Converting an earlier document of the same sale (?from=<pk>&type=<doc type>)
    source = None
    target_type = None
    if not is_editing:
        source_id = request.POST.get('source_id') or request.GET.get('from')
        if source_id:
            source = get_object_or_404(Invoice, pk=source_id)
            target_type = request.POST.get('doc_type') or request.GET.get('type')
            if target_type not in _conversion_targets(source):
                messages.error(request, f"{source.get_doc_type_display()} {source.invoice_number} แปลงเป็นเอกสารนี้ไม่ได้ "
                                        f"(อาจถูกแปลง/ยกเลิก/หักมัดจำไปแล้ว)")
                return redirect('invoice_edit', pk=source.pk)

    held_batches = []
    held_qty = {}   # batch id → units the source document holds, credited to the new document's rows
    if is_editing:
        held_batches = list(invoice_instance.invoice_items.exclude(purchase_item=None).values_list('purchase_item_id', flat=True))
    elif source and _sale_base(source):
        held_qty = _held_quantities(_sale_base(source))
        held_batches = list(held_qty)

    # 2. Handle Form Submission
    if request.method == 'POST':
        form = InvoiceForm(request.POST, instance=invoice_instance)
        formset = InvoiceItemFormSet(request.POST, instance=invoice_instance)
        _widen_batch_choices(formset, held_batches, held_qty)

        if form.is_valid() and formset.is_valid():
            try:
                with transaction.atomic():
                    # --- A. Save Header ---
                    invoice = form.save(commit=False)
                    if not is_editing:
                        invoice.created_by = request.user
                        if not invoice.company:
                            invoice.company = Company.objects.first()

                    new_status = form.cleaned_data.get('status')
                    just_cancelled = is_editing and (new_status == 'CANCELLED' and old_status != 'CANCELLED')

                    if is_editing:
                        if old_status == 'CONVERTED':
                            raise Exception("เอกสารนี้ถูกแปลงเป็นเอกสารถัดไปแล้ว แก้ไขไม่ได้ (แก้ที่เอกสารใบใหม่แทน)")
                        has_credit = invoice_instance.credit_notes.filter(status='ISSUED').exists()
                        if has_credit and (just_cancelled or formset.has_changed()):
                            raise Exception("มีใบลดหนี้ของเอกสารนี้อยู่ กรุณายกเลิกใบลดหนี้ก่อน จึงจะแก้รายการหรือยกเลิกได้")
                        if invoice.doc_type == 'DEPOSIT' and _deposit_used(invoice) and (just_cancelled or formset.has_changed()):
                            raise Exception("ใบมัดจำนี้ถูกหักในใบเสร็จแล้ว กรุณายกเลิกใบเสร็จนั้นก่อน")

                    if just_cancelled:
                        _apply_cancellation(invoice, request,
                                            suffix_fields=['invoice_number', 'tax_sequence_number'],
                                            stock_reverser=_restore_invoice_stock)
                        messages.success(request, "ยกเลิกใบกำกับเรียบร้อย — Stock คืนกลับให้แล้ว")
                        return redirect('invoice_list')

                    if source:
                        invoice.source = source
                    invoice.save()

                    # The earlier document gives its stock to this one before the rows take it
                    if source and invoice.doc_type != 'DEPOSIT':
                        _take_over_stock(source)

                    # --- B. Process Items ---
                    # Use a dictionary to track batch updates in memory before final save
                    # to ensure multiple items for the same batch work correctly.
                    # Dictionary structure: {purchase_item_id: purchase_item_object}
                    batch_cache = {}

                    def get_locked_batch(batch_id):
                        if batch_id not in batch_cache:
                            batch_cache[batch_id] = PurchaseItem.objects.select_for_update().get(id=batch_id)
                        return batch_cache[batch_id]

                    # B1+B2. Call save(commit=False) first — this populates
                    # formset.deleted_objects and returns new/changed items.
                    items_to_save = formset.save(commit=False)
                    _check_deposit_lines(invoice, items_to_save)

                    # B1. Handle Deletions (Restore Stock)
                    for obj in formset.deleted_objects:
                        if obj.pk and obj.purchase_item:
                            batch = get_locked_batch(obj.purchase_item.id)
                            batch.remaining_quantity += obj.quantity
                        obj.delete()

                    for item in items_to_save:
                        selected_product = item.product

                        # --- SKIP STOCK LOGIC FOR IMPORTED ITEMS WITHOUT PRODUCT ---
                        if not selected_product:
                            item.invoice = invoice
                            item.save()
                            continue

                        # If editing an existing item, restore its original stock first
                        if item.pk:
                            original_item = InvoiceItem.objects.get(pk=item.pk)
                            if original_item.purchase_item:
                                old_batch = get_locked_batch(original_item.purchase_item.id)
                                old_batch.remaining_quantity += original_item.quantity

                        # --- SCENARIO 1: User left Batch BLANK (Auto-Assign FIFO) ---
                        if not item.purchase_item:
                            requested_qty = item.quantity

                            # Find all batches for this product with stock, ordered by ID (oldest first)
                            # We must exclude the cache updates? No, better to fetch all and then adjust from cache.
                            available_batches = PurchaseItem.objects.filter(
                                product=selected_product,
                                remaining_quantity__gt=0
                            ).select_for_update().order_by('id')

                            # We need to handle splitting one line item into multiple batches if one isn't enough.
                            # BUT the model only allows 1 batch per InvoiceItem.
                            # So for now, we find the first batch that can satisfy the WHOLE amount.
                            # In a more advanced system, we would create multiple InvoiceItems.

                            found_batch = None
                            for b in available_batches:
                                # Sync with cache if exists
                                if b.id in batch_cache:
                                    b.remaining_quantity = batch_cache[b.id].remaining_quantity

                                if b.remaining_quantity >= requested_qty:
                                    found_batch = b
                                    batch_cache[b.id] = b
                                    break

                            if not found_batch:
                                raise Exception(f"No single batch has enough stock for {selected_product.name} (Need {requested_qty})")

                            item.purchase_item = found_batch
                            found_batch.remaining_quantity -= requested_qty

                        # --- SCENARIO 2: User SELECTED a specific Batch ---
                        else:
                            selected_batch = get_locked_batch(item.purchase_item.id)

                            if selected_batch.product != selected_product:
                                raise Exception(f"Mismatch: Batch {selected_batch} does not belong to product {selected_product.name}")

                            if item.quantity > selected_batch.remaining_quantity:
                                raise Exception(f"Not enough stock in selected batch {selected_batch.id}. Available: {selected_batch.remaining_quantity}, Requested: {item.quantity}")

                            selected_batch.remaining_quantity -= item.quantity
                            item.purchase_item = selected_batch

                        item.invoice = invoice
                        item.save()

                    # Save all modified batches
                    for batch in batch_cache.values():
                        batch.save()

                    # --- D. Final Totals ---
                    invoice.calculate_totals()

                    messages.success(request, f"บันทึก{invoice.get_doc_type_display()} {invoice.invoice_number} เรียบร้อยแล้ว")
                    if source:
                        return redirect('invoice_edit', pk=invoice.pk)
                    return redirect('invoice_list')

            except Exception as e:
                messages.error(request, f"เกิดข้อผิดพลาด: {str(e)}")
        else:
            messages.error(request, "กรุณาตรวจสอบข้อมูลในฟอร์ม" + _first_form_error(form, formset))

    # 3. Handle GET Request
    elif source:
        header, rows = _conversion_initial(source, target_type)
        form = InvoiceForm(initial=header)
        formset_class = inlineformset_factory(Invoice, InvoiceItem, form=InvoiceItemFormSet.form, fk_name='invoice',
                                              extra=len(rows) + 1, can_delete=True)
        formset = formset_class(initial=rows)
        _widen_batch_choices(formset, held_batches)
    else:
        form = InvoiceForm(instance=invoice_instance)
        formset = InvoiceItemFormSet(instance=invoice_instance)
        _widen_batch_choices(formset, held_batches)

    # 4. Fetch Recent Data
    invoices = Invoice.objects.select_related('vendor').order_by('-invoice_date', '-created_at')
    if request.GET.get('doc_type'):
        invoices = invoices.filter(doc_type=request.GET['doc_type'])

    # A search runs over the whole database (cancelled documents included); without one the list shows
    # the last 1000 active documents (ticket #30)
    search_q = (request.GET.get('q') or '').strip()
    if search_q:
        invoices = invoices.filter(
            Q(invoice_number__icontains=search_q) | Q(vendor__name__icontains=search_q)
            | Q(platform_order_id__icontains=search_q) | Q(platform_tracking_number__icontains=search_q)
            | Q(recipient_name__icontains=search_q) | Q(tax_sequence_number__icontains=search_q))
    elif request.GET.get('show_cancelled') != '1':
        invoices = invoices.exclude(status='CANCELLED')

    invoices = list(invoices[:1000])

    product_costs = json.dumps({
        str(p['id']): float(p['cost_price'])
        for p in Product.objects.filter(is_active=True).values('id', 'cost_price')
    })

    doc_types = dict(Invoice.DOC_TYPE_CHOICES)
    context = {
        'form': form,
        'formset': formset,
        'invoices': invoices,
        'search_q': search_q,
        'is_editing': is_editing,
        'editing_invoice': invoice_instance,
        'product_costs': product_costs,
        'source': source,
        'doc_type_choices': Invoice.DOC_TYPE_CHOICES,
        'conversion_targets': [(t, doc_types[t]) for t in _conversion_targets(invoice_instance)] if is_editing else [],
        'can_credit': is_editing and invoice_instance.doc_type in ('RECEIPT', 'ABBREVIATED')
                      and invoice_instance.status != 'CANCELLED',
    }
    return render(request, 'invoice_form.html', context)

@login_required
def platform_import_view(request):
    # Fetch History for the table
    import_history = ImportLog.objects.filter(user=request.user).order_by('-created_at')[:10]
    companies = Company.objects.filter(is_active=True)

    context = {
        'page_title': 'Platform Data Import',
        'companies': companies,
        'import_history': import_history # Pass history to template
    }

    if request.method == 'POST':
        uploaded_file = request.FILES.get('import_file')
        platform = request.POST.get('platform')
        company_id = request.POST.get('company_id')

        if not uploaded_file or not platform or not company_id:
            messages.error(request, "Missing data.")
            return redirect('platform_import')

        # 1. Save file temporarily
        fs = FileSystemStorage()
        clean_name = f"bg_{platform}_{uploaded_file.name.replace(' ', '_')}"
        filename = fs.save(clean_name, uploaded_file)
        file_path = fs.path(filename)

        # 2. Create Log Entry (PENDING)
        log = ImportLog.objects.create(
            user=request.user,
            platform=platform,
            filename=uploaded_file.name,
            status='PENDING'
        )

        # 3. Start Background Thread
        # We pass arguments so the thread can work independently
        thread = threading.Thread(
            target=run_import_background,
            args=(log.id, file_path, company_id, request.user.id, platform)
        )
        thread.daemon = True # Ensures thread dies if main process dies
        thread.start()

        # 4. Immediate Response
        messages.info(request, "Import started in background! Check the history table below for status.")
        return redirect('platform_import')

    return render(request, 'platforms.html', context)

PURCHASE_PDF_MAX_FILES = 100

@login_required
def purchase_pdf_import_view(request):
    """Upload many vendor tax-invoice PDFs; AI turns each into a PENDING_REVIEW purchase order."""
    if request.method == 'POST':
        files = [f for f in request.FILES.getlist('pdf_files') if f.name.lower().endswith('.pdf')]
        company_id = request.POST.get('company_id')

        if not files or not company_id:
            messages.error(request, "กรุณาเลือกบริษัท และไฟล์ PDF อย่างน้อย 1 ไฟล์")
            return redirect('purchase_pdf_import')
        if len(files) > PURCHASE_PDF_MAX_FILES:
            messages.error(request, f"อัพโหลดได้ครั้งละไม่เกิน {PURCHASE_PDF_MAX_FILES} ไฟล์")
            return redirect('purchase_pdf_import')
        get_object_or_404(Company, pk=company_id, is_active=True)

        fs = FileSystemStorage()
        saved = []
        for f in files:
            name = fs.save(f"bg_purchase_pdf_{f.name.replace(' ', '_')}", f)
            saved.append((fs.path(name), f.name))

        log = ImportLog.objects.create(
            user=request.user, platform='purchase_pdf',
            filename=f"{len(files)} ไฟล์ PDF", status='PENDING',
        )
        thread = threading.Thread(
            target=run_purchase_pdf_import,
            args=(log.id, saved, company_id, request.user.id),
        )
        thread.daemon = True
        thread.start()

        messages.info(request, f"กำลังอ่าน PDF {len(files)} ไฟล์ในเบื้องหลัง (ประมาณ 10 วินาที/ไฟล์) — ดูผลในตารางด้านล่าง")
        return redirect('purchase_pdf_import')

    context = {
        'companies': Company.objects.filter(is_active=True),
        'import_history': ImportLog.objects.filter(platform='purchase_pdf').order_by('-created_at')[:20],
        'pending_count': PurchaseOrder.objects.filter(status='PENDING_REVIEW').count(),
        'max_files': PURCHASE_PDF_MAX_FILES,
    }
    return render(request, 'purchase_pdf_import.html', context)


# --- Purchase credit notes (ใบลดหนี้ซื้อ) ---

def _credit_note_lines(request, po):
    """Read qty_<item id>/price_<item id> inputs for each batch of the PO; returns (lines, errors)."""
    lines, errors = [], []
    for item in po.purchase_items.select_related('product').order_by('id'):
        raw_qty = (request.POST.get(f'qty_{item.pk}') or '').strip()
        if not raw_qty or raw_qty == '0':
            continue
        try:
            qty = int(raw_qty)
            price = Decimal(request.POST.get(f'price_{item.pk}') or item.unit_cost)
        except (ValueError, ArithmeticError):
            errors.append(f"{item.product.name}: จำนวนหรือราคาไม่ถูกต้อง")
            continue
        if qty < 0 or price < 0:
            errors.append(f"{item.product.name}: จำนวนและราคาต้องไม่ติดลบ")
        elif qty > item.remaining_quantity:
            errors.append(f"{item.product.name}: คืนได้ไม่เกิน {item.remaining_quantity} ชิ้น (ที่เหลือในสต็อกจาก batch นี้)")
        else:
            lines.append((item, qty, price))
    if not lines and not errors:
        errors.append("กรุณาใส่จำนวนสินค้าที่คืนอย่างน้อย 1 รายการ")
    return lines, errors


@login_required
def purchase_credit_note_list_view(request):
    notes = PurchaseCreditNote.objects.select_related('purchase_order', 'purchase_order__vendor', 'company')
    if request.GET.get('show_cancelled') != '1':
        notes = notes.exclude(status='CANCELLED')
    return render(request, 'purchase_credit_note_list.html', {'notes': notes})


@login_required
def purchase_credit_note_create_view(request):
    po = None
    po_id = request.POST.get('purchase_order') or request.GET.get('po')
    if po_id:
        po = get_object_or_404(PurchaseOrder.objects.select_related('vendor', 'company'), pk=po_id, status='PAID')

    form = PurchaseCreditNoteForm(request.POST or None, company=po.company if po else None)
    if request.method == 'POST' and po:
        lines, errors = _credit_note_lines(request, po)
        for e in errors:
            messages.error(request, e)
        if form.is_valid() and not errors:
            with transaction.atomic():
                # Lock batches so a sale can't take the same units meanwhile
                locked = {i.pk: i for i in PurchaseItem.objects.select_for_update().filter(purchase_order=po)}
                short = [i.product.name for i, qty, _ in lines if qty > locked[i.pk].remaining_quantity]
                if short:
                    messages.error(request, f"สต็อกเปลี่ยนระหว่างบันทึก กรุณาลองใหม่: {', '.join(short)}")
                else:
                    cn = form.save(commit=False)
                    cn.company = po.company
                    cn.purchase_order = po
                    cn.tax_include = po.tax_include
                    cn.tax_percent = po.tax_percent
                    cn.created_by = request.user
                    cn.save()
                    for item, qty, price in lines:
                        PurchaseCreditNoteItem.objects.create(
                            credit_note=cn, purchase_item=item, product=item.product, quantity=qty, unit_cost=price)
                        # .update() bypasses PurchaseItem.save(), which recalculates the PO
                        PurchaseItem.objects.filter(pk=item.pk).update(remaining_quantity=F('remaining_quantity') - qty)
                    cn.calculate_totals()
                    for f in request.FILES.getlist('attachments'):
                        PurchaseCreditNoteAttachment.objects.create(credit_note=cn, file=f)
                    credited = sum(c.total_amount for c in po.credit_notes.filter(status='ISSUED'))
                    if credited > po.total_amount:
                        transaction.set_rollback(True)
                        messages.error(request, f"ยอดลดหนี้รวม {credited:,.2f} เกินยอดใบกำกับเดิม {po.total_amount:,.2f} "
                                                f"(ใบนี้มีส่วนลด/ลดหนี้ไปแล้ว) กรุณาปรับราคาต่อหน่วย")
                    else:
                        messages.success(request, f"สร้างใบลดหนี้ {cn.credit_note_number} เรียบร้อย — ตัดสต็อกแล้ว")
                        return redirect('purchase_credit_note_detail', pk=cn.pk)
        for field, errs in form.errors.items():
            for e in errs:
                messages.error(request, f"{form.fields[field].label if field in form.fields else field}: {e}")

    po_items = []
    if po:
        for item in po.purchase_items.select_related('product').order_by('id'):
            item.credited_qty = sum(
                c.quantity for c in item.credit_note_items.all() if c.credit_note.status == 'ISSUED')
            item.input_qty = request.POST.get(f'qty_{item.pk}', '')
            item.input_price = request.POST.get(f'price_{item.pk}', item.unit_cost)
            po_items.append(item)

    context = {
        'form': form,
        'po': po,
        'po_items': po_items,
        'purchase_orders': PurchaseOrder.objects.filter(status='PAID').select_related('vendor', 'company')
                                                .order_by('-order_date', '-id'),
    }
    return render(request, 'purchase_credit_note_form.html', context)


@login_required
def purchase_credit_note_detail_view(request, pk):
    cn = get_object_or_404(PurchaseCreditNote.objects.select_related('purchase_order__vendor', 'company'), pk=pk)

    if request.method == 'POST' and request.POST.get('action') == 'upload':
        files = request.FILES.getlist('attachments')
        for f in files:
            PurchaseCreditNoteAttachment.objects.create(credit_note=cn, file=f)
        messages.success(request, f"เพิ่มไฟล์แนบ {len(files)} ไฟล์เรียบร้อย") if files else messages.error(request, "กรุณาเลือกไฟล์")
        return redirect('purchase_credit_note_detail', pk=cn.pk)

    if request.method == 'POST' and request.POST.get('action') == 'delete_attachment':
        att = get_object_or_404(PurchaseCreditNoteAttachment, pk=request.POST.get('attachment_id'), credit_note=cn)
        att.file.delete(save=False)
        att.delete()
        messages.success(request, "ลบไฟล์แนบเรียบร้อย")
        return redirect('purchase_credit_note_detail', pk=cn.pk)

    if request.method == 'POST' and request.POST.get('action') == 'cancel':
        if cn.status == 'CANCELLED':
            messages.error(request, "ใบลดหนี้นี้ถูกยกเลิกไปแล้ว")
        else:
            with transaction.atomic():
                # Returned units go back into their original batches
                for line in cn.items.all():
                    PurchaseItem.objects.select_for_update().filter(pk=line.purchase_item_id).update(
                        remaining_quantity=F('remaining_quantity') + line.quantity)
                cn.status = 'CANCELLED'
                _apply_cancellation(cn, request, suffix_fields=['credit_note_number', 'tax_sequence_number'],
                                    stock_reverser=lambda obj: None)
            messages.success(request, "ยกเลิกใบลดหนี้เรียบร้อย — คืนสต็อกกลับแล้ว")
        return redirect('purchase_credit_note_detail', pk=cn.pk)

    return render(request, 'purchase_credit_note_detail.html', {
        'cn': cn, 'items': cn.items.select_related('product'), 'attachments': cn.attachments.all()})


@login_required
def purchase_credit_note_pdf_view(request, pk):
    """Same layout as the sales credit note; the party box shows the vendor (ticket #10)."""
    cn = get_object_or_404(PurchaseCreditNote.objects.select_related('purchase_order__vendor', 'company'), pk=pk)
    po = cn.purchase_order
    vendor = po.vendor
    lines = [{
        'code': ln.product.sku or '-', 'name': ln.product.name, 'note': '',
        'qty': ln.quantity, 'price': ln.unit_cost, 'total': ln.total_price,
    } for ln in cn.items.select_related('product').order_by('id')]
    context = {
        'company': cn.company,
        'doc_title': 'ใบลดหนี้ / ใบกำกับภาษี',
        'title_small': False,
        # Vendors have no code in the system yet, so รหัสลูกค้า stays blank
        'party_rows': [
            [('รหัสลูกค้า', ''), ('เลขผู้เสียภาษี', vendor.tax_id)],
            [('นามลูกค้า', vendor.name),
             ('สาขา', f"สาขาที่ {vendor.branch_number}" if vendor.branch_number else 'สำนักงานใหญ่')],
            [('ที่อยู่', vendor.address)],
            [('หมายเหตุ', ' '.join(x for x in [cn.reason, cn.notes or ''] if x))],
        ],
        'info_rows': [
            ('วันที่', cn.issue_date.strftime('%d/%m/%Y')), ('เลขที่ใบลดหนี้', cn.credit_note_number),
            ('ตามใบกำกับเลขที่', po.vendor_invoice_number or po.po_number),
            ('ตามใบกำกับลงวันที่', po.order_date.strftime('%d/%m/%Y') if po.order_date else ''),
        ],
        'totals_rows': [
            ('ยอดรวมตามใบกำกับเดิม', cn.original_pre_vat),
            ('ยอดรวมตามใบกำกับที่ถูกต้อง', cn.original_pre_vat - cn.pre_vat_amount),
            ('คงเหลือที่เป็นผลต่าง', cn.pre_vat_amount),
            (f'ภาษีมูลค่าเพิ่ม {cn.tax_percent:.0f}%', cn.tax_amount),
        ],
        'net_total': cn.total_amount,
        'show_payment': False,
        'sig_labels': CREDIT_NOTE_SIGNATURES,
        'remark_note': '',
    }
    pdf_file = _render_sales_doc_pdf(request, context, lines)
    response = HttpResponse(pdf_file, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="CreditNote_{cn.credit_note_number}.pdf"'
    return response


@login_required
def product_mapping_view(request):
    """
    Dashboard to map Unknown External Keys to Internal Products.
    """
    # 1. Handle Mapping Submission
    if request.method == 'POST':
        external_key = request.POST.get('external_key')
        internal_product_id = request.POST.get('product_id')
        
        if external_key and internal_product_id:
            product = Product.objects.get(id=internal_product_id)
            
            # A. Create the Alias (Future proofing)
            ProductAlias.objects.get_or_create(
                external_key=external_key,
                defaults={'product': product}
            )
            
            # B. Retroactively Fix Existing InvoiceItems
            # Find all items with this SKU string that have NO product yet
            InvoiceItem.objects.filter(sku=external_key, product__isnull=True).update(product=product)
            
            messages.success(request, f"Mapped '{external_key}' to '{product.name}' successfully.")
            return redirect('product_mapping')

    # 2. Find Unmapped Items
    # Group by 'sku' (which holds our External Key) and count occurences
    unmapped_groups = InvoiceItem.objects.filter(product__isnull=True) \
        .values('sku', 'item_name') \
        .annotate(count=Count('id')) \
        .order_by('-count')\
        [:20]

    # Get all active products for the dropdown
    products = Product.objects.filter(is_active=True)

    context = {
        'unmapped_items': unmapped_groups,
        'products': products
    }
    return render(request, 'product_mapping.html', context)


@login_required
def product_mapping_suggest_view(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)

    import json as _json
    from django.conf import settings as dj_settings

    try:
        body = _json.loads(request.body)
        items = body.get('items', [])
    except (_json.JSONDecodeError, Exception):
        return JsonResponse({'error': 'Invalid JSON'}, status=400)

    if not items:
        return JsonResponse({'suggestions': {}, 'degraded': False})

    candidates = list(Product.objects.filter(is_active=True).values('id', 'sku', 'name'))

    try:
        result = suggest_product_matches(items, candidates)
        return JsonResponse(result)
    except LLMUnavailable as e:
        resp = {'degraded': True, 'suggestions': {}}
        if dj_settings.DEBUG:
            resp['debug_reason'] = str(e)
        return JsonResponse(resp)


def _credit_notes_for_report(company_filter, start_date, end_date, report_basis):
    """Issued purchase credit notes in the period — same date basis as purchase orders."""
    qs = PurchaseCreditNote.objects.filter(status='ISSUED', **company_filter).select_related('purchase_order__vendor')
    if report_basis == 'create_date':
        return qs.filter(issue_date__range=[start_date, end_date])
    return qs.filter(tax_sender_date__range=[start_date, end_date])


def _expenses_for_report(company_filter, start_date, end_date, report_basis):
    """Expenses with input VAT in the period — same date basis as purchase orders (ticket #23)."""
    qs = Transaction.objects.filter(type='EXPENSE', tax_amount__gt=0, **company_filter).select_related('vendor')
    if report_basis == 'create_date':
        return qs.filter(transaction_date__range=[start_date, end_date]).order_by('transaction_date', 'id')
    return qs.filter(tax_sender_date__range=[start_date, end_date]).order_by('tax_sender_date', 'id')


def _sales_credit_notes_for_report(company_filter, start_date, end_date, report_basis):
    """Issued sales credit notes in the period — same date basis as sales tax invoices."""
    qs = SalesCreditNote.objects.filter(status='ISSUED', **company_filter).select_related('invoice__vendor')
    if report_basis == 'create_date':
        return qs.filter(issue_date__range=[start_date, end_date])
    return qs.filter(tax_sender_date__range=[start_date, end_date])


def report_dashboard_view(request):
    form = ReportFilterForm(request.POST or None)
    
    if request.method == 'POST' and form.is_valid():
        report_type = request.POST.get('report_type')
        company_id = form.cleaned_data['company']
        start_date = form.cleaned_data['start_date']
        end_date = form.cleaned_data['end_date']
        report_basis = form.cleaned_data['report_basis']

        # --- 1. Handle "All Companies" Logic ---
        target_company = None
        if company_id == 'all':
            company_filter = {} # Empty dict means no filter (All)
            company_name_for_report = "รวมทุกบริษัท (All Companies)"
        else:
            target_company = Company.objects.get(pk=company_id)
            company_filter = {'company': target_company}
            company_name_for_report = target_company.name

        # --- Report 1: Purchase Tax ---
        if report_type == 'purchase_tax':
            queryset = PurchaseOrder.objects.filter(status='PAID', **company_filter)

            if report_basis == 'create_date':
                queryset = queryset.filter(order_date__range=[start_date, end_date]).order_by('order_date')
            else:
                queryset = queryset.filter(tax_sender_date__range=[start_date, end_date]) \
                                   .exclude(tax_sender_date__isnull=True) \
                                   .order_by('tax_sender_date')

            cn_qs = _credit_notes_for_report(company_filter, start_date, end_date, report_basis)
            exp_qs = _expenses_for_report(company_filter, start_date, end_date, report_basis)
            report_company = target_company or company_name_for_report
            if request.POST.get('format') == 'pdf':
                return generate_purchase_tax_pdf(queryset, report_company, start_date, end_date, report_basis,
                                                 credit_notes=cn_qs, base_url=request.build_absolute_uri('/'),
                                                 expenses=exp_qs)
            return generate_purchase_tax_report(queryset, report_company, start_date, end_date, report_basis,
                                                credit_notes=cn_qs, expenses=exp_qs)
            
        # --- Report 2: Sales Tax ---
        elif report_type == 'sales_tax':
            # Quotations, billing and delivery notes only move stock
            queryset = Invoice.objects.filter(status='BILLED', doc_type__in=Invoice.TAX_DOC_TYPES, **company_filter)

            if report_basis == 'create_date':
                queryset = queryset.filter(invoice_date__range=[start_date, end_date]).order_by('invoice_date', 'invoice_number')
            else:
                queryset = queryset.filter(tax_sender_date__range=[start_date, end_date]) \
                                   .exclude(tax_sender_date__isnull=True) \
                                   .order_by('tax_sender_date', 'invoice_number')
            
            scn_qs = _sales_credit_notes_for_report(company_filter, start_date, end_date, report_basis)
            if request.POST.get('format') == 'pdf':
                return generate_sales_tax_pdf(queryset, target_company or company_name_for_report, start_date, end_date,
                                              report_basis, credit_notes=scn_qs, base_url=request.build_absolute_uri('/'))
            return generate_sales_tax_report(queryset, target_company or company_name_for_report, start_date, end_date,
                                             report_basis, credit_notes=scn_qs)

        # --- Report 3: Stock Report ---
        elif report_type == 'stock_report':
            # No product picked = every product with stock or movement (ticket #21)
            product_ids = [int(p) for p in request.POST.getlist('products') if p.isdigit()]
            if request.POST.get('format') == 'pdf':
                return generate_stock_report_pdf(target_company, start_date, end_date, product_ids,
                                                 base_url=request.build_absolute_uri('/'))
            return generate_stock_report(target_company, start_date, end_date, product_ids)

        # --- Report 5: Company expenses by category (ticket #23) ---
        elif report_type == 'expense_report':
            if request.POST.get('format') == 'pdf':
                return generate_expense_report_pdf(target_company, start_date, end_date,
                                                   base_url=request.build_absolute_uri('/'))
            return generate_expense_report(target_company, start_date, end_date)

        # --- Report 4: Combined Tax Report (NEW) ---
        elif report_type == 'combined_tax':
            # We fetch both lists here and pass them to the generator
            
            # A. Purchases
            po_qs = PurchaseOrder.objects.filter(status='PAID', **company_filter)
            
            # B. Sales
            inv_qs = Invoice.objects.filter(status='BILLED', doc_type__in=Invoice.TAX_DOC_TYPES, **company_filter)

            # Apply Date Filters
            if report_basis == 'create_date':
                po_qs = po_qs.filter(order_date__range=[start_date, end_date])
                inv_qs = inv_qs.filter(invoice_date__range=[start_date, end_date])
            else:
                po_qs = po_qs.filter(tax_sender_date__range=[start_date, end_date]).exclude(tax_sender_date__isnull=True)
                inv_qs = inv_qs.filter(tax_sender_date__range=[start_date, end_date]).exclude(tax_sender_date__isnull=True)

            cn_qs = _credit_notes_for_report(company_filter, start_date, end_date, report_basis)
            scn_qs = _sales_credit_notes_for_report(company_filter, start_date, end_date, report_basis)
            po_qs = po_qs.select_related('vendor')
            inv_qs = inv_qs.select_related('vendor')
            exp_qs = _expenses_for_report(company_filter, start_date, end_date, report_basis)
            report_company = target_company or company_name_for_report
            if request.POST.get('format') == 'pdf':
                return generate_combined_tax_pdf(po_qs, inv_qs, report_company, start_date, end_date, report_basis,
                                                 credit_notes=cn_qs, sales_credit_notes=scn_qs,
                                                 base_url=request.build_absolute_uri('/'), expenses=exp_qs)
            return generate_combined_tax_report(po_qs, inv_qs, report_company, start_date, end_date, report_basis,
                                                credit_notes=cn_qs, sales_credit_notes=scn_qs, expenses=exp_qs)

    context = {
        'form': form,
        'page_title': 'Reports Center',
        'products': Product.objects.order_by('sku').only('pk', 'sku', 'name'),
    }
    return render(request, 'reports.html', context)

INVOICE_PDF_ITEM_LINES = 28

# Number label in the top-right box, per document type
DOC_NUMBER_LABELS = {
    'QUOTATION': 'เลขที่ใบเสนอราคา', 'BILLING': 'เลขที่ใบแจ้งหนี้', 'DELIVERY': 'เลขที่ใบส่งของ',
}
# Signature boxes, left to right (ticket #9)
OFFER_SIGNATURES = ['ผู้สั่งซื้อสินค้า', 'ผู้เสนอราคา', 'ผู้ตรวจสอบ', 'ผู้อนุมัติ']
SALE_SIGNATURES = ['ผู้รับสินค้า', 'ผู้ส่งสินค้า', 'ผู้รับเงิน', 'ผู้ตรวจสอบ']
CREDIT_NOTE_SIGNATURES = ['ผู้ส่งคืนสินค้า', 'ผู้รับคืนสินค้า', 'ผู้ตรวจสอบ', 'ผู้อนุมัติ']
DOC_FILE_PREFIX = {
    'QUOTATION': 'Quotation', 'BILLING': 'BillingNote', 'DELIVERY': 'DeliveryNote', 'DEPOSIT': 'Deposit',
}


def _doc_title(invoice, is_abbreviated=False):
    if invoice.doc_type in ('RECEIPT', 'ABBREVIATED'):
        return "ใบเสร็จรับเงิน / ใบกำกับภาษี" + ("อย่างย่อ" if is_abbreviated else "")
    return invoice.get_doc_type_display()


def _doc_info_rows(invoice):
    """Top-right box rows (label, value) for a sales document."""
    date = invoice.invoice_date.strftime('%d/%m/%Y') if invoice.invoice_date else ''
    due = invoice.due_date.strftime('%d/%m/%Y') if invoice.due_date else ''
    if invoice.doc_type in ('QUOTATION', 'BILLING'):
        seller = 'ผู้เสนอราคา' if invoice.doc_type == 'QUOTATION' else 'พนักงานขาย'
        return [('วันที่', date), (DOC_NUMBER_LABELS[invoice.doc_type], invoice.invoice_number),
                (seller, invoice.saleperson), ('เงื่อนไขการชำระเงิน', invoice.payment_terms), ('วันที่ครบกำหนด', due)]
    ref = invoice.platform_order_id or (invoice.source.invoice_number if invoice.source_id else '')
    return [('วันที่', date), (DOC_NUMBER_LABELS.get(invoice.doc_type, 'เลขที่ใบกำกับภาษี'), invoice.invoice_number),
            ('พนักงานขาย', invoice.saleperson), ('อ้างอิง', ref)]


def _render_sales_doc_pdf(request, context, lines):
    """Shared A4 layout (2 copies) for every sales document and the sales credit note."""
    used_lines = len(lines) + sum(1 for ln in lines if ln['note'])
    # Pad to a fixed number of lines so the items box never changes size
    context['filler_rows'] = range(max(INVOICE_PDF_ITEM_LINES - used_lines, 0))
    context['lines'] = lines
    html_string = render_to_string('pdf/invoice_print.html', context)
    return weasyprint.HTML(string=html_string, base_url=request.build_absolute_uri('/')).write_pdf()


@login_required
def invoice_pdf_view(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related('company', 'vendor', 'source'), pk=pk)
    return invoice_pdf_response(request, invoice)


def invoice_pdf_response(request, invoice, mark_printed=True):
    """The sales document PDF. The staff portal passes mark_printed=False: it only views."""
    is_abbreviated = invoice.doc_type == 'ABBREVIATED' or (invoice.doc_type == 'RECEIPT' and bool(request.GET.get('abbr')))

    if mark_printed:
        if not invoice.is_printed:
            invoice.is_printed = True
            # Only an unprinted document becomes billed; cancelled/converted stay as they are
            if invoice.status == 'UNPRINTED':
                invoice.status = 'BILLED'
        invoice.print_datetime = timezone.now()
        invoice.save(update_fields=['is_printed', 'print_datetime', 'status'])

    lines = [{
        'code': (it.product.sku if it.product else it.sku) or '-',
        'name': it.product.name if it.product else it.item_name,
        'note': it.note, 'qty': it.quantity, 'price': it.unit_price, 'total': it.total_price,
    } for it in invoice.invoice_items.select_related('product').order_by('id')]
    context = {
        'invoice': invoice,
        'company': invoice.company,
        'doc_title': _doc_title(invoice, is_abbreviated),
        'title_small': is_abbreviated or invoice.doc_type == 'DEPOSIT',
        'info_rows': _doc_info_rows(invoice),
        # รวมเป็นเงิน = value before VAT, after discount, so the rows add up to the net
        'totals_rows': [
            ('ส่วนลด', invoice.discount_amount),
            ('รวมเป็นเงิน', invoice.grand_total - invoice.tax_amount),
            (f'ภาษีมูลค่าเพิ่ม {invoice.tax_percent:.0f}%', invoice.tax_amount),
        ],
        'net_total': invoice.grand_total,
        'net_en': 'Net Value',
        'show_payment': True,
        'remark_note': invoice.notes,
        'sig_labels': OFFER_SIGNATURES if invoice.doc_type in ('QUOTATION', 'BILLING') else SALE_SIGNATURES,
    }
    pdf_file = _render_sales_doc_pdf(request, context, lines)

    response = HttpResponse(pdf_file, content_type='application/pdf')
    suffix = '_Abbr' if is_abbreviated else ''
    filename = f"{DOC_FILE_PREFIX.get(invoice.doc_type, 'Invoice')}_{invoice.invoice_number}{suffix}.pdf"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


# --- Sales credit notes (ใบลดหนี้ / ใบกำกับภาษี) ---

CREDITABLE_DOC_TYPES = ('RECEIPT', 'ABBREVIATED')


def _sales_returned_qty(invoice_item, exclude_note=None):
    qs = invoice_item.credit_note_items.filter(credit_note__status='ISSUED')
    if exclude_note:
        qs = qs.exclude(credit_note=exclude_note)
    return sum(q.quantity for q in qs)


def _sales_credit_lines(request, invoice):
    """Read qty_<item id>/price_<item id> inputs for each product line of the invoice; returns (lines, errors)."""
    lines, errors = [], []
    for item in invoice.invoice_items.filter(product__isnull=False).select_related('product').order_by('id'):
        raw_qty = (request.POST.get(f'qty_{item.pk}') or '').strip()
        if not raw_qty or raw_qty == '0':
            continue
        try:
            qty = int(raw_qty)
            price = Decimal(request.POST.get(f'price_{item.pk}') or item.unit_price)
        except (ValueError, ArithmeticError):
            errors.append(f"{item.product.name}: จำนวนหรือราคาไม่ถูกต้อง")
            continue
        returnable = item.quantity - _sales_returned_qty(item)
        if qty < 0 or price < 0:
            errors.append(f"{item.product.name}: จำนวนและราคาต้องไม่ติดลบ")
        elif qty > returnable:
            errors.append(f"{item.product.name}: รับคืนได้ไม่เกิน {returnable} ชิ้น")
        else:
            lines.append((item, qty, price))
    if not lines and not errors:
        errors.append("กรุณาใส่จำนวนสินค้าที่รับคืนอย่างน้อย 1 รายการ")
    return lines, errors


@login_required
def sales_credit_note_list_view(request):
    notes = SalesCreditNote.objects.select_related('invoice', 'invoice__vendor', 'company')
    if request.GET.get('show_cancelled') != '1':
        notes = notes.exclude(status='CANCELLED')
    return render(request, 'sales_credit_note_list.html', {'notes': notes})


@login_required
def sales_credit_note_create_view(request):
    invoice = None
    inv_id = request.POST.get('invoice') or request.GET.get('inv')
    if inv_id:
        invoice = get_object_or_404(Invoice.objects.select_related('vendor', 'company').exclude(status='CANCELLED'),
                                    pk=inv_id, doc_type__in=CREDITABLE_DOC_TYPES)

    form = SalesCreditNoteForm(request.POST or None, company=invoice.company if invoice else None,
                               initial={'saleperson': invoice.saleperson} if invoice else None)
    if request.method == 'POST' and invoice:
        lines, errors = _sales_credit_lines(request, invoice)
        for e in errors:
            messages.error(request, e)
        if form.is_valid() and not errors:
            with transaction.atomic():
                cn = form.save(commit=False)
                cn.company = invoice.company
                cn.invoice = invoice
                cn.tax_include = invoice.tax_include
                cn.tax_percent = invoice.tax_percent
                cn.created_by = request.user
                cn.save()
                for item, qty, price in lines:
                    SalesCreditNoteItem.objects.create(
                        credit_note=cn, invoice_item=item, product=item.product, quantity=qty, unit_price=price)
                    if item.purchase_item_id:
                        # Returned units go back into the batch they were sold from
                        PurchaseItem.objects.select_for_update().filter(pk=item.purchase_item_id).update(
                            remaining_quantity=F('remaining_quantity') + qty)
                cn.calculate_totals()
                credited = sum(c.total_amount for c in invoice.credit_notes.filter(status='ISSUED'))
                if credited > invoice.grand_total:
                    transaction.set_rollback(True)
                    messages.error(request, f"ยอดลดหนี้รวม {credited:,.2f} เกินยอดใบกำกับเดิม {invoice.grand_total:,.2f} "
                                            f"กรุณาปรับราคาต่อหน่วย")
                else:
                    messages.success(request, f"สร้างใบลดหนี้ {cn.credit_note_number} เรียบร้อย — คืนสินค้าเข้าสต็อกแล้ว")
                    return redirect('sales_credit_note_detail', pk=cn.pk)
        for field, errs in form.errors.items():
            for e in errs:
                messages.error(request, f"{form.fields[field].label if field in form.fields else field}: {e}")

    inv_items = []
    if invoice:
        for item in invoice.invoice_items.filter(product__isnull=False).select_related('product').order_by('id'):
            item.credited_qty = _sales_returned_qty(item)
            item.returnable = item.quantity - item.credited_qty
            item.input_qty = request.POST.get(f'qty_{item.pk}', '')
            item.input_price = request.POST.get(f'price_{item.pk}', item.unit_price)
            inv_items.append(item)

    context = {
        'form': form,
        'invoice': invoice,
        'inv_items': inv_items,
        'invoices': Invoice.objects.filter(doc_type__in=CREDITABLE_DOC_TYPES).exclude(status='CANCELLED')
                                   .select_related('vendor', 'company').order_by('-invoice_date', '-id')[:2000],
    }
    return render(request, 'sales_credit_note_form.html', context)


@login_required
def sales_credit_note_detail_view(request, pk):
    cn = get_object_or_404(SalesCreditNote.objects.select_related('invoice__vendor', 'company'), pk=pk)

    if request.method == 'POST' and request.POST.get('action') == 'cancel':
        if cn.status == 'CANCELLED':
            messages.error(request, "ใบลดหนี้นี้ถูกยกเลิกไปแล้ว")
            return redirect('sales_credit_note_detail', pk=cn.pk)
        with transaction.atomic():
            lines = list(cn.items.select_related('invoice_item', 'product'))
            batch_ids = [ln.invoice_item.purchase_item_id for ln in lines if ln.invoice_item.purchase_item_id]
            locked = {b.pk: b for b in PurchaseItem.objects.select_for_update().filter(pk__in=batch_ids)}
            need = {}
            for ln in lines:
                if ln.invoice_item.purchase_item_id:
                    need[ln.invoice_item.purchase_item_id] = need.get(ln.invoice_item.purchase_item_id, 0) + ln.quantity
            short = [str(locked[b].product.name) for b, q in need.items() if locked[b].remaining_quantity < q]
            if short:
                messages.error(request, f"ยกเลิกไม่ได้: สินค้าที่รับคืนถูกขายออกไปแล้ว ({', '.join(short)})")
                return redirect('sales_credit_note_detail', pk=cn.pk)
            # Returned units leave stock again
            for b, q in need.items():
                PurchaseItem.objects.filter(pk=b).update(remaining_quantity=F('remaining_quantity') - q)
            cn.status = 'CANCELLED'
            _apply_cancellation(cn, request, suffix_fields=['credit_note_number', 'tax_sequence_number'],
                                stock_reverser=lambda obj: None)
        messages.success(request, "ยกเลิกใบลดหนี้เรียบร้อย — ตัดสต็อกที่รับคืนออกแล้ว")
        return redirect('sales_credit_note_detail', pk=cn.pk)

    return render(request, 'sales_credit_note_detail.html', {'cn': cn, 'items': cn.items.select_related('product')})


@login_required
def sales_credit_note_pdf_view(request, pk):
    cn = get_object_or_404(SalesCreditNote.objects.select_related('invoice__vendor', 'company'), pk=pk)
    inv = cn.invoice
    lines = [{
        'code': ln.product.sku or '-', 'name': ln.product.name, 'note': ln.invoice_item.note,
        'qty': ln.quantity, 'price': ln.unit_price, 'total': ln.total_price,
    } for ln in cn.items.select_related('product', 'invoice_item').order_by('id')]
    context = {
        'invoice': inv,
        'company': cn.company,
        'doc_title': 'ใบลดหนี้ / ใบกำกับภาษี',
        'title_small': False,
        'info_rows': [
            ('วันที่', cn.issue_date.strftime('%d/%m/%Y')), ('เลขที่ใบรับคืน', cn.credit_note_number),
            ('พนักงานขาย', cn.saleperson), ('ตามใบกำกับเลขที่', inv.invoice_number),
            ('ตามใบกำกับลงวันที่', inv.invoice_date.strftime('%d/%m/%Y') if inv.invoice_date else ''),
        ],
        'totals_rows': [
            ('ยอดรวมตามใบกำกับเดิม', cn.original_pre_vat),
            ('ยอดรวมตามใบกำกับที่ถูกต้อง', cn.original_pre_vat - cn.pre_vat_amount),
            ('คงเหลือที่เป็นผลต่าง', cn.pre_vat_amount),
            (f'ภาษีมูลค่าเพิ่ม {cn.tax_percent:.0f}%', cn.tax_amount),
        ],
        'net_total': cn.total_amount,
        'show_payment': False,
        'sig_labels': CREDIT_NOTE_SIGNATURES,
        'remark_note': ' '.join(x for x in [cn.reason, cn.notes or ''] if x),
    }
    pdf_file = _render_sales_doc_pdf(request, context, lines)
    response = HttpResponse(pdf_file, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="SalesCreditNote_{cn.credit_note_number}.pdf"'
    return response

@login_required
def company_list_view(request):
    companies = Company.objects.all()
    return render(request, 'company/company_list.html', {'companies': companies})

@login_required
def company_create_view(request):
    if request.method == 'POST':
        form = CompanyForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, 'เพิ่มข้อมูลบริษัทเรียบร้อยแล้ว')
            return redirect('company_list')
    else:
        form = CompanyForm()
    
    return render(request, 'company/company_form.html', {
        'form': form,
        'title': 'เพิ่มข้อมูลบริษัทใหม่'
    })

@login_required
def company_edit_view(request, pk):
    company = get_object_or_404(Company, pk=pk)
    if request.method == 'POST':
        form = CompanyForm(request.POST, instance=company)
        if form.is_valid():
            form.save()
            messages.success(request, 'บันทึกข้อมูลเรียบร้อยแล้ว')
            return redirect('company_list')
    else:
        form = CompanyForm(instance=company)
    
    return render(request, 'company/company_form.html', {
        'form': form, 
        'title': f'แก้ไขข้อมูล: {company.name}',
        'is_editing': True
    })

from django.http import JsonResponse
from django.db.models import Q
from django.contrib.auth.decorators import login_required

@login_required
def check_duplicate_po_fields(request):
    """
    API endpoint to check if po_number or tax_sequence_number already exists,
    excluding the current purchase order (if editing).
    """
    po_number = request.GET.get('po_number')
    tax_sequence_number = request.GET.get('tax_sequence_number')
    current_po_id = request.GET.get('current_po_id')
    company_id = request.GET.get('company_id')

    queryset = PurchaseOrder.objects.all()
    if current_po_id:
        queryset = queryset.exclude(id=current_po_id)
    if company_id:
        queryset = queryset.filter(company_id=company_id)

    duplicate_po = False
    duplicate_tax = False

    if po_number:
        duplicate_po = queryset.filter(po_number=po_number).exists()
    if tax_sequence_number:
        duplicate_tax = queryset.filter(tax_sequence_number=tax_sequence_number).exists()

    return JsonResponse({
        'duplicate_po_number': duplicate_po,
        'duplicate_tax_sequence': duplicate_tax
    })

def wht_cert_list_view(request):
    # ... (Keep your Fetch Lists code same as before) ...
    companies = Company.objects.filter(is_active=True)
    vendors = Vendor.objects.filter(is_active=True)
    transactions = Transaction.objects.filter(type='EXPENSE', wht_cert__isnull=True).order_by('-transaction_date')
    purchase_orders = PurchaseOrder.objects.filter(status='PAID', wht_cert__isnull=True).order_by('-order_date')
    certs = WithholdingTaxCert.objects.all().order_by('-created_at')[:20]
    
    context = {
        'companies': companies,
        'vendors': vendors,
        'transactions': transactions, # Ensure this is passed
        'purchase_orders': purchase_orders,
        'certs': certs,
        'income_choices': WithholdingTaxCert.INCOME_TYPE_CHOICES,
    }

    if request.method == 'POST':
        # --- DEBUG: Remove try/except block to see the REAL error on screen ---
        # try:
        
        # 1. Get Basic Data

        company_id = request.POST.get('company_id')
        source_type = request.POST.get('source_type') # 'manual', 'po', 'trans'
        source_id = request.POST.get('source_id')
        user_cert_number = request.POST.get('cert_number', '').strip()
        
        # 2. Parse Date Correctly (Fixes Bug #3)
        date_str = request.POST.get('date_issued')
        date_obj = timezone.now().date()
        if date_str:
            date_obj = datetime.strptime(date_str, '%Y-%m-%d').date()

        # 3. Initialize Object
        cert = WithholdingTaxCert()
        cert.company_id = company_id
        cert.date_issued = date_obj 
        
        # Fix Bug #3: Force None if empty string so Model logic triggers
        if user_cert_number:
            cert.cert_number = user_cert_number
        else:
            cert.cert_number = None 
            
        cert.income_type = request.POST.get('income_type')
        cert.income_description = request.POST.get('income_description', '')
        
        # 4. Handle Amounts
        cert.amount_before_tax = float(request.POST.get('amount_before_tax', 0).replace(',', ''))
        cert.tax_rate = float(request.POST.get('tax_rate', 3))
        cert.tax_amount = float(request.POST.get('tax_amount', 0).replace(',', ''))

        # 4b. Extra fields for Excel template
        cert.sequence_no = request.POST.get('sequence_no', '').strip()
        cert.provident_fund_amount = float(request.POST.get('provident_fund_amount', '0').replace(',', '') or 0)
        cert.social_security_amount = float(request.POST.get('social_security_amount', '0').replace(',', '') or 0)
        cert.social_security_id = request.POST.get('social_security_id', '').strip()

        # 5. Fix Bug: Robust Linking Logic
        if source_type == 'po' and source_id:
            po = PurchaseOrder.objects.get(id=source_id)
            cert.purchase_order = po
            # PO always has a vendor, so this is safe
            cert.vendor = po.vendor 
            
        elif source_type == 'trans' and source_id:
            trans = Transaction.objects.get(id=source_id)
            cert.transaction = trans
            
            # --- FIX HERE: Handle Transactions without Vendor ---
            if trans.vendor:
                cert.vendor = trans.vendor
            else:
                # If Transaction has no vendor, grab from the form dropdown
                vendor_id = request.POST.get('vendor_id')
                if not vendor_id:
                    raise ValueError("รายการจ่ายนี้ไม่มี Vendor ในระบบ กรุณาเลือก Vendor ในแบบฟอร์ม")
                cert.vendor_id = vendor_id
                
        else:
            # Manual Mode
            vendor_id = request.POST.get('vendor_id')
            if not vendor_id:
                    raise ValueError("กรุณาเลือกผู้ถูกหักภาษี (Vendor)")
            cert.vendor_id = vendor_id

        # 6. Save & Generate
        is_issue = 'btn_issue' in request.POST
        cert.status = 'ISSUED' if is_issue else 'DRAFT'
        cert.save()

        if is_issue:
            xlsx_url = generate_wht_xlsx(cert)
            messages.success(request, f"Issued Successfully: {cert.cert_number}")
            return HttpResponseRedirect(xlsx_url)
        else:
            messages.info(request, "Draft Saved.")
            return redirect('wht_list')

        # except Exception as e:
        #     messages.error(request, f"Error: {str(e)}")
        #     return redirect('wht_list')

    return render(request, 'wht_form.html', context)

# API เพื่อดึงข้อมูลเมื่อผู้ใช้เลือก PO หรือ Transaction ใน Dropdown
def get_source_details(request):
    source_type = request.GET.get('type')
    source_id = request.GET.get('id')
    
    data = {'amount': 0, 'vendor_id': None, 'vendor_name': ''}
    
    if source_type == 'po':
        obj = PurchaseOrder.objects.get(id=source_id)
        data['amount'] = obj.subtotal # ยอดก่อนภาษี
        data['vendor_id'] = obj.vendor.id
        data['vendor_name'] = obj.vendor.name
    elif source_type == 'trans':
        obj = Transaction.objects.get(id=source_id)
        data['amount'] = obj.net_amount  # ยอดก่อนภาษี หลังส่วนลด
        data['vendor_id'] = obj.vendor.id if obj.vendor else None
        data['vendor_name'] = obj.vendor.name if obj.vendor else ''
        
    return JsonResponse(data)


# ---------------------------------------------------------------------------
# VAT Orders Tracking APIs (Standalone)
# ---------------------------------------------------------------------------
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework_simplejwt.authentication import JWTAuthentication
from django.db.models import Q, Sum, Count
from .models import VatOrderBuy, VatOrderBuyItem, VatOrderSaleItem
from .serializers import VatOrderBuyItemSerializer, VatOrderSaleItemSerializer
from .utils_vat_import import process_vat_buy_import, process_vat_sale_import


class VatImportDataView(APIView):
    authentication_classes = [SessionAuthentication, JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request, format=None):
        file_obj = request.FILES.get('file')
        import_type = request.data.get('type')

        if not file_obj:
            return Response({'error': 'No file uploaded'}, status=status.HTTP_400_BAD_REQUEST)

        if import_type == 'buy':
            result = process_vat_buy_import(file_obj)
        elif import_type == 'sale':
            result = process_vat_sale_import(file_obj)
        else:
            return Response({'error': 'Invalid import type'}, status=status.HTTP_400_BAD_REQUEST)

        return Response(result, status=status.HTTP_200_OK)


class VatReportView(APIView):
    authentication_classes = [SessionAuthentication, JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request, format=None):
        start_date = request.query_params.get('start_date')
        end_date = request.query_params.get('end_date')
        vat_company = request.query_params.get('vat_company')
        product_query = request.query_params.get('q')

        queryset = VatOrderBuyItem.objects.select_related('vat_order').all()

        if start_date:
            queryset = queryset.filter(vat_order__date__gte=start_date)
        if end_date:
            queryset = queryset.filter(vat_order__date__lte=end_date)
        if vat_company and vat_company.lower() != 'all':
            queryset = queryset.filter(vat_order__supplier_name__icontains=vat_company)
        if product_query:
            queryset = queryset.filter(
                Q(product_name__icontains=product_query) |
                Q(serial_no__icontains=product_query)
            )

        queryset = queryset.order_by('vat_order__date', 'vat_order__document_no')
        serializer = VatOrderBuyItemSerializer(queryset, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def put(self, request, format=None):
        item_type = request.data.get('item_type')
        item_id = request.data.get('id')

        if item_type == 'buy':
            try:
                item = VatOrderBuyItem.objects.get(id=item_id)
            except VatOrderBuyItem.DoesNotExist:
                return Response({'error': 'Item not found'}, status=status.HTTP_404_NOT_FOUND)

            if 'vat_company' in request.data:
                item.vat_company = request.data['vat_company']
            if 'payment_method_in' in request.data:
                item.payment_method_in = request.data['payment_method_in']
            if 'bank_in' in request.data:
                item.bank_in = request.data['bank_in']
            item.save()

        elif item_type == 'sale':
            try:
                item = VatOrderSaleItem.objects.get(id=item_id)
            except VatOrderSaleItem.DoesNotExist:
                return Response({'error': 'Item not found'}, status=status.HTTP_404_NOT_FOUND)

            if 'payment_method_out' in request.data:
                item.payment_method_out = request.data['payment_method_out']
            if 'company_out' in request.data:
                item.company_out = request.data['company_out']
            item.save()
        else:
            return Response({'error': 'Invalid item type'}, status=status.HTTP_400_BAD_REQUEST)

        return Response({'status': 'ok'}, status=status.HTTP_200_OK)


class VatExportExcelView(APIView):
    authentication_classes = [SessionAuthentication, JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request, format=None):
        from django.http import HttpResponse
        from api.utils_vat_export import export_vat_report

        start_date = request.query_params.get('start_date')
        end_date = request.query_params.get('end_date')
        vat_company = request.query_params.get('vat_company')
        product_query = request.query_params.get('q')

        queryset = VatOrderBuyItem.objects.select_related('vat_order').all()

        if start_date:
            queryset = queryset.filter(vat_order__date__gte=start_date)
        if end_date:
            queryset = queryset.filter(vat_order__date__lte=end_date)
        if vat_company and vat_company.lower() != 'all':
            queryset = queryset.filter(vat_order__supplier_name__icontains=vat_company)
        if product_query:
            queryset = queryset.filter(
                Q(product_name__icontains=product_query) |
                Q(serial_no__icontains=product_query)
            )

        queryset = queryset.order_by('vat_order__date', 'vat_order__document_no')

        filepath, filename = export_vat_report(queryset)
        if os.path.exists(filepath):
            with open(filepath, 'rb') as f:
                response = HttpResponse(
                    f.read(),
                    content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                )
                response['Content-Disposition'] = f'attachment; filename={filename}'
                return response
        return Response({'error': 'Export failed'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@login_required
def vat_tracking_view(request):
    return render(request, 'vat_tracking.html')


@login_required
def vat_buy_summary_view(request):
    return render(request, 'vat_buy_summary.html')


class VatBuyOrderSummaryView(APIView):
    """Returns VatOrderBuy headers with aggregated totals for the document-level summary view."""
    authentication_classes = [SessionAuthentication, JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request, format=None):
        filter_date = request.query_params.get('date')
        vat_status = request.query_params.get('vat_status')
        product_query = request.query_params.get('q')

        queryset = VatOrderBuy.objects.annotate(
            total_buy_amount=Sum('items__purchase_price'),
            item_count=Count('items')
        )

        if vat_status == 'vat_only':
            queryset = queryset.filter(Q(supplier_name__iendswith='/kit') | Q(supplier_name__iendswith='/s16'))
        elif vat_status == 'non_vat':
            queryset = queryset.exclude(Q(supplier_name__iendswith='/kit') | Q(supplier_name__iendswith='/s16'))

        if filter_date:
            queryset = queryset.filter(date=filter_date)
        if product_query:
            queryset = queryset.filter(items__product_name__icontains=product_query).distinct()

        queryset = queryset.order_by('-date', '-document_no')

        data = []
        for order in queryset:
            supplier = order.supplier_name or ''
            supplier_lower = supplier.lower().rstrip()
            is_vat = supplier_lower.endswith('/kit') or supplier_lower.endswith('/s16')

            data.append({
                'id': order.id,
                'document_no': order.document_no,
                'date': order.date.isoformat() if order.date else None,
                'supplier_name': supplier,
                'is_vat_company': is_vat,
                'total_buy_amount': float(order.total_buy_amount or 0),
                'item_count': order.item_count or 0,
            })

        return Response(data, status=status.HTTP_200_OK)


class VatBuySummaryExportExcelView(APIView):
    """Exports Document-level VAT Buy Summaries to Excel."""
    authentication_classes = [SessionAuthentication, JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request, format=None):
        from api.utils_vat_export import export_vat_buy_summary_report
        from django.http import HttpResponse

        filter_date = request.query_params.get('date')
        vat_status = request.query_params.get('vat_status')
        product_query = request.query_params.get('q')

        queryset = VatOrderBuy.objects.annotate(
            total_buy_amount=Sum('items__purchase_price'),
            item_count=Count('items')
        )

        if vat_status == 'vat_only':
            queryset = queryset.filter(Q(supplier_name__iendswith='/kit') | Q(supplier_name__iendswith='/s16'))
        elif vat_status == 'non_vat':
            queryset = queryset.exclude(Q(supplier_name__iendswith='/kit') | Q(supplier_name__iendswith='/s16'))

        if filter_date:
            queryset = queryset.filter(date=filter_date)
        if product_query:
            queryset = queryset.filter(items__product_name__icontains=product_query).distinct()

        queryset = queryset.order_by('-date', '-document_no')

        filepath, filename = export_vat_buy_summary_report(
            queryset,
            filter_date=filter_date,
            vat_status=vat_status,
            query=product_query,
        )

        if os.path.exists(filepath):
            with open(filepath, 'rb') as f:
                response = HttpResponse(f.read(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                response['Content-Disposition'] = f'attachment; filename={filename}'
                return response
        else:
            return Response({'error': 'Export failed'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class VatBuyOrderDetailView(APIView):
    """Returns items for a specific VatOrderBuy by its pk."""
    authentication_classes = [SessionAuthentication, JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request, pk, format=None):
        try:
            order = VatOrderBuy.objects.get(pk=pk)
        except VatOrderBuy.DoesNotExist:
            return Response({'error': 'Order not found'}, status=status.HTTP_404_NOT_FOUND)

        items = VatOrderBuyItem.objects.filter(vat_order=order)
        serializer = VatOrderBuyItemSerializer(items, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


import csv
import urllib.request

_THAI_FONT = 'TH Sarabun New'
_THIN = Side(border_style='thin', color='000000')


def _xl_font(size=11, bold=False):
    return Font(name=_THAI_FONT, size=size, bold=bold)


def _xl_border_range(ws, top_row, bottom_row, left_col, right_col):
    """Apply outer thin border around a rectangular range (preserves inner borders)."""
    for row in range(top_row, bottom_row + 1):
        for col in range(left_col, right_col + 1):
            cell = ws.cell(row=row, column=col)
            existing = cell.border
            top = _THIN if row == top_row else existing.top
            bottom = _THIN if row == bottom_row else existing.bottom
            left = _THIN if col == left_col else existing.left
            right = _THIN if col == right_col else existing.right
            cell.border = Border(top=top, bottom=bottom, left=left, right=right)


def _xl_set(ws, row, col, value, *, font=None, align=None, fill=None, number_format=None, merge_to_col=None):
    cell = ws.cell(row=row, column=col, value=value)
    if font is not None:
        cell.font = font
    if align is not None:
        cell.alignment = align
    if fill is not None:
        cell.fill = fill
    if number_format is not None:
        cell.number_format = number_format
    if merge_to_col is not None and merge_to_col > col:
        ws.merge_cells(start_row=row, start_column=col, end_row=row, end_column=merge_to_col)
    return cell


def _write_invoice_copy(ws, start_row, invoice, items, is_original, is_abbreviated):
    """Render one copy (Original or Copy) of the invoice. Returns the row after the rendered block."""
    company = invoice.company
    vendor = invoice.vendor
    gray = PatternFill('solid', fgColor='F0F0F0')
    light_gray = PatternFill('solid', fgColor='F9F9F9')
    right = Alignment(horizontal='right', vertical='center', wrap_text=True)
    left = Alignment(horizontal='left', vertical='center', wrap_text=True)
    center = Alignment(horizontal='center', vertical='center', wrap_text=True)

    r = start_row

    # --- Header: company info (A-E) | doc title (F-H) ---
    _xl_set(ws, r, 1, company.name if company else "-",
            font=_xl_font(16, True), align=left, merge_to_col=5)
    title = _doc_title(invoice, is_abbreviated)
    _xl_set(ws, r, 6, title, font=_xl_font(12, True), align=right, merge_to_col=8)
    ws.row_dimensions[r].height = 28

    r += 1
    _xl_set(ws, r, 1, (company.address if company and company.address else "-"),
            font=_xl_font(11), align=left, merge_to_col=5)
    _xl_set(ws, r, 6, ("ต้นฉบับ / Original" if is_original else "สำเนา / Copy"),
            font=_xl_font(12), align=right, merge_to_col=8)
    ws.row_dimensions[r].height = 30

    r += 1
    _xl_set(ws, r, 1, f"โทรศัพท์: {company.phone if company and company.phone else '-'}",
            font=_xl_font(11), align=left, merge_to_col=5)

    r += 1
    tax_id = company.tax_id if company and company.tax_id else "-"
    _xl_set(ws, r, 1, f"หมายเลขประจำตัวผู้เสียภาษี: {tax_id} / สำนักงานใหญ่",
            font=_xl_font(11), align=left, merge_to_col=5)

    r += 2  # blank spacer

    # --- Info boxes: customer (A-D) | invoice info (E-H) ---
    cust_company = vendor.company if vendor and vendor.company else (invoice.recipient_name or "-")
    cust_name = vendor.name if vendor and vendor.name else (invoice.recipient_name or "-")
    cust_address = vendor.address if vendor and vendor.address else (invoice.recipient_address or "-")
    cust_taxid = vendor.tax_id if vendor and vendor.tax_id else "-"

    customer_rows = [
        ("รหัสลูกค้า:", str(cust_company)),
        ("นามลูกค้า:", str(cust_name)),
        ("ที่อยู่:", str(cust_address).replace('\r\n', ' ').replace('\n', ' ')),
        ("เลขผู้เสียภาษี:", str(cust_taxid)),
    ]
    # Same box as the PDF; Excel has room for four rows
    invoice_info_rows = [(f"{label}:", str(value or "-")) for label, value in _doc_info_rows(invoice)[:4]]

    box_top = r
    for i in range(4):
        c_label, c_val = customer_rows[i]
        i_label, i_val = invoice_info_rows[i]
        _xl_set(ws, r, 1, c_label, font=_xl_font(11, True), align=left)
        _xl_set(ws, r, 2, c_val, font=_xl_font(11), align=left, merge_to_col=4)
        _xl_set(ws, r, 5, i_label, font=_xl_font(11, True), align=left)
        _xl_set(ws, r, 6, i_val, font=_xl_font(11), align=left, merge_to_col=8)
        ws.row_dimensions[r].height = 30 if i == 2 else 20  # address row taller
        r += 1

    _xl_border_range(ws, box_top, box_top + 3, 1, 4)
    _xl_border_range(ws, box_top, box_top + 3, 5, 8)

    r += 1  # blank spacer

    # --- Items table ---
    items_header_row = r
    headers = [
        ("#", 1, 1, center),
        ("รหัสสินค้า", 2, 2, center),
        ("รายการ", 3, 4, center),
        ("จำนวน", 5, 5, center),
        ("หน่วยละ", 6, 6, center),
        ("ส่วนลด", 7, 7, center),
        ("จำนวนเงิน", 8, 8, center),
    ]
    for label, col_start, col_end, align in headers:
        _xl_set(ws, r, col_start, label, font=_xl_font(11, True), align=align,
                fill=gray, merge_to_col=col_end if col_end > col_start else None)
        for c in range(col_start, col_end + 1):
            ws.cell(row=r, column=c).fill = gray
            ws.cell(row=r, column=c).border = Border(top=_THIN, bottom=_THIN, left=_THIN, right=_THIN)
            ws.cell(row=r, column=c).font = _xl_font(11, True)
            ws.cell(row=r, column=c).alignment = align
    ws.row_dimensions[r].height = 22

    r += 1
    # Each item is one line, plus a note sub-row only when the note is filled
    lines = []
    for i, it in enumerate(items, 1):
        lines.append((i, it))
        if (it.note or '').strip():
            lines.append((None, it.note.strip()))
    rows_to_render = max(len(lines), 5)
    items_first_row = r

    for i in range(rows_to_render):
        if i < len(lines) and lines[i][0] is None:
            _xl_set(ws, r, 3, lines[i][1], font=_xl_font(11), align=left, merge_to_col=4)
        elif i < len(lines):
            seq, it = lines[i]
            sku = (it.product.sku if it.product else it.sku) or "-"
            name = (it.product.name if it.product else it.item_name) or "-"
            _xl_set(ws, r, 1, seq, font=_xl_font(11), align=center)
            _xl_set(ws, r, 2, sku, font=_xl_font(11), align=left)
            _xl_set(ws, r, 3, name, font=_xl_font(11), align=left, merge_to_col=4)
            _xl_set(ws, r, 5, it.quantity, font=_xl_font(11), align=center)
            _xl_set(ws, r, 6, float(it.unit_price), font=_xl_font(11), align=right, number_format='#,##0.00')
            _xl_set(ws, r, 7, "-", font=_xl_font(11), align=right)
            _xl_set(ws, r, 8, float(it.total_price), font=_xl_font(11), align=right, number_format='#,##0.00')
        else:
            ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=4)
        ws.row_dimensions[r].height = 20
        r += 1

    items_last_row = r - 1
    # Outer border around items area + vertical separators
    _xl_border_range(ws, items_first_row, items_last_row, 1, 8)
    for col in [2, 3, 5, 6, 7, 8]:
        for row in range(items_first_row, items_last_row + 1):
            cell = ws.cell(row=row, column=col)
            existing = cell.border
            cell.border = Border(top=existing.top, bottom=existing.bottom,
                                 left=_THIN, right=existing.right)

    r += 1  # blank spacer

    # --- Bottom: baht text + totals (5 totals rows) ---
    totals_top = r
    baht_value = bahttext(invoice.grand_total) if invoice.grand_total is not None else "-"

    _xl_set(ws, r, 1, f"ยอดเงินสุทธิ ({baht_value})",
            font=_xl_font(11, True), align=left, fill=light_gray, merge_to_col=5)
    _xl_set(ws, r, 6, "รวมเป็นเงิน", font=_xl_font(11), align=right, merge_to_col=7)
    _xl_set(ws, r, 8, float(invoice.subtotal or 0), font=_xl_font(11), align=right,
            number_format='#,##0.00')
    ws.row_dimensions[r].height = 22

    r += 1
    if invoice.notes:
        _xl_set(ws, r, 1, f"หมายเหตุ: {invoice.notes}",
                font=Font(name=_THAI_FONT, size=10, color='C00000'), align=left, merge_to_col=5)
    _xl_set(ws, r, 6, "ส่วนลด", font=_xl_font(11), align=right, merge_to_col=7)
    _xl_set(ws, r, 8, float(invoice.discount_amount or 0), font=_xl_font(11), align=right,
            number_format='#,##0.00')


    r += 1
    vat_pct = int(invoice.tax_percent or 0)
    _xl_set(ws, r, 6, f"VAT {vat_pct}%", font=_xl_font(11), align=right, merge_to_col=7)
    _xl_set(ws, r, 8, float(invoice.tax_amount or 0), font=_xl_font(11), align=right,
            number_format='#,##0.00')

    r += 1
    _xl_set(ws, r, 6, "ยอดเงินสุทธิ", font=_xl_font(11, True), align=right,
            fill=gray, merge_to_col=7)
    cell = _xl_set(ws, r, 8, float(invoice.grand_total or 0),
                   font=_xl_font(11, True), align=right, number_format='#,##0.00')
    cell.fill = gray
    ws.cell(row=r, column=6).fill = gray
    ws.cell(row=r, column=7).fill = gray
    totals_bottom = r

    # Borders for totals table (right side cols F-H, all 4 rows)
    for row in range(totals_top, totals_bottom + 1):
        for col in range(6, 9):
            ws.cell(row=row, column=col).border = Border(top=_THIN, bottom=_THIN, left=_THIN, right=_THIN)

    # Border for baht-text box (just top row, A-E)
    _xl_border_range(ws, totals_top, totals_top, 1, 5)

    r += 2  # blank spacer

    # --- Signature section: 4 boxes, each spans 2 cols ---
    sig_labels = ["ผู้ส่งสินค้า", "ผู้รับสินค้า", "ผู้ตรวจสอบ", "ผู้อนุมัติ"]
    sig_top = r
    for i, label in enumerate(sig_labels):
        col = 1 + i * 2
        _xl_set(ws, r, col, label, font=_xl_font(11, True), align=center,
                fill=gray, merge_to_col=col + 1)
        ws.cell(row=r, column=col).fill = gray
        ws.cell(row=r, column=col + 1).fill = gray
    ws.row_dimensions[r].height = 22

    # Signature space (2 tall rows)
    ws.row_dimensions[r + 1].height = 32
    ws.row_dimensions[r + 2].height = 32

    # Date row
    for i in range(4):
        col = 1 + i * 2
        _xl_set(ws, r + 3, col, "____________________\nวันที่ ..../..../....",
                font=_xl_font(10), align=center, merge_to_col=col + 1)
    ws.row_dimensions[r + 3].height = 32

    # Borders for signature boxes
    for i in range(4):
        col_start = 1 + i * 2
        _xl_border_range(ws, sig_top, sig_top + 3, col_start, col_start + 1)

    return sig_top + 4


@login_required
def invoice_excel_view(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk)
    items = list(invoice.invoice_items.all())
    is_abbreviated = invoice.doc_type == 'ABBREVIATED' or (invoice.doc_type == 'RECEIPT' and bool(request.GET.get('abbr')))

    wb = openpyxl.Workbook()
    ws = wb.active
    def _setup_sheet(sheet, invoice_number, is_original):
        sheet.title = ("ต้นฉบับ" if is_original else "สำเนา")

        sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
        sheet.page_setup.orientation = sheet.ORIENTATION_PORTRAIT
        sheet.page_margins.left = 0.4
        sheet.page_margins.right = 0.4
        sheet.page_margins.top = 0.4
        sheet.page_margins.bottom = 0.4
        sheet.print_options.horizontalCentered = True
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 1

        widths = {'B': 13, 'C': 18, 'D': 14, 'F': 11, 'G': 9, 'H': 12}
        for col, w in widths.items():
            sheet.column_dimensions[col].width = w

        last_row = _write_invoice_copy(sheet, 1, invoice, items,
                                       is_original=is_original, is_abbreviated=is_abbreviated)

        for col_letter in ('A', 'E'):
            sheet.column_dimensions[col_letter].width = 19
            sheet.column_dimensions[col_letter].bestFit = True

        sheet.print_area = f'A1:H{last_row - 1}'

    # Sheet 1: Original
    ws.title = "ต้นฉบับ"
    _setup_sheet(ws, invoice.invoice_number, is_original=True)

    # Sheet 2: Copy
    ws_copy = wb.create_sheet()
    _setup_sheet(ws_copy, invoice.invoice_number, is_original=False)

    suffix = '_Abbr' if is_abbreviated else ''
    response = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="Invoice_{invoice.invoice_number}{suffix}.xlsx"'
    wb.save(response)
    return response

@login_required
def sync_google_sheet_requests(request):
    SHEET_URL = "https://docs.google.com/spreadsheets/d/10vSZIeyigc74uTkXmAO3AxaG6TNFA6uGSb39udH7JgI/export?format=csv&id=10vSZIeyigc74uTkXmAO3AxaG6TNFA6uGSb39udH7JgI&gid=0"
    try:
        req = urllib.request.Request(SHEET_URL, headers={'User-Agent': 'Mozilla/5.0'})
        response = urllib.request.urlopen(req)
        lines = [l.decode('utf-8') for l in response.readlines()]
        reader = csv.reader(lines)
        
        # skip headers / empty rows until data (start at row 3, index 2)
        for _ in range(2):
            next(reader, None)
            
        sync_count = 0
        for row in reader:
            if len(row) < 8:
                continue
            # "ลำดับ หมายเลขคำสั่งซื้อ วันที่ ชื่อ สกุล ที่อยุ่ปัจจุบัน หมายเลขประจำตัวผู้เสียภาษี เบอร์โทร Email ช่องทางการสั่งซื้อ สถานะ"
            # 0: ลำดับ, 1: order id, 2: date, 3: name, 4: address, 5: tax_id, 6: phone
            order_id = row[1].strip()
            if not order_id:
                continue
                
            invoices = Invoice.objects.filter(platform_order_id=order_id)
            for inv in invoices:
                if not inv.tax_invoice_requested:
                    inv.tax_invoice_requested = True
                    inv.recipient_name = row[3].strip() if len(row) > 3 else inv.recipient_name
                    inv.recipient_address = row[4].strip() if len(row) > 4 else inv.recipient_address
                    inv.recipient_phone = row[6].strip() if len(row) > 6 else inv.recipient_phone
                    
                    if inv.vendor and len(row) > 5:
                        inv.vendor.tax_id = row[5].strip()
                        inv.vendor.save()
                    inv.save()
                    sync_count += 1
                    
        return JsonResponse({'success': True, 'count': sync_count, 'message': f'พบคำขอและซิงค์ข้อมูลแล้ว {sync_count} รายการ'})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)})
