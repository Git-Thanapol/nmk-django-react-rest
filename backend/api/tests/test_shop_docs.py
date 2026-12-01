"""Shop-front documents (ticket #25): numbering, quotation → receipt, warranty letter, PDF, access."""
from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from api.models import Shop, ShopDocument
from api.utils_shop_docs import add_months, next_number, number_prefix
from api.utils_tax_request import STAFF_GROUP
from .factories import ProductFactory, UserFactory


@pytest.fixture
def shop(db):
    return Shop.objects.get(code='namkang')


@pytest.fixture
def sim(db):
    return Shop.objects.get(code='sim1')


@pytest.fixture
def staff_client(client, db):
    u = UserFactory()
    u.groups.add(Group.objects.get(name=STAFF_GROUP))
    client.force_login(u)
    return client


def _items(*rows):
    """rows of (product_id, name, detail, qty, price) → POST data lists."""
    data = {'item_product': [], 'item_name': [], 'item_detail': [], 'item_qty': [], 'item_price': []}
    for pid, name, detail, qty, price in rows:
        data['item_product'].append(str(pid or ''))
        data['item_name'].append(name)
        data['item_detail'].append(detail)
        data['item_qty'].append(str(qty))
        data['item_price'].append(str(price))
    return data


def _post_doc(client, kind, shop, **extra):
    data = {'shop': shop.pk, 'date': '2026-05-26', 'customer_name': 'K.ARM', 'customer_phone': '081',
            'customer_address': '', 'payment_note': '', 'terms': shop.warranty_terms, 'remark': ''}
    data.update(_items((None, 'APPLE IPAD (11TH GENERATION) WIFI 128 GB', '', 78, 12200),
                       (None, 'APPLE IPHONE 17 PRO MAX 256 GB', 'S/N: GTDG6XM4WO', 1, 46300)))
    data.update(extra)
    return client.post(reverse('staff_shopdoc_new', args=[kind]), data)


def _make_receipt(client, shop):
    _post_doc(client, 'receipt', shop)
    return ShopDocument.objects.latest('id')


@pytest.mark.django_db
class TestNumbering:
    def test_prefix_uses_buddhist_year(self):
        assert number_prefix('QUOTATION', date(2026, 5, 26)) == 'SV690526-'
        assert number_prefix('WARRANTY', date(2026, 5, 26)) == 'WR690526-'

    def test_counts_per_shop_per_day(self, shop, sim, admin_user):
        d = date(2026, 5, 26)
        n1 = next_number(shop, 'QUOTATION', d)
        ShopDocument.objects.create(shop=shop, doc_type='QUOTATION', number=n1, date=d, created_by=admin_user)
        n2 = next_number(shop, 'RECEIPT', d)  # same SV series as the quotation
        assert (n1, n2) == ('SV690526-001', 'SV690526-002')
        assert next_number(sim, 'RECEIPT', d) == 'SV690526-001'
        assert next_number(shop, 'RECEIPT', date(2026, 5, 27)) == 'SV690527-001'

    def test_add_months_clamps_to_month_end(self):
        assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
        assert add_months(date(2026, 10, 9), 3) == date(2027, 1, 9)
        assert add_months(date(2026, 9, 9), 12) == date(2027, 9, 9)


