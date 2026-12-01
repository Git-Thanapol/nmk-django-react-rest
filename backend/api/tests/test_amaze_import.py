"""
Amaze platform import (ticket #31): the sales_order_report export becomes RECEIPT documents.

Client decisions: status = Parcel status, document date = Paid date, cancelled orders are imported too,
product key = Seller SKU ID (the SKU name is shared by every storage variant).
"""
from decimal import Decimal
from unittest.mock import patch

import pandas as pd
import pytest

from api.models import ImportLog, Invoice
from api.utils_processors import process_amaze_orders

from .factories import CompanyFactory, ProductAliasFactory, ProductFactory, UserFactory


def _amaze_raw_df():
    """Two orders: one with two lines (voucher applied), one cancelled single line without tracking."""
    return pd.DataFrame({
        'Seller name': ['Namkangmobile'] * 3,
        'Amaze order number': ['26100701014AVRTO', '26100701014AVRTO', '26100101014VSNMF'],
        'Seller order number': ['AMZ-ORD1', 'AMZ-ORD1', 'AMZ-ORD2'],
        'Seller SKU ID': ['3518547308-5', '8312038082-10', '8312038082-4'],
        'SKU name': ['iPhone 17 promax (256GB,512GB,1TB,2TB)', 'iPhone 16 Plus (128GB,256GB,512GB)',
                     'iPhone 16 Plus (128GB,256GB,512GB)'],
        'Paid date': ['2026-10-07 07:35:40.521000', '2026-10-07 07:35:40.521000', '2026-10-01 11:35:18.14'],
        'Shipped date and time': ['2026-10-08 20:11:20.733', '2026-10-08 20:11:20.733', None],
        'Order status': ['ORDER_DONE', 'ORDER_DONE', 'ORDER_CANCEL'],
        'Parcel status': ['COMPLETED', 'COMPLETED', 'CANCELED'],
        'Order_original_price [THB]': ['37100', '7105', '32990'],
        'Qty': ['1', '1', '1'],
        'Seller discount voucher': ['1855', '355.25', '0'],
        'Cost after discount from voucher by Seller': ['35245', '6749.75', '32990'],
        'Last mile tracking number': ['ANLKEX00549701', 'ANLKEX00549701', None],
        'Receiver name': ['คุณ โอ๋ pm', 'คุณ โอ๋ pm', 'สหพัฒน์ ทองอ่อน'],
        'Phone number': ['0645242899', '0645242899', '0846958015'],
        'Address': ['115 ซอย เพชรเกษม 22/1, กรุงเทพมหานคร, ภาษีเจริญ, '] * 2 + ['224/17 หมู่บ้านพฤกษาวิลล์ 1, ปทุมธานี, ลำลูกกา, '],
        'Zip code': ['10160', '10160', '12130'],
        'Full address': [None, None, None],
        'Billing Address': [None, None, None],
        'Billing Phone number': [None, None, None],
    })


def _run(df):
    with patch('api.utils_processors.load_data', return_value=df):
        return process_amaze_orders('fake_path.xlsx')


