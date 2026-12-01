"""Link online sale lines to the stock item actually shipped, with a log that undo can reverse."""
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from .models import Invoice, InvoiceItem, Product, PurchaseItem, StockMatchLog

# Platform wording for a finished order (TikTok, Shopee, Lazada; 'COMPLETED' is Amaze's parcel status)
COMPLETE_STATUSES = ('เสร็จสมบูรณ์', 'สำเร็จแล้ว', 'delivered', 'confirmed', 'COMPLETED')
COMPLETE_PREFIX = 'ผู้ซื้อได้รับสินค้าแล้ว'


class MatchError(Exception):
    pass


def open_lines():
    """Lines of completed online orders whose tax invoice is not issued yet."""
    complete = Q(invoice__platform_order_status__in=COMPLETE_STATUSES) | Q(
        invoice__platform_order_status__startswith=COMPLETE_PREFIX)
    return (InvoiceItem.objects.filter(complete, deposit_invoice__isnull=True)
            .exclude(invoice__platform_name='')
            .filter(invoice__status='UNPRINTED', invoice__is_printed=False, invoice__tax_invoice_requested=False))


def usable_batches(product):
    """Batches stock may be taken from, oldest first (FIFO)."""
    return (PurchaseItem.objects.filter(product=product)
            .exclude(purchase_order__status__in=('CANCELLED', 'PENDING_REVIEW'))
            .order_by('purchase_order__order_date', 'id'))


def line_net(item):
    """The line's share of the order total after the order discount."""
    inv = item.invoice
    if not inv.subtotal:
        return item.total_price
    return (item.total_price * inv.grand_total / inv.subtotal).quantize(Decimal('0.01'))


def match_lines(item_ids, product_id, reason, note, user):
    """Link every line to the product, cutting stock from the oldest batch that covers the line."""
    note = (note or '').strip()
    if reason not in dict(StockMatchLog.REASON_CHOICES):
        raise MatchError('กรุณาเลือกเหตุผล')
    if reason in StockMatchLog.NOTE_REQUIRED and not note:
        raise MatchError('เหตุผลนี้ต้องระบุหมายเหตุ เช่น วันที่/ข้อความในแชท')
    if not item_ids:
        raise MatchError('กรุณาเลือกรายการบิลทางซ้าย')

    with transaction.atomic():
        product = Product.objects.filter(pk=product_id).first()
        if not product:
            raise MatchError('กรุณาเลือกสินค้าจากสต็อกทางขวา')
        items = list(open_lines().filter(pk__in=item_ids).select_related('invoice')
                     .select_for_update(of=('self',)).order_by('invoice__invoice_date', 'id'))
        if len(items) != len(set(item_ids)):
            raise MatchError('บางรายการไม่อยู่ในสถานะที่จับคู่ได้แล้ว กรุณาโหลดหน้าใหม่')
        if len({(i.item_name or '').strip() for i in items}) > 1:
            raise MatchError('เลือกหลายรายการพร้อมกันได้เฉพาะรายการที่ชื่อสินค้าในแพลตฟอร์มเหมือนกัน')
        if any(i.invoice.company_id != product.company_id for i in items):
            raise MatchError('สินค้านี้เป็นสต็อกของบริษัทอื่น')

        logs = []
        for item in items:
            # The line gives back what it held before
            if item.purchase_item_id:
                PurchaseItem.objects.filter(pk=item.purchase_item_id).update(
                    remaining_quantity=F('remaining_quantity') + item.quantity)
            batch = (usable_batches(product).select_for_update()
                     .filter(remaining_quantity__gte=item.quantity).first())
            if not batch:
                raise MatchError(f'สต็อก {product.sku} ไม่พอสำหรับบิล {item.invoice.invoice_number} '
                                 f'(ต้องการ {item.quantity} ชิ้นจาก batch เดียว)')
            if batch.unit_cost * item.quantity > line_net(item) and not note:
                raise MatchError(f'ต้นทุน {product.sku} สูงกว่ายอดขายสุทธิของบิล {item.invoice.invoice_number} '
                                 f'กรุณาตรวจสอบว่าเป็นสินค้าที่จัดส่งจริง และระบุหมายเหตุ')
            PurchaseItem.objects.filter(pk=batch.pk).update(remaining_quantity=F('remaining_quantity') - item.quantity)
            # .update(): prices and the order totals stay as imported
            InvoiceItem.objects.filter(pk=item.pk).update(product=product, purchase_item=batch)
            logs.append(StockMatchLog(
                invoice=item.invoice, invoice_item=item, platform_sku=item.sku, platform_item_name=item.item_name,
                quantity=item.quantity, old_product_id=item.product_id, old_purchase_item_id=item.purchase_item_id,
                new_product=product, new_purchase_item=batch, unit_cost=batch.unit_cost,
                reason=reason, note=note, created_by=user))
        StockMatchLog.objects.bulk_create(logs)
    return len(logs)


def undo_match(log_id, user):
    """Put the line back as it was before this match and return the stock."""
    with transaction.atomic():
        log = StockMatchLog.objects.select_for_update().select_related('invoice').filter(pk=log_id).first()
        if not log or log.undone_at:
            raise MatchError('รายการนี้ถูกยกเลิกไปแล้ว')
        item = InvoiceItem.objects.select_for_update().filter(pk=log.invoice_item_id).first()
        later = StockMatchLog.objects.filter(invoice_item_id=log.invoice_item_id, undone_at__isnull=True,
                                             id__gt=log.id).exists()
        if (not item or later or item.purchase_item_id != log.new_purchase_item_id
                or item.quantity != log.quantity):
            raise MatchError('รายการบิลถูกแก้ไขหลังจับคู่ ยกเลิกได้เฉพาะการจับคู่ล่าสุด')
        inv = Invoice.objects.get(pk=log.invoice_id)
        if inv.is_printed or inv.status != 'UNPRINTED':
            raise MatchError('บิลนี้ออกเอกสารแล้ว ยกเลิกการจับคู่ไม่ได้')

        PurchaseItem.objects.filter(pk=log.new_purchase_item_id).update(
            remaining_quantity=F('remaining_quantity') + log.quantity)
        if log.old_purchase_item_id:
            n = PurchaseItem.objects.filter(pk=log.old_purchase_item_id, remaining_quantity__gte=log.quantity).update(
                remaining_quantity=F('remaining_quantity') - log.quantity)
            if not n:
                raise MatchError('สต็อกเดิมของรายการนี้ไม่พอให้คืนกลับ')
        InvoiceItem.objects.filter(pk=item.pk).update(product_id=log.old_product_id,
                                                      purchase_item_id=log.old_purchase_item_id)
        log.undone_at = timezone.now()
        log.undone_by = user
        log.save(update_fields=['undone_at', 'undone_by'])