@pytest.mark.django_db
class TestQuotationReceipt:
    def test_create_quotation_with_items(self, admin_client, admin_user, shop):
        resp = _post_doc(admin_client, 'quotation', shop)
        assert resp.status_code == 302
        doc = ShopDocument.objects.get()
        assert doc.number == 'SV690526-001'
        assert doc.doc_type == 'QUOTATION'
        assert doc.total == Decimal('997900.00')
        assert doc.created_by == admin_user
        assert [i.detail for i in doc.items.all()] == ['', 'S/N: GTDG6XM4WO']

    def test_item_keeps_product_link_and_name(self, admin_client, shop, product):
        resp = _post_doc(admin_client, 'receipt', shop, **_items((product.pk, product.name, 'S/N: X', 1, 100)))
        assert resp.status_code == 302
        it = ShopDocument.objects.get().items.get()
        assert it.product == product and it.product_name == product.name and it.amount == 100

    def test_quantity_must_be_whole_number(self, admin_client, shop):
        resp = _post_doc(admin_client, 'receipt', shop, **_items((None, 'A', '', '0.01', 10)))
        assert resp.status_code == 200 and 'จำนวนเต็ม' in resp.content.decode() and not ShopDocument.objects.exists()
        resp = _post_doc(admin_client, 'receipt', shop, **_items((None, 'A', '', '0', 10)))
        assert resp.status_code == 200 and not ShopDocument.objects.exists()

    def test_items_paginate_in_fixed_blocks(self):
        from api.utils_shop_docs import paginate_items
        pages = paginate_items(list(range(8)), per_page=6)   # 8 items → 6 + 2, second page padded to 6 rows
        assert [(len(p), fill) for p, fill in pages] == [(6, 0), (2, 4)]
        assert paginate_items([], per_page=6) == [([], 6)]

    def test_issuer_name_prefers_full_name(self):
        from api.utils_shop_docs import issuer_name
        from types import SimpleNamespace as N
        assert issuer_name(N(get_full_name=lambda: 'สมชาย ใจดี', get_username=lambda: 'som')) == 'สมชาย ใจดี'
        assert issuer_name(N(get_full_name=lambda: ' ', get_username=lambda: 'som')) == 'som'
        assert issuer_name(None) == ''

    def test_seeded_letter_contacts(self, shop):
        assert shop.letter_title == 'Namkang Mobile'
        assert [i for i, _ in shop.footer_contacts] == ['phone', 'line', 'tiktok', 'shop']

    def test_missing_items_rejected(self, admin_client, shop):
        resp = _post_doc(admin_client, 'receipt', shop, **_items())
        assert resp.status_code == 200
        assert 'อย่างน้อย 1 รายการ' in resp.content.decode()
        assert not ShopDocument.objects.exists()

    def test_quotation_to_receipt_copies_items(self, admin_client, shop):
        _post_doc(admin_client, 'quotation', shop)
        q = ShopDocument.objects.get()
        resp = admin_client.post(reverse('staff_shopdoc_copy', args=[q.pk, 'receipt']))
        assert resp.status_code == 302
        r = ShopDocument.objects.get(doc_type='RECEIPT')
        assert r.source == q and r.items.count() == 2 and r.total == q.total
        assert r.number.startswith('SV') and r.number != q.number

    def test_edit_keeps_number_and_records_user(self, admin_client, shop):
        _post_doc(admin_client, 'receipt', shop)
        doc = ShopDocument.objects.get()
        other = UserFactory(is_staff=True)
        admin_client.force_login(other)
        data = {'shop': shop.pk, 'date': '2026-06-01', 'customer_name': 'New', 'customer_phone': '', 'customer_address': '',
                'payment_note': '', 'terms': '', 'remark': ''}
        data.update(_items((None, 'OPPO RENO 16F', 'S/N: 3B16', 2, 16279)))
        resp = admin_client.post(reverse('staff_shopdoc_edit', args=[doc.pk]), data)
        assert resp.status_code == 302
        doc.refresh_from_db()
        assert doc.number == 'SV690526-001' and doc.customer_name == 'New' and doc.updated_by == other
        assert doc.total == Decimal('32558.00') and doc.items.count() == 1

    def test_cancel_blocks_edit_but_keeps_pdf(self, admin_client, admin_user, shop):
        _post_doc(admin_client, 'receipt', shop)
        doc = ShopDocument.objects.get()
        admin_client.post(reverse('staff_shopdoc_cancel', args=[doc.pk]))
        doc.refresh_from_db()
        assert doc.is_cancelled and doc.cancelled_by == admin_user
        resp = admin_client.post(reverse('staff_shopdoc_edit', args=[doc.pk]), {'shop': shop.pk, 'date': '2026-06-01',
                                 'customer_name': 'X', **_items((None, 'A', '', 1, 1))})
        assert resp.status_code == 302
        doc.refresh_from_db()
        assert doc.customer_name == 'K.ARM'
        assert admin_client.get(reverse('staff_shopdoc_pdf', args=[doc.pk])).content[:4] == b'%PDF'

    def test_pdf_counts_prints(self, admin_client, admin_user, shop):
        _post_doc(admin_client, 'receipt', shop)
        doc = ShopDocument.objects.get()
        resp = admin_client.get(reverse('staff_shopdoc_pdf', args=[doc.pk]))
        assert resp['Content-Type'] == 'application/pdf' and resp.content[:4] == b'%PDF'
        doc.refresh_from_db()
        assert doc.print_count == 1 and doc.printed_by == admin_user and doc.printed_at

    def test_new_form_prefills_shop_terms(self, admin_client, shop):
        resp = admin_client.get(reverse('staff_shopdoc_new', args=['receipt']))
        assert resp.status_code == 200
        assert shop.warranty_terms.splitlines()[0] in resp.content.decode()


