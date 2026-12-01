"""Admin-staff portal: read-only views of purchases and VAT buy/sell data, with downloads."""
from collections import OrderedDict

from django.core.paginator import Paginator
from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.shortcuts import render

from .models import Company, PurchaseOrder, VatOrderBuy, VatOrderBuyItem, VatOrderSaleItem
from .utils_table_export import export_table
from .views_tax_request import staff_portal_required

PAGE_SIZE = 50

# Suppliers that issue tax invoices, as in the accounting VAT pages
VAT_SUPPLIER_Q = Q(supplier_name__iendswith='/kit') | Q(supplier_name__iendswith='/s16')
VAT_STATUS_CHOICES = [('vat_only', 'เฉพาะบริษัท VAT'), ('non_vat', 'ไม่ใช่บริษัท VAT'), ('all', 'ทั้งหมด')]


def _vat_status_filter(qs, vat_status, prefix=''):
    q = Q(**{f'{prefix}supplier_name__iendswith': '/kit'}) | Q(**{f'{prefix}supplier_name__iendswith': '/s16'})
    if vat_status == 'vat_only':
        return qs.filter(q)
    if vat_status == 'non_vat':
        return qs.exclude(q)
    return qs


def _is_vat_supplier(name):
    name = (name or '').lower().rstrip()
    return name.endswith('/kit') or name.endswith('/s16')


def _page(request, qs):
    page = Paginator(qs, PAGE_SIZE).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    return page, params.urlencode()


# ─── 1a. Purchases ───────────────────────────────────────────────────────────

@staff_portal_required
def staff_purchase_list(request):
    f = {k: request.GET.get(k, '').strip() for k in ('q', 'company', 'status', 'date_from', 'date_to')}
    qs = PurchaseOrder.objects.select_related('company', 'vendor').prefetch_related(
        'purchase_items__product', 'attachments').order_by('-order_date', '-id')
    if f['status']:
        qs = qs.filter(status=f['status'])
    else:
        qs = qs.exclude(status='CANCELLED')
    if f['company']:
        qs = qs.filter(company_id=f['company'])
    if f['date_from']:
        qs = qs.filter(order_date__gte=f['date_from'])
    if f['date_to']:
        qs = qs.filter(order_date__lte=f['date_to'])
    if f['q']:
        qs = qs.filter(Q(po_number__icontains=f['q']) | Q(vendor__name__icontains=f['q'])
                       | Q(vendor_invoice_number__icontains=f['q'])
                       | Q(purchase_items__product__name__icontains=f['q'])
                       | Q(purchase_items__product__sku__icontains=f['q'])).distinct()

    fmt = request.GET.get('export')
    if fmt in ('xlsx', 'pdf'):
        headers = [('วันที่', 'c'), ('เลขที่ใบซื้อ', 'l'), ('เลขใบกำกับผู้ขาย', 'l'), ('บริษัท', 'l'), ('ผู้ขาย', 'l'),
                   ('สถานะ', 'c'), ('รหัสสินค้า', 'l'), ('ชื่อสินค้า', 'l'), ('จำนวนซื้อ', 'r'), ('ขายแล้ว', 'r'),
                   ('คงเหลือ', 'r'), ('ราคาทุน/หน่วย', 'r'), ('รวม', 'r'), ('ไฟล์แนบ', 'r')]
        rows = []
        for po in qs:
            head = [po.order_date, po.po_number, po.vendor_invoice_number, po.company.name, po.vendor.name,
                    po.get_status_display()]
            n_files = len(po.attachments.all())
            items = po.purchase_items.all()
            for it in items:
                rows.append(head + [it.product.sku, it.product.name, it.quantity, it.quantity - it.remaining_quantity,
                                    it.remaining_quantity, it.unit_cost, it.total_price, n_files])
            if not items:
                rows.append(head + ['', '', None, None, None, None, po.total_amount, n_files])
        return export_table(request, fmt, 'Purchases', 'สรุปรายการซื้อเข้า', headers, rows)

    page, params = _page(request, qs)
    for po in page:
        po.bought_qty = po.sold_qty = 0
        for it in po.purchase_items.all():
            it.sold_qty = it.quantity - it.remaining_quantity
            po.bought_qty += it.quantity
            po.sold_qty += it.sold_qty
    return render(request, 'staff/purchase_list.html', {
        'page': page, 'params': params, 'f': f,
        'companies': Company.objects.all().order_by('name'),
        'status_choices': PurchaseOrder.STATUS_CHOICES,
    })


# ─── 1b. VAT buy documents ───────────────────────────────────────────────────

def _sold_flag():
    return Exists(VatOrderSaleItem.objects.filter(serial_no=OuterRef('serial_no')))


