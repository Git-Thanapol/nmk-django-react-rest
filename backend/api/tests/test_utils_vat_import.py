from io import BytesIO

import openpyxl
import pytest

from api.models import VatOrderBuy, VatOrderBuyItem
from api.utils_vat_import import process_vat_buy_import


def _buy_report(header, rows):
    """Build a POS 'Serial No' buy report in memory (title rows, date row, header row, data)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([None, None, None, 'WavePhone'])
    ws.append([None, None, None, 'รายงานสรุปการซื้อสินค้ามี Serial No ประจำวัน'])
    ws.append(['วันที่', '11/10/2569'])
    ws.append(header)
    for r in rows:
        ws.append(r)
    ws.append(['รวมทั้งหมด', len(rows), 'รายการ'])
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


@pytest.mark.django_db
class TestVatBuyImport:
    def test_original_layout(self):
        header = ['Serial No', None, 'ชื่อสินค้า', None, 'หน่วย', 'เลขที่เอกสาร', None, None, 'ชื่อผู้จำหน่าย', None, 'ราคาซื้อ']
        rows = [['SN-A1', None, 'iPhone 17', None, 'เครื่อง', 'CSD-001', None, None, 'Vendor A', None, 31500]]
        result = process_vat_buy_import(_buy_report(header, rows))

        assert result['success'] == 1, result
        item = VatOrderBuyItem.objects.get(serial_no='SN-A1')
        assert item.vat_order.document_no == 'CSD-001'
        assert item.unit == 'เครื่อง'
        assert item.purchase_price == 31500

    def test_shifted_layout_uses_header_names(self):
        # Daily "Serial No" report: every column after ชื่อสินค้า is one position left
        header = ['Serial No', None, 'ชื่อสินค้า', 'หน่วย', 'เลขที่เอกสาร', None, None, 'ชื่อผู้จำหน่าย', None, 'ราคาซื้อ']
        rows = [
            [356817110648174, None, 'S25 Ultra 12/256GB Titanium', 'เครื่อง', 'CSD-691011003', None, None, 'K เก่ง Samsung', None, 24500],
            [None, None, 'Black', None, None, None, None, None, None, None],
        ]
        result = process_vat_buy_import(_buy_report(header, rows))

        assert result['success'] == 1, result
        item = VatOrderBuyItem.objects.get(serial_no='356817110648174')
        assert item.product_name == 'S25 Ultra 12/256GB Titanium Black'
        assert item.unit == 'เครื่อง'
        assert item.purchase_price == 24500
        order = VatOrderBuy.objects.get(document_no='CSD-691011003')
        assert order.supplier_name == 'K เก่ง Samsung'
        assert str(order.date) == '2026-10-11'
