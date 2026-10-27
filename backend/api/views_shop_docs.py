"""Shop-front documents: quotation, receipt, warranty letter for the 4 retail shops (ticket #25).

Any logged-in user (accounting or shop staff) can issue documents; the shop settings are accounting only.
URL names start with ``staff_`` so the staff-portal middleware lets shop staff through.
"""
import json
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib import messages
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Product, Shop, ShopDocument, ShopDocumentItem
from .utils_shop_docs import (WARRANTY_PERIODS, WARRANTY_REASONS, add_months, copy_document, next_number,
                              recalc_total, render_pdf)
from .utils_tax_request import is_admin_staff
from .views_tax_request import accounting_required, staff_portal_required

PAGE_SIZE = 50
TYPE_SLUGS = {'quotation': 'QUOTATION', 'receipt': 'RECEIPT', 'warranty': 'WARRANTY'}


def _base(request):
    return 'staff/base.html' if is_admin_staff(request.user) else 'base.html'


def _ctx(request, **extra):
    extra.setdefault('base_template', _base(request))
    extra.setdefault('is_accounting', not is_admin_staff(request.user))
    return extra


# ─── Forms ───────────────────────────────────────────────────────────────────

class _DateInput(forms.DateInput):
    input_type = 'date'


class ShopDocumentForm(forms.ModelForm):
    class Meta:
        model = ShopDocument
        fields = ['shop', 'date', 'customer_name', 'customer_address', 'customer_phone', 'payment_note', 'terms',
                  'remark']
        widgets = {
            'date': _DateInput(attrs={'class': 'form-control'}),
            'shop': forms.Select(attrs={'class': 'form-select'}),
            'customer_name': forms.TextInput(attrs={'class': 'form-control'}),
            'customer_address': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'customer_phone': forms.TextInput(attrs={'class': 'form-control'}),
            'payment_note': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เช่น โอน KBANK 26/10/69'}),
            'terms': forms.Textarea(attrs={'class': 'form-control', 'rows': 4}),
            'remark': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['shop'].queryset = Shop.objects.filter(is_active=True)
        self.fields['shop'].empty_label = None


class WarrantyForm(forms.ModelForm):
    class Meta:
        model = ShopDocument
        fields = ['shop', 'date', 'customer_name', 'customer_phone', 'warranty_type', 'product_text', 'serial_no',
                  'activated_on', 'warranty_months', 'warranty_until', 'warranty_reason', 'remark']
        widgets = {
            'date': _DateInput(attrs={'class': 'form-control'}),
            'activated_on': _DateInput(attrs={'class': 'form-control'}),
            'warranty_until': _DateInput(attrs={'class': 'form-control'}),
            'shop': forms.Select(attrs={'class': 'form-select'}),
            'warranty_type': forms.Select(attrs={'class': 'form-select'}),
            'warranty_months': forms.Select(attrs={'class': 'form-select'}, choices=[('', 'กำหนดเอง')] + WARRANTY_PERIODS),
            'customer_name': forms.TextInput(attrs={'class': 'form-control'}),
            'customer_phone': forms.TextInput(attrs={'class': 'form-control'}),
            'product_text': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เช่น APPLE IPHONE 17 512 GB (Black)'}),
            'serial_no': forms.TextInput(attrs={'class': 'form-control'}),
            'warranty_reason': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'remark': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['shop'].queryset = Shop.objects.filter(is_active=True)
        self.fields['shop'].empty_label = None
        self.fields['warranty_type'].choices = ShopDocument.WARRANTY_TYPES
        for f in ('product_text', 'serial_no', 'activated_on', 'warranty_reason'):
            self.fields[f].required = True

    def clean(self):
        data = super().clean()
        if data.get('activated_on') and data.get('warranty_months') and not data.get('warranty_until'):
            data['warranty_until'] = add_months(data['activated_on'], data['warranty_months'])
        if not data.get('warranty_until'):
            self.add_error('warranty_until', 'กรุณาเลือกระยะเวลาหรือกรอกวันสิ้นสุดการรับประกัน')
        return data


class ShopForm(forms.ModelForm):
    class Meta:
        model = Shop
        fields = ['name', 'address', 'phone', 'email', 'logo', 'signature', 'letter_signature', 'warranty_terms', 'letter_name',
                  'contact_phone', 'contact_line', 'contact_tiktok', 'contact_shop', 'is_active']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'address': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'phone': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.TextInput(attrs={'class': 'form-control'}),
            'warranty_terms': forms.Textarea(attrs={'class': 'form-control', 'rows': 5}),
            'letter_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เช่น Namkang Mobile'}),
            'contact_phone': forms.TextInput(attrs={'class': 'form-control'}),
            'contact_line': forms.TextInput(attrs={'class': 'form-control'}),
            'contact_tiktok': forms.TextInput(attrs={'class': 'form-control'}),
            'contact_shop': forms.TextInput(attrs={'class': 'form-control'}),
            # Plain FileInput: the clearable widget asks the private storage for a URL and crashes
            'logo': forms.FileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'signature': forms.FileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'letter_signature': forms.FileInput(attrs={'class': 'form-control', 'accept': 'image/*'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }


# ─── Items posted as parallel arrays ─────────────────────────────────────────

def _dec(s, default='0'):
    try:
        return Decimal(str(s or default).replace(',', '').strip() or default)
    except InvalidOperation:
        return None


def parse_items(post):
    """Rows item_product[] / item_name[] / item_detail[] / item_qty[] / item_price[]; blank rows are dropped."""
    names = post.getlist('item_name')
    products = post.getlist('item_product')
    details = post.getlist('item_detail')
    qtys = post.getlist('item_qty')
    prices = post.getlist('item_price')
    rows, errors = [], []
    for i, name in enumerate(names):
        name = (name or '').strip()
        detail = (details[i] if i < len(details) else '').strip()
        if not name and not detail:
            continue
        if not name:
            errors.append(f'แถวที่ {i + 1}: กรุณาเลือกสินค้า')
            continue
        qty = _dec(qtys[i] if i < len(qtys) else '1', '1')
        price = _dec(prices[i] if i < len(prices) else '0')
        if qty is None or qty < 1 or qty != qty.to_integral_value():
            errors.append(f'แถวที่ {i + 1}: จำนวนต้องเป็นจำนวนเต็มตั้งแต่ 1 ขึ้นไป')
            continue
        qty = qty.to_integral_value()
        if price is None or price < 0:
            errors.append(f'แถวที่ {i + 1}: ราคาไม่ถูกต้อง')
            continue
        pid = (products[i] if i < len(products) else '').strip()
        rows.append({
            'product_id': int(pid) if pid.isdigit() else None, 'product_name': name[:300], 'detail': detail[:300],
            'quantity': qty, 'unit_price': price, 'amount': (qty * price).quantize(Decimal('0.01')), 'sort': i,
        })
    if not rows and not errors:
        errors.append('กรุณาใส่รายการสินค้าอย่างน้อย 1 รายการ')
    return rows, errors


def _save_items(doc, rows):
    doc.items.all().delete()
    valid_ids = set(Product.objects.filter(pk__in=[r['product_id'] for r in rows if r['product_id']])
                    .values_list('pk', flat=True))
    for r in rows:
        if r['product_id'] not in valid_ids:
            r['product_id'] = None
        ShopDocumentItem.objects.create(document=doc, **r)
    recalc_total(doc)
    doc.save(update_fields=['total'])


# ─── Views ───────────────────────────────────────────────────────────────────

@staff_portal_required
def shopdoc_list(request):
    f = {k: request.GET.get(k, '').strip() for k in ('q', 'shop', 'type', 'status', 'user', 'date_from', 'date_to')}
    qs = ShopDocument.objects.select_related('shop', 'created_by', 'printed_by')
    if f['shop']:
        qs = qs.filter(shop_id=f['shop'])
    if f['type']:
        qs = qs.filter(doc_type=f['type'])
    if f['status']:
        qs = qs.filter(status=f['status'])
    if f['user']:
        qs = qs.filter(created_by_id=f['user'])
    if f['date_from']:
        qs = qs.filter(date__gte=f['date_from'])
    if f['date_to']:
        qs = qs.filter(date__lte=f['date_to'])
    if f['q']:
        q = f['q']
        qs = qs.filter(Q(number__icontains=q) | Q(customer_name__icontains=q) | Q(customer_phone__icontains=q)
                       | Q(serial_no__icontains=q) | Q(product_text__icontains=q)
                       | Q(items__product_name__icontains=q) | Q(items__detail__icontains=q)).distinct()
    page = Paginator(qs, PAGE_SIZE).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    return render(request, 'shop_docs/list.html', _ctx(
        request, page=page, params=params.urlencode(), f=f,
        shops=Shop.objects.filter(is_active=True), doc_types=ShopDocument.DOC_TYPES,
        users=User.objects.filter(shop_documents__isnull=False).distinct().order_by('username'),
    ))


def _form_for(doc_type, *args, **kwargs):
    return WarrantyForm(*args, **kwargs) if doc_type == 'WARRANTY' else ShopDocumentForm(*args, **kwargs)


@staff_portal_required
def shopdoc_new(request, kind):
    doc_type = TYPE_SLUGS.get(kind)
    if not doc_type:
        raise Http404
    return _edit(request, ShopDocument(doc_type=doc_type), is_new=True)


@staff_portal_required
def shopdoc_edit(request, pk):
    doc = get_object_or_404(ShopDocument.objects.select_related('shop'), pk=pk)
    return _edit(request, doc, is_new=False)


def _initial_for_new(request, doc):
    """Defaults: today, the first shop; a warranty letter from a receipt copies customer + first item."""
    initial = {'date': timezone.localdate()}
    src = None
    if request.GET.get('from', '').isdigit():
        src = ShopDocument.objects.filter(pk=request.GET['from']).select_related('shop').first()
    shop = src.shop if src else Shop.objects.filter(is_active=True).first()
    if shop:
        initial['shop'] = shop.pk
    if doc.doc_type == 'WARRANTY':
        initial.update({'warranty_type': 'GENERAL', 'warranty_reason': WARRANTY_REASONS['GENERAL'],
                        'warranty_months': 12, 'activated_on': timezone.localdate()})
        if src:
            first = src.items.first()
            initial.update({'customer_name': src.customer_name, 'customer_phone': src.customer_phone,
                            'activated_on': src.date})
            if first:
                initial['product_text'] = first.product_name
                initial['serial_no'] = first.detail.replace('S/N:', '').replace('S/N', '').strip()
    elif shop:
        initial['terms'] = shop.warranty_terms
    return initial, src


def _edit(request, doc, is_new):
    if doc.is_cancelled and request.method == 'POST':
        messages.error(request, 'เอกสารนี้ถูกยกเลิกแล้ว แก้ไขไม่ได้')
        return redirect('staff_shopdoc_edit', pk=doc.pk)
    src = None
    item_errors = []
    if request.method == 'POST':
        form = _form_for(doc.doc_type, request.POST, instance=doc)
        rows = []
        if doc.doc_type != 'WARRANTY':
            rows, item_errors = parse_items(request.POST)
        if form.is_valid() and not item_errors:
            with transaction.atomic():
                obj = form.save(commit=False)
                if is_new:
                    obj.created_by = request.user
                    obj.number = next_number(obj.shop, obj.doc_type, obj.date)
                    if request.POST.get('source', '').isdigit():
                        obj.source = ShopDocument.objects.filter(pk=request.POST['source']).first()
                obj.updated_by = request.user
                obj.save()
                if obj.doc_type != 'WARRANTY':
                    _save_items(obj, rows)
            messages.success(request, f'บันทึก{obj.get_doc_type_display()} {obj.number} แล้ว')
            if request.POST.get('then') == 'pdf':
                return redirect(f"{_url('staff_shopdoc_edit', obj.pk)}?pdf=1")
            return redirect('staff_shopdoc_edit', pk=obj.pk)
        posted_items = _posted_rows(request.POST)
    else:
        initial = {}
        if is_new:
            initial, src = _initial_for_new(request, doc)
        form = _form_for(doc.doc_type, instance=doc, initial=initial)
        posted_items = [] if is_new else list(doc.items.all())
        if is_new and src and doc.doc_type != 'WARRANTY':
            posted_items = list(src.items.all())
    return render(request, 'shop_docs/form.html', _ctx(
        request, form=form, doc=doc, is_new=is_new, items=posted_items, item_errors=item_errors, source=src,
        shops=Shop.objects.filter(is_active=True), periods=WARRANTY_PERIODS,
        reasons_json=_js(WARRANTY_REASONS),
        shop_terms_json=_js({str(s.pk): s.warranty_terms for s in Shop.objects.filter(is_active=True)}),
        open_pdf=request.GET.get('pdf') == '1' and not is_new,
        derived=[] if is_new else list(doc.derived.select_related('shop').order_by('id')),
    ))


def _js(value):
    """JSON safe to inline in a <script> block."""
    return json.dumps(value, ensure_ascii=False).replace('<', '\\u003c')


def _url(name, pk):
    from django.urls import reverse
    return reverse(name, args=[pk])


def _posted_rows(post):
    """Echo the posted item rows back into the form after a validation error."""
    names = post.getlist('item_name')
    rows = []
    for i, name in enumerate(names):
        def g(key):
            v = post.getlist(key)
            return v[i] if i < len(v) else ''
        rows.append({'product_id': g('item_product'), 'product_name': name, 'detail': g('item_detail'),
                     'quantity': g('item_qty'), 'unit_price': g('item_price')})
    return rows


@staff_portal_required
def shopdoc_pdf(request, pk):
    doc = get_object_or_404(ShopDocument.objects.select_related('shop', 'created_by'), pk=pk)
    pdf = render_pdf(request, doc)
    doc.printed_by = request.user
    doc.printed_at = timezone.now()
    doc.print_count += 1
    doc.save(update_fields=['printed_by', 'printed_at', 'print_count'])
    resp = HttpResponse(pdf, content_type='application/pdf')
    disposition = 'attachment' if request.GET.get('dl') else 'inline'
    resp['Content-Disposition'] = f'{disposition}; filename="{doc.number}.pdf"'
    return resp


@staff_portal_required
@require_POST
def shopdoc_cancel(request, pk):
    doc = get_object_or_404(ShopDocument, pk=pk)
    if not doc.is_cancelled:
        doc.status = 'CANCELLED'
        doc.cancelled_by = request.user
        doc.cancelled_at = timezone.now()
        doc.save(update_fields=['status', 'cancelled_by', 'cancelled_at'])
        messages.warning(request, f'ยกเลิก {doc.number} แล้ว')
    return redirect('staff_shopdoc_edit', pk=doc.pk)


@staff_portal_required
@require_POST
def shopdoc_copy(request, pk, kind):
    """Quotation → receipt (or any quotation/receipt → a new one of the same kind)."""
    doc_type = TYPE_SLUGS.get(kind)
    src = get_object_or_404(ShopDocument, pk=pk)
    if doc_type not in ('QUOTATION', 'RECEIPT') or src.is_warranty:
        raise Http404
    new = copy_document(src, doc_type, request.user)
    messages.success(request, f'สร้าง{new.get_doc_type_display()} {new.number} จาก {src.number} แล้ว ตรวจสอบแล้วกดบันทึก')
    return redirect('staff_shopdoc_edit', pk=new.pk)


@staff_portal_required
def shopdoc_products(request):
    q = request.GET.get('q', '').strip()
    qs = Product.objects.filter(is_active=True)
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(sku__icontains=q))
    rows = [{'id': p.pk, 'sku': p.sku, 'name': p.name, 'price': str(p.selling_price or '')}
            for p in qs.order_by('name')[:20]]
    return JsonResponse({'products': rows})


# ─── Shop settings (accounting only) ─────────────────────────────────────────

@accounting_required
def shop_list(request):
    return render(request, 'shop_docs/shops.html', _ctx(request, shops=Shop.objects.all()))


@accounting_required
def shop_edit(request, pk):
    shop = get_object_or_404(Shop, pk=pk)
    if request.method == 'POST':
        form = ShopForm(request.POST, request.FILES, instance=shop)
        if form.is_valid():
            form.save()
            messages.success(request, f'บันทึกร้าน {shop.name} แล้ว')
            return redirect('staff_shopdoc_shops')
    else:
        form = ShopForm(instance=shop)
    return render(request, 'shop_docs/shop_form.html', _ctx(request, form=form, shop=shop))


@staff_portal_required
def shop_image(request, pk, kind):
    shop = get_object_or_404(Shop, pk=pk)
    field = getattr(shop, kind, None) if kind in ('logo', 'signature', 'letter_signature') else None
    if not field:
        raise Http404
    return FileResponse(field.open('rb'), content_type='image/png')
