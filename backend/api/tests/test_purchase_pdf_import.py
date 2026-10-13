from decimal import Decimal
from unittest import mock

import pytest
from django.core.files.base import ContentFile

from api.forms import PurchaseOrderForm
from api.models import ImportLog, PurchaseItem, PurchaseOrder, Vendor
from api.tasks import run_purchase_pdf_import
from api.utils_purchase_pdf import normalize, process_pdf

from .factories import CompanyFactory, ProductFactory, PurchaseOrderFactory, VendorFactory

# Shapes taken from real Gemini output on the client's sample PDFs
WPN = {  # VAT-inclusive unit price, no discount
    "vendor_name": "บริษัท เวลท์แพลนเน็ต จำกัด", "vendor_tax_id": "0105561093958",
    "invoice_number": "HOIV2610-00667", "invoice_date": "2026-10-07",
    "items": [{"description": "Apple iPhone 17 Air 256GB Black", "quantity": 1, "unit_price": 28000.0}],
    "total": 28000.0, "discount": 0.0, "pre_vat_amount": 26168.22, "vat_amount": 1831.78, "net_amount": 28000.0,
}
POWERBUY = {  # VAT-inclusive with line discounts
    "vendor_name": "บริษัท เพาเวอร์บาย จำกัด", "vendor_tax_id": "0105539004352",
    "invoice_number": "CLIE26070015242", "invoice_date": "2026-07-19",
    "items": [
        {"description": "SAMSUNG GALAXY S26 ULTRA BLACK", "quantity": 2, "unit_price": 40900.0},
        {"description": "SAMSUNG GALAXY S26 ULTRA VIOLET", "quantity": 2, "unit_price": 40900.0},
        {"description": "Smart Tag 2 (แถม)", "quantity": 4, "unit_price": 1090.0},
    ],
    "total": 143200.0, "discount": 24760.0, "pre_vat_amount": 133831.78, "vat_amount": 9368.22, "net_amount": 143200.0,
}
SAMSUNG = {  # VAT-exclusive unit price with discount; model returned a list
    "vendor_name": "บริษัท ไทยซัมซุง อิเลคโทรนิคส์ จำกัด", "vendor_tax_id": "0205531003381",
    "invoice_number": "4600097945", "invoice_date": "2026.02.26",
    "items": [{"description": "SM-S948BZVBTHL MOBILE", "quantity": 70, "unit_price": 43831.78}],
    "total": 3068224.72, "discount": 767056.5, "pre_vat_amount": 2301168.22, "vat_amount": 161081.78, "net_amount": 2462250.0,
}
YUUMMAI = {  # VAT-exclusive; Gemini wrongly claimed VAT included
    "vendor_name": "บริษัท ยืมมั้ย (ประเทศไทย) จำกัด (มหาชน)", "vendor_tax_id": "0107567000422",
    "invoice_number": "IA2610070001", "invoice_date": "2026-10-07", "prices_include_vat": True,
    "items": [{"description": "Apple Air Pods 5", "quantity": 1.0, "unit_price": 3973.83}],
    "total": 3973.83, "discount": 0.0, "pre_vat_amount": 3973.83, "vat_amount": 278.17, "net_amount": 4252.0,
}


@pytest.fixture(autouse=True)
def _media_tmp(tmp_path, settings):
    settings.MEDIA_ROOT = str(tmp_path / 'media')


class TestNormalize:
    def test_vat_inclusive(self):
        h = normalize(WPN)
        assert h['tax_include'] is True
        assert h['subtotal'] == Decimal('28000.00')
        assert h['discount_amount'] == Decimal('0.00')
        assert h['total_amount'] == Decimal('28000.00')
        assert str(h['invoice_date']) == '2026-10-07'

    def test_vat_inclusive_with_line_discounts(self):
        h = normalize(POWERBUY)
        assert h['tax_include'] is True
        assert h['subtotal'] == Decimal('167960.00')
        assert h['discount_amount'] == Decimal('24760.00')
        assert h['total_amount'] == Decimal('143200.00')
        assert [i['quantity'] for i in h['items']] == [2, 2, 4]

    def test_vat_exclusive_detected_from_numbers(self):
        h = normalize(YUUMMAI)
        assert h['tax_include'] is False
        assert h['total_amount'] == Decimal('4252.00')

    def test_vat_exclusive_discount_absorbs_rounding(self):
        h = normalize(SAMSUNG)
        assert h['tax_include'] is False
        assert h['subtotal'] - h['discount_amount'] == Decimal('2301168.22')

    def test_missing_invoice_number_rejected(self):
        from api.utils_purchase_pdf import ExtractionError
        with pytest.raises(ExtractionError):
            normalize({**WPN, 'invoice_number': ''})


def _run(company, user, data):
    with mock.patch('api.utils_purchase_pdf.extract_pdf', return_value=data):
        return process_pdf(company, user, b'%PDF-1.4', ContentFile(b'%PDF-1.4', name='x.pdf'))


