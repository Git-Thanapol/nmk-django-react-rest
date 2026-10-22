"""Stock matching: link online sale lines to the stock item actually shipped."""
from collections import OrderedDict

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .models import Company, PurchaseItem, StockMatchLog
from .utils_stock_match import MatchError, line_net, match_lines, open_lines, undo_match
from .views_tax_request import accounting_required

PAGE_SIZE = 50
LINK_CHOICES = [('unlinked', 'ยังไม่ผูกสต็อก'), ('linked', 'ผูกสต็อกแล้ว'), ('all', 'ทั้งหมด')]


def _stock(company, q):
    """Products with stock left: total remaining, FIFO cost (next batch out) and every batch."""
    batches = (PurchaseItem.objects.filter(remaining_quantity__gt=0)
               .exclude(purchase_order__status__in=('CANCELLED', 'PENDING_REVIEW'))
               .select_related('product', 'purchase_order')
               .order_by('product__name', 'purchase_order__order_date', 'id'))
    if company:
        batches = batches.filter(product__company_id=company)
    if q:
        batches = batches.filter(Q(product__name__icontains=q) | Q(product__sku__icontains=q))
    products = OrderedDict()
    for b in batches:
        p = products.setdefault(b.product_id, {'product': b.product, 'remaining': 0, 'batches': []})
        p['remaining'] += b.remaining_quantity
        p['batches'].append(b)
    for p in products.values():
        p['fifo_cost'] = p['batches'][0].unit_cost
    return list(products.values())


@accounting_required
def stock_match(request):
    if request.method == 'POST':
        try:
            n = match_lines([int(x) for x in request.POST.getlist('lines') if x.isdigit()],
                            request.POST.get('product'), request.POST.get('reason'), request.POST.get('note'),
                            request.user)
            messages.success(request, f'จับคู่และอัปเดตบิลแล้ว {n} รายการ — ตัดสต็อกตาม FIFO')
        except MatchError as e:
            messages.error(request, str(e))
        return redirect(f"{request.path}?{request.POST.get('back', '')}")

    f = {k: request.GET.get(k, '').strip() for k in ('q', 'platform', 'company', 'date_from', 'date_to', 'link', 'sq')}
    f['link'] = f['link'] or 'unlinked'
    lines = open_lines().select_related('invoice', 'product', 'purchase_item').annotate(
        n_logs=Count('stock_match_logs'))
    if f['link'] == 'unlinked':
        lines = lines.filter(purchase_item__isnull=True)
    elif f['link'] == 'linked':
        lines = lines.filter(purchase_item__isnull=False)
    if f['platform']:
        lines = lines.filter(invoice__platform_name=f['platform'])
    if f['company']:
        lines = lines.filter(invoice__company_id=f['company'])
    if f['date_from']:
        lines = lines.filter(invoice__invoice_date__gte=f['date_from'])
    if f['date_to']:
        lines = lines.filter(invoice__invoice_date__lte=f['date_to'])
    if f['q']:
        lines = lines.filter(Q(invoice__invoice_number__icontains=f['q']) | Q(invoice__platform_order_id__icontains=f['q'])
                             | Q(item_name__icontains=f['q']) | Q(sku__icontains=f['q']))
    lines = lines.order_by('-invoice__invoice_date', 'invoice_id', 'id')

    page = Paginator(lines, PAGE_SIZE).get_page(request.GET.get('page'))
    for it in page:
        it.net = line_net(it)
    params = request.GET.copy()
    params.pop('page', None)
    return render(request, 'stock_match/match.html', {
        'page': page, 'f': f, 'params': params.urlencode(), 'back': request.GET.urlencode(),
        'stock': _stock(f['company'], f['sq']),
        'companies': Company.objects.filter(is_active=True).order_by('name'),
        'platforms': open_lines().values_list('invoice__platform_name', flat=True).distinct().order_by(
            'invoice__platform_name'),
        'link_choices': LINK_CHOICES, 'reasons': StockMatchLog.REASON_CHOICES,
        'note_required': StockMatchLog.NOTE_REQUIRED,
    })


@accounting_required
def stock_match_history(request):
    q = request.GET.get('q', '').strip()
    logs = StockMatchLog.objects.select_related('invoice', 'new_product', 'old_product', 'new_purchase_item__purchase_order',
                                                'created_by', 'undone_by')
    if q:
        logs = logs.filter(Q(invoice__invoice_number__icontains=q) | Q(invoice__platform_order_id__icontains=q)
                           | Q(new_product__sku__icontains=q) | Q(platform_item_name__icontains=q))
    page = Paginator(logs, PAGE_SIZE).get_page(request.GET.get('page'))
    return render(request, 'stock_match/history.html', {'page': page, 'q': q})


@accounting_required
@require_POST
def stock_match_undo(request, pk):
    try:
        undo_match(pk, request.user)
        messages.success(request, 'ยกเลิกการจับคู่แล้ว — คืนสต็อกเรียบร้อย')
    except MatchError as e:
        messages.error(request, str(e))
    return redirect('stock_match_history')
