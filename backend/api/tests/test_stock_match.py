"""Stock matching (ticket #19): link online sale lines to the stock item actually shipped."""
import datetime
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group

from api.models import InvoiceItem, PurchaseItem, StockMatchLog
from api.utils_tax_request import STAFF_GROUP

from .factories import InvoiceFactory, ProductFactory, PurchaseItemFactory, PurchaseOrderFactory, UserFactory

pytestmark = pytest.mark.django_db
URL = '/invoices/stock-matching/'


@pytest.fixture
def product(company):
    return ProductFactory(company=company, sku='ZF8', name='SAMSUNG Z FLIP8')


@pytest.fixture
def batches(product):
    old = PurchaseItemFactory(purchase_order=PurchaseOrderFactory(company=product.company, order_date=datetime.date(2026, 9, 1)),
                              product=product, quantity=1, unit_cost=Decimal('20000'))
    new = PurchaseItemFactory(purchase_order=PurchaseOrderFactory(company=product.company, order_date=datetime.date(2026, 10, 1)),
                              product=product, quantity=5, unit_cost=Decimal('21000'))
    return old, new


def _line(company, name='Galaxy Flip ลิงก์รวม', qty=1, price='30000', status='เสร็จสมบูรณ์', **inv):
    invoice = InvoiceFactory(company=company, platform_name='TikTok Shop', platform_order_status=status,
                             platform_order_id=f'58{InvoiceItem.objects.count():06d}', **inv)
    item = InvoiceItem(invoice=invoice, sku='X-1', item_name=name, quantity=qty, unit_price=Decimal(price))
    item.save()
    return item


def _match(client, lines, product, reason='AS_SHIPPED', note=''):
    return client.post(URL, {'lines': [i.pk for i in lines], 'product': product.pk, 'reason': reason, 'note': note})


def _remaining(b):
    b.refresh_from_db()
    return b.remaining_quantity


class TestList:
    def test_only_completed_without_tax_invoice(self, auth_client, company):
        keep = _line(company, name='KEEP')
        _line(company, name='CANCELLED-ORDER', status='ยกเลิกแล้ว')
        _line(company, name='REQUESTED', tax_invoice_requested=True)
        _line(company, name='PRINTED', is_printed=True)
        shopee = _line(company, name='SHOPEE-DONE', status='ผู้ซื้อได้รับสินค้าแล้ว โปรดทราบว่า...')
        body = auth_client.get(URL).content.decode()
        assert 'KEEP' in body and 'SHOPEE-DONE' in body
        assert 'CANCELLED-ORDER' not in body and 'REQUESTED' not in body and 'PRINTED' not in body
        assert keep and shopee

    def test_stock_panel_shows_fifo_cost(self, auth_client, company, batches):
        body = auth_client.get(URL).content.decode()
        assert 'ZF8' in body and '20,000.00' in body

    def test_shows_count_not_sum_of_selected(self, auth_client, company, batches):
        _line(company)
        body = auth_client.get(URL).content.decode()
        assert 'id="n-lines"' in body and 'ยอดรวมที่เลือก' not in body

    def test_admin_staff_blocked(self, client):
        u = UserFactory()
        u.groups.add(Group.objects.get(name=STAFF_GROUP))
        client.force_login(u)
        assert client.get(URL).status_code in (302, 403)