@pytest.mark.django_db
class TestProcessPdf:
    def test_creates_pending_order_and_vendor(self, company, user):
        result = _run(company, user, POWERBUY)

        assert result['status'] == 'CREATED'
        po = PurchaseOrder.objects.get(pk=result['po_id'])
        assert po.status == 'PENDING_REVIEW'
        assert po.vendor.tax_id == '0105539004352'
        assert po.vendor.company == company
        assert po.vendor_invoice_number == 'CLIE26070015242'
        assert po.total_amount == Decimal('143200.00')
        assert po.purchase_items.count() == 0  # no stock until confirmed
        assert len(po.extracted_data['items']) == 3
        assert po.attachments.count() == 1

    def test_reuses_vendor_by_tax_id(self, company, user):
        existing = VendorFactory(company=company, name='Wealth Planet', tax_id='0105561093958')
        result = _run(company, user, WPN)
        assert PurchaseOrder.objects.get(pk=result['po_id']).vendor == existing
        assert Vendor.objects.filter(tax_id='0105561093958').count() == 1

    def test_duplicate_is_skipped(self, company, user):
        _run(company, user, WPN)
        result = _run(company, user, WPN)
        assert result['status'] == 'DUPLICATE'
        assert PurchaseOrder.objects.filter(vendor_invoice_number='HOIV2610-00667').count() == 1

    def test_same_number_other_company_not_duplicate(self, company, user):
        _run(company, user, WPN)
        assert _run(CompanyFactory(), user, WPN)['status'] == 'CREATED'


@pytest.mark.django_db
class TestImportTask:
    def test_logs_each_file(self, company, user, tmp_path):
        paths = []
        for n in ('a.pdf', 'b.pdf'):
            p = tmp_path / n
            p.write_bytes(b'%PDF-1.4')
            paths.append((str(p), n))
        log = ImportLog.objects.create(user=user, platform='purchase_pdf', filename='2 ไฟล์ PDF')

        with mock.patch('api.utils_purchase_pdf.extract_pdf', side_effect=[WPN, WPN]):
            run_purchase_pdf_import(log.id, paths, company.id, user.id)

        log.refresh_from_db()
        assert log.status == 'COMPLETED_WITH_ERRORS'
        assert [d['status'] for d in log.details] == ['CREATED', 'DUPLICATE']
        assert log.success_count == 1 and log.failed_count == 1
        assert not any((tmp_path / n).exists() for n in ('a.pdf', 'b.pdf'))


def _review_post(po, product, status):
    return {
        'po_number': po.po_number, 'vendor': po.vendor_id, 'order_date': '2026-10-07',
        'purchase_type': 'Transfer', 'company': po.company_id, 'tax_include': 'on', 'tax_percent': '7',
        'discount_amount': '0', 'status': status,
        'purchase_items-TOTAL_FORMS': '1', 'purchase_items-INITIAL_FORMS': '0',
        'purchase_items-MIN_NUM_FORMS': '0', 'purchase_items-MAX_NUM_FORMS': '1000',
        'purchase_items-0-product': product.pk if product else '',
        'purchase_items-0-quantity': '1', 'purchase_items-0-unit_cost': '28000',
    }


@pytest.mark.django_db
class TestReviewFlow:
    def _pending(self, company, user):
        return PurchaseOrder.objects.get(pk=_run(company, user, WPN)['po_id'])

    def test_review_page_shows_pdf_hints(self, auth_client, company, user):
        po = self._pending(company, user)
        html = auth_client.get(f'/purchases/edit/{po.pk}/').content.decode()
        assert 'PDF: Apple iPhone 17 Air 256GB Black' in html
        assert 'value="28000.00"' in html

    def test_confirm_creates_items_and_stock(self, auth_client, company, user):
        po = self._pending(company, user)
        product = ProductFactory(company=company)
        auth_client.post(f'/purchases/edit/{po.pk}/', _review_post(po, product, 'PAID'))

        po.refresh_from_db()
        assert po.status == 'PAID'
        assert PurchaseItem.objects.get(purchase_order=po).remaining_quantity == 1
        assert product.current_stock == 1
        assert po.total_amount == Decimal('28000.00')

    def test_saving_as_pending_is_blocked(self, auth_client, company, user):
        po = self._pending(company, user)
        product = ProductFactory(company=company)
        auth_client.post(f'/purchases/edit/{po.pk}/', _review_post(po, product, 'PENDING_REVIEW'))

        po.refresh_from_db()
        assert po.status == 'PENDING_REVIEW'
        assert po.purchase_items.count() == 0
        assert product.current_stock == 0

    def test_pending_choice_hidden_for_manual_orders(self):
        assert 'PENDING_REVIEW' not in dict(PurchaseOrderForm().fields['status'].choices)
        po = PurchaseOrderFactory(status='PAID')
        assert 'PENDING_REVIEW' not in dict(PurchaseOrderForm(instance=po).fields['status'].choices)


@pytest.mark.django_db
class TestUploadView:
    def test_upload_starts_background_import(self, auth_client, company):
        f1 = ContentFile(b'%PDF-1.4', name='a.pdf')
        f2 = ContentFile(b'%PDF-1.4', name='b.pdf')
        with mock.patch('api.views.threading.Thread') as thread:
            resp = auth_client.post('/purchases/import-pdf/', {'company_id': company.pk, 'pdf_files': [f1, f2]})

        assert resp.status_code == 302
        log = ImportLog.objects.get(platform='purchase_pdf')
        args = thread.call_args.kwargs['args']
        assert args[0] == log.id and len(args[1]) == 2
        thread.return_value.start.assert_called_once()

    def test_page_renders(self, auth_client):
        assert auth_client.get('/purchases/import-pdf/').status_code == 200