@staff_portal_required
def staff_vat_buy_summary(request):
    f = {k: request.GET.get(k, '').strip() for k in ('q', 'vat_status', 'date_from', 'date_to')}
    f['vat_status'] = f['vat_status'] or 'vat_only'
    qs = _vat_status_filter(VatOrderBuy.objects.all(), f['vat_status'])
    if f['date_from']:
        qs = qs.filter(date__gte=f['date_from'])
    if f['date_to']:
        qs = qs.filter(date__lte=f['date_to'])
    if f['q']:
        qs = qs.filter(Q(document_no__icontains=f['q']) | Q(items__product_name__icontains=f['q'])
                       | Q(items__serial_no__icontains=f['q'])).distinct()
    qs = qs.annotate(total_buy=Sum('items__purchase_price'), item_count=Count('items')).order_by('-date', '-document_no')

    fmt = request.GET.get('export')
    if fmt in ('xlsx', 'pdf'):
        items = (VatOrderBuyItem.objects.filter(vat_order__in=qs.values('pk')).select_related('vat_order')
                 .annotate(sold=_sold_flag()).order_by('-vat_order__date', 'vat_order__document_no', 'serial_no'))
        headers = [('วันที่', 'c'), ('เลขที่เอกสาร', 'l'), ('ผู้จำหน่าย', 'l'), ('บริษัท VAT', 'c'), ('Serial No', 'l'),
                   ('ชื่อสินค้า', 'l'), ('ราคาซื้อ', 'r'), ('วิธีชำระ(เข้า)', 'l'), ('ธนาคาร(เข้า)', 'l'), ('ขายแล้ว', 'c')]
        rows = [[i.vat_order.date, i.vat_order.document_no, i.vat_order.supplier_name,
                 'VAT' if _is_vat_supplier(i.vat_order.supplier_name) else '-', i.serial_no, i.product_name,
                 i.purchase_price, i.payment_method_in, i.bank_in, 'ขายแล้ว' if i.sold else 'ยังไม่ขาย'] for i in items]
        return export_table(request, fmt, 'VAT_Buy_Summary', 'สรุปเอกสารซื้อ (VAT)', headers, rows)

    totals = qs.aggregate(n_docs=Count('id', distinct=True))
    item_totals = VatOrderBuyItem.objects.filter(vat_order__in=qs.values('pk')).aggregate(
        n_items=Count('id'), total=Sum('purchase_price'))
    page, params = _page(request, qs)
    docs = list(page.object_list)
    items = (VatOrderBuyItem.objects.filter(vat_order__in=docs).annotate(sold=_sold_flag())
             .order_by('serial_no'))
    by_doc = {}
    for it in items:
        by_doc.setdefault(it.vat_order_id, []).append(it)
    for d in docs:
        d.is_vat = _is_vat_supplier(d.supplier_name)
        d.item_list = by_doc.get(d.pk, [])
    return render(request, 'staff/vat_buy_summary.html', {
        'page': page, 'docs': docs, 'params': params, 'f': f, 'vat_status_choices': VAT_STATUS_CHOICES,
        'n_docs': totals['n_docs'], 'n_items': item_totals['n_items'], 'total': item_totals['total'] or 0,
    })


# ─── 2. VAT remaining by product model ───────────────────────────────────────

@staff_portal_required
def staff_vat_stock(request):
    """Per product model: serials bought, sold (serial found in sales) and still in stock."""
    f = {k: request.GET.get(k, '').strip() for k in ('q', 'vat_status', 'stock')}
    f['vat_status'] = f['vat_status'] or 'vat_only'
    items = _vat_status_filter(VatOrderBuyItem.objects.all(), f['vat_status'], prefix='vat_order__')
    if f['q']:
        items = items.filter(Q(product_name__icontains=f['q']) | Q(serial_no__icontains=f['q']))
    items = (items.select_related('vat_order').annotate(sold=_sold_flag())
             .order_by('product_name', 'vat_order__date', 'serial_no'))

    models = OrderedDict()
    for it in items:
        name = it.product_name.strip()
        m = models.setdefault(name, {'name': name, 'bought': 0, 'sold': 0, 'remaining': [], 'cost': 0})
        m['bought'] += 1
        if it.sold:
            m['sold'] += 1
        else:
            m['remaining'].append(it)
            m['cost'] += it.purchase_price
    rows = list(models.values())
    n_with = sum(1 for m in rows if m['remaining'])
    if f['stock'] == 'has':
        rows = [m for m in rows if m['remaining']]
    elif f['stock'] == 'none':
        rows = [m for m in rows if not m['remaining']]
    # Models still holding VAT stock first
    rows.sort(key=lambda m: (not m['remaining'], m['name'].lower()))
    return render(request, 'staff/vat_stock.html', {
        'rows': rows, 'f': f, 'vat_status_choices': VAT_STATUS_CHOICES,
        'n_models': len(models), 'n_with': n_with, 'n_without': len(models) - n_with,
        'n_remaining': sum(len(m['remaining']) for m in models.values()),
    })