class TestMatch:
    def test_fifo_cut_and_log(self, auth_client, user, company, batches):
        old, new = batches
        line = _line(company)
        totals = (line.invoice.subtotal, line.invoice.grand_total)
        _match(auth_client, [line], old.product)
        line.refresh_from_db()
        assert line.purchase_item == old and line.product == old.product
        assert _remaining(old) == 0 and _remaining(new) == 5
        log = StockMatchLog.objects.get()
        assert log.platform_item_name == 'Galaxy Flip ลิงก์รวม' and log.created_by == user and log.unit_cost == 20000
        # Platform name and order totals stay as imported
        assert line.item_name == 'Galaxy Flip ลิงก์รวม'
        line.invoice.refresh_from_db()
        assert (line.invoice.subtotal, line.invoice.grand_total) == totals

    def test_bulk_same_platform_item(self, auth_client, company, batches):
        old, new = batches
        a, b = _line(company), _line(company)
        _match(auth_client, [a, b], old.product)
        assert _remaining(old) == 0 and _remaining(new) == 4
        assert StockMatchLog.objects.count() == 2

    def test_bulk_different_items_refused(self, auth_client, company, batches):
        a, b = _line(company, name='A'), _line(company, name='B')
        _match(auth_client, [a, b], batches[0].product)
        assert not StockMatchLog.objects.exists() and _remaining(batches[0]) == 1

    def test_chat_change_needs_note(self, auth_client, company, batches):
        line = _line(company)
        _match(auth_client, [line], batches[0].product, reason='CHAT_CHANGE')
        assert not StockMatchLog.objects.exists()
        _match(auth_client, [line], batches[0].product, reason='CHAT_CHANGE', note='แชท 12/10 ขอสีดำ')
        assert StockMatchLog.objects.get().note == 'แชท 12/10 ขอสีดำ'

    def test_cost_above_sale_needs_note(self, auth_client, company, batches):
        line = _line(company, price='9700')
        _match(auth_client, [line], batches[0].product)
        assert not StockMatchLog.objects.exists() and _remaining(batches[0]) == 1
        _match(auth_client, [line], batches[0].product, note='IMEI 3512 ส่งจริงตามใบแพ็ค')
        assert StockMatchLog.objects.count() == 1

    def test_not_enough_stock(self, auth_client, company, batches):
        line = _line(company, qty=6)
        _match(auth_client, [line], batches[0].product)
        assert not StockMatchLog.objects.exists() and _remaining(batches[1]) == 5

    def test_other_company_stock_refused(self, auth_client, company, batches):
        line = _line(InvoiceFactory().company)
        _match(auth_client, [line], batches[0].product)
        assert not StockMatchLog.objects.exists()

    def test_rematch_returns_old_stock(self, auth_client, company, batches):
        old, new = batches
        other = ProductFactory(company=company, sku='S25')
        b2 = PurchaseItemFactory(purchase_order=PurchaseOrderFactory(company=company), product=other, quantity=1,
                                 unit_cost=Decimal('15000'))
        line = _line(company)
        _match(auth_client, [line], old.product)
        _match(auth_client, [line], other, reason='CHAT_CHANGE', note='เปลี่ยนรุ่น')
        assert _remaining(old) == 1 and _remaining(b2) == 0
        assert StockMatchLog.objects.first().old_product == old.product


class TestUndo:
    def test_undo_restores(self, auth_client, user, company, batches):
        old = batches[0]
        line = _line(company)
        _match(auth_client, [line], old.product)
        log = StockMatchLog.objects.get()
        auth_client.post(f'{URL}undo/{log.pk}/')
        line.refresh_from_db()
        log.refresh_from_db()
        assert line.purchase_item is None and line.product is None and _remaining(old) == 1
        assert log.undone_by == user and log.undone_at
        # A second undo does nothing
        auth_client.post(f'{URL}undo/{log.pk}/')
        assert _remaining(old) == 1

    def test_undo_only_latest(self, auth_client, company, batches):
        old = batches[0]
        other = ProductFactory(company=company, sku='S25')
        PurchaseItemFactory(purchase_order=PurchaseOrderFactory(company=company), product=other, quantity=1,
                            unit_cost=Decimal('15000'))
        line = _line(company)
        _match(auth_client, [line], old.product)
        _match(auth_client, [line], other, note='x', reason='OTHER')
        first = StockMatchLog.objects.order_by('id').first()
        auth_client.post(f'{URL}undo/{first.pk}/')
        first.refresh_from_db()
        assert first.undone_at is None

    def test_undo_blocked_after_printing(self, auth_client, company, batches):
        line = _line(company)
        _match(auth_client, [line], batches[0].product)
        line.invoice.__class__.objects.filter(pk=line.invoice_id).update(is_printed=True, status='BILLED')
        auth_client.post(f'{URL}undo/{StockMatchLog.objects.get().pk}/')
        assert StockMatchLog.objects.get().undone_at is None and _remaining(batches[0]) == 0

    def test_history_page(self, auth_client, company, batches):
        _match(auth_client, [_line(company)], batches[0].product)
        body = auth_client.get(f'{URL}history/').content.decode()
        assert 'Galaxy Flip ลิงก์รวม' in body and 'ZF8' in body and 'ผูกสินค้าตามที่จัดส่งจริง' in body