@pytest.mark.django_db
class TestWarranty:
    def test_until_computed_from_period(self, admin_client, shop):
        data = {'shop': shop.pk, 'date': '2026-10-09', 'customer_name': '', 'customer_phone': '', 'warranty_type': 'APPLE',
                'product_text': 'APPLE IPHONE 17 512 GB', 'serial_no': 'GM9KL41914', 'activated_on': '2026-10-09',
                'warranty_months': '3', 'warranty_until': '', 'warranty_reason': 'x', 'remark': ''}
        resp = admin_client.post(reverse('staff_shopdoc_new', args=['warranty']), data)
        assert resp.status_code == 302
        doc = ShopDocument.objects.get()
        assert doc.number == 'WR691009-001'
        assert doc.warranty_until == date(2027, 1, 9)
        pdf = admin_client.get(reverse('staff_shopdoc_pdf', args=[doc.pk]))
        assert pdf.content[:4] == b'%PDF'

    def test_until_required_without_period(self, admin_client, shop):
        data = {'shop': shop.pk, 'date': '2026-10-09', 'warranty_type': 'GENERAL', 'product_text': 'X', 'serial_no': 'S',
                'activated_on': '2026-10-09', 'warranty_months': '', 'warranty_until': '', 'warranty_reason': 'x'}
        resp = admin_client.post(reverse('staff_shopdoc_new', args=['warranty']), data)
        assert resp.status_code == 200 and not ShopDocument.objects.exists()

    def test_prefilled_from_receipt(self, admin_client, shop):
        _post_doc(admin_client, 'receipt', shop)
        r = ShopDocument.objects.get()
        resp = admin_client.get(reverse('staff_shopdoc_new', args=['warranty']) + f'?from={r.pk}')
        html = resp.content.decode()
        assert 'APPLE IPAD (11TH GENERATION) WIFI 128 GB' in html and 'K.ARM' in html


@pytest.mark.django_db
class TestListAndAccess:
    def test_search_by_serial_and_filters(self, admin_client, shop, sim):
        _post_doc(admin_client, 'receipt', shop)
        _post_doc(admin_client, 'quotation', sim, customer_name='Somchai', **_items((None, 'OPPO', 'S/N: 3B16', 1, 5)))
        url = reverse('staff_shopdoc_list')
        assert 'Somchai' not in admin_client.get(url + '?q=GTDG6XM4WO').content.decode()
        html = admin_client.get(url + f'?shop={sim.pk}').content.decode()
        assert 'Somchai' in html and 'K.ARM' not in html
        assert 'Somchai' not in admin_client.get(url + '?type=RECEIPT').content.decode()

    def test_staff_can_issue_but_not_configure_shops(self, staff_client, shop):
        assert staff_client.get(reverse('staff_shopdoc_list')).status_code == 200
        resp = _post_doc(staff_client, 'receipt', shop)
        assert resp.status_code == 302 and ShopDocument.objects.count() == 1
        assert staff_client.get(reverse('staff_shopdoc_shops')).status_code == 403
        assert staff_client.get(reverse('staff_shopdoc_shop_edit', args=[shop.pk])).status_code == 403

    def test_staff_pages_use_staff_layout(self, staff_client):
        html = staff_client.get(reverse('staff_shopdoc_list')).content.decode()
        assert 'NMK Staff' in html

    def test_anonymous_redirected(self, client, db):
        assert client.get(reverse('staff_shopdoc_list')).status_code == 302

    def test_product_search(self, admin_client, product):
        resp = admin_client.get(reverse('staff_shopdoc_products') + f'?q={product.name[:4]}')
        assert resp.json()['products'][0]['id'] == product.pk

    def test_shop_edit_page_with_images(self, admin_client, shop, settings, tmp_path):
        from django.core.files.base import ContentFile
        settings.PRIVATE_MEDIA_ROOT = str(tmp_path)
        png = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89'
               b'\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82')
        shop.logo.save('l.png', ContentFile(png))
        shop.signature.save('s.png', ContentFile(png))
        assert admin_client.get(reverse('staff_shopdoc_shop_edit', args=[shop.pk])).status_code == 200
        assert admin_client.get(reverse('staff_shopdoc_shops')).status_code == 200
        img = admin_client.get(reverse('staff_shopdoc_shop_image', args=[shop.pk, 'logo']))
        assert img.status_code == 200 and b''.join(img.streaming_content) == png
        assert admin_client.get(reverse('staff_shopdoc_shop_image', args=[shop.pk, 'letter_signature'])).status_code == 404
        shop.letter_signature.save('w.png', ContentFile(png))
        assert admin_client.get(reverse('staff_shopdoc_shop_image', args=[shop.pk, 'letter_signature'])).status_code == 200
        assert admin_client.get(reverse('staff_shopdoc_shop_image', args=[shop.pk, 'pk'])).status_code == 404
        pdf = admin_client.get(reverse('staff_shopdoc_pdf', args=[_make_receipt(admin_client, shop).pk]))
        assert pdf.content[:4] == b'%PDF'

    def test_shop_settings_save(self, admin_client, shop):
        data = {'name': 'Namkangmobile', 'address': shop.address, 'phone': '02', 'email': 'a@b.c',
                'warranty_terms': 'ใหม่', 'letter_name': 'Namkang Mobile', 'contact_phone': '09', 'contact_line': '@x',
                'contact_tiktok': '', 'contact_shop': '', 'is_active': 'on'}
        resp = admin_client.post(reverse('staff_shopdoc_shop_edit', args=[shop.pk]), data)
        assert resp.status_code == 302
        shop.refresh_from_db()
        assert shop.phone == '02' and shop.warranty_terms == 'ใหม่'
        assert shop.footer_contacts == [('phone', '09'), ('line', '@x')]