class TestProcessAmazeOrders:
    def test_header_and_item_columns(self):
        headers, items = _run(_amaze_raw_df())
        for col in ['order_id', 'order_status', 'subtotal', 'total_amount', 'recipient', 'phone', 'address',
                    'tracking_no', 'shipped_date', 'warehouse']:
            assert col in headers.columns, col
        for col in ['order_id', 'sku', 'item_name', 'quantity', 'unit_price']:
            assert col in items.columns, col

    def test_one_header_per_order_with_summed_prices(self):
        headers, items = _run(_amaze_raw_df())
        assert len(headers) == 2
        assert len(items) == 3
        order = headers.set_index('order_id').loc['26100701014AVRTO']
        assert order['subtotal'] == 37100 + 7105
        assert order['total_amount'] == 35245 + 6749.75
        assert order['order_status'] == 'COMPLETED'
        assert order['tracking_no'] == 'ANLKEX00549701'

    def test_document_date_is_the_paid_date(self):
        headers, _ = _run(_amaze_raw_df())
        dates = headers.set_index('order_id')['shipped_date']
        assert dates['26100701014AVRTO'] == pd.Timestamp('2026-10-07 07:35:40.521')
        # The cancelled order was never shipped, but its paid date is still parsed
        assert dates['26100101014VSNMF'] == pd.Timestamp('2026-10-01 11:35:18.14')

    def test_address_includes_zip_code(self):
        headers, _ = _run(_amaze_raw_df())
        order = headers.set_index('order_id').loc['26100101014VSNMF']
        assert order['address'] == '224/17 หมู่บ้านพฤกษาวิลล์ 1, ปทุมธานี, ลำลูกกา, 12130'
        assert order['recipient'] == 'สหพัฒน์ ทองอ่อน'
        assert order['phone'] == '0846958015'

    def test_cancelled_order_is_kept_with_its_parcel_status(self):
        headers, _ = _run(_amaze_raw_df())
        order = headers.set_index('order_id').loc['26100101014VSNMF']
        assert order['order_status'] == 'CANCELED'
        assert order['subtotal'] == 32990
        assert order['total_amount'] == 32990

    def test_item_key_is_seller_sku_id_and_name_is_sku_name(self):
        _, items = _run(_amaze_raw_df())
        line = items[items['sku'] == '8312038082-10'].iloc[0]
        assert line['item_name'] == 'iPhone 16 Plus (128GB,256GB,512GB)'
        assert line['quantity'] == 1
        assert line['unit_price'] == 7105

    def test_net_falls_back_to_original_minus_voucher(self):
        df = _amaze_raw_df().drop(columns=['Cost after discount from voucher by Seller'])
        headers, _ = _run(df)
        order = headers.set_index('order_id').loc['26100701014AVRTO']
        assert order['total_amount'] == pytest.approx(44205 - 2210.25)

    def test_missing_parcel_status_falls_back_to_order_status(self):
        df = _amaze_raw_df()
        df.loc[2, 'Parcel status'] = None
        headers, _ = _run(df)
        statuses = headers.set_index('order_id')['order_status']
        assert statuses['26100101014VSNMF'] == 'ORDER_CANCEL'
        assert statuses['26100701014AVRTO'] == 'COMPLETED'

    def test_other_platform_file_is_rejected(self):
        with pytest.raises(ValueError, match='order_id'):
            _run(pd.DataFrame({'Order ID': ['TT-1'], 'Product Name': ['x']}))


@pytest.mark.django_db
class TestAmazeImportTask:
    def test_background_import_creates_receipts_from_an_xlsx(self, tmp_path):
        from api.tasks import run_import_background

        company = CompanyFactory()
        user = UserFactory()
        product = ProductFactory(company=company)
        ProductAliasFactory(external_key='8312038082-10', product=product)
        path = tmp_path / 'sales_order_report.xlsx'
        _amaze_raw_df().to_excel(path, index=False)
        log = ImportLog.objects.create(user=user, platform='amaze', filename=path.name)

        with patch('api.utils_tax_request.rematch_open_requests'):
            run_import_background(log.id, str(path), company.id, user.id, 'amaze')

        log.refresh_from_db()
        assert log.status == 'COMPLETED', log.status
        assert log.success_count == 2

        inv = Invoice.objects.get(invoice_number='26100701014AVRTO')
        assert inv.platform_name == 'Amaze'
        assert inv.doc_type == 'RECEIPT'
        assert inv.invoice_date.isoformat() == '2026-10-07'
        assert inv.subtotal == Decimal('44205.00')
        assert inv.grand_total == Decimal('41994.75')
        assert inv.discount_amount == Decimal('2210.25')
        assert inv.platform_order_status == 'COMPLETED'
        assert inv.platform_tracking_number == 'ANLKEX00549701'
        assert inv.recipient_name == 'คุณ โอ๋ pm'
        assert inv.recipient_address.endswith('10160')
        items = {i.sku: i for i in inv.invoice_items.all()}
        assert set(items) == {'3518547308-5', '8312038082-10'}
        # The alias on the Seller SKU ID links the line to the product; the other line waits for mapping
        assert items['8312038082-10'].product == product
        assert items['8312038082-10'].item_name == 'iPhone 16 Plus (128GB,256GB,512GB)'
        assert items['3518547308-5'].product is None

        cancelled = Invoice.objects.get(invoice_number='26100101014VSNMF')
        assert cancelled.platform_order_status == 'CANCELED'
        assert cancelled.invoice_date.isoformat() == '2026-10-01'
        assert cancelled.platform_tracking_number == ''

    def test_completed_amaze_orders_show_up_for_stock_matching(self):
        from api.utils_stock_match import open_lines
        from .factories import InvoiceFactory, InvoiceItemFactory

        done = InvoiceFactory(platform_name='Amaze', platform_order_status='COMPLETED', status='UNPRINTED')
        cancelled = InvoiceFactory(platform_name='Amaze', platform_order_status='CANCELED', status='UNPRINTED')
        InvoiceItemFactory(invoice=done)
        InvoiceItemFactory(invoice=cancelled)

        assert list(open_lines().values_list('invoice_id', flat=True)) == [done.id]
