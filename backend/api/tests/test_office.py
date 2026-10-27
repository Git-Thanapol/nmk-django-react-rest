"""Warranty letters rendered from the client's Word templates through LibreOffice (ticket #25)."""
import io
import shutil
from datetime import date

import pytest
from django.core.files.base import ContentFile

from api.models import Shop, ShopDocument
from api.utils_office import (LETTER_FOOTER, TEMPLATE_DIR, _letter_media, _replace_footer_contact, _set_paragraph_text,
                              fit_png, render_warranty_docx)

PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89'
       b'\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82')
needs_soffice = pytest.mark.skipif(not shutil.which('soffice'), reason='LibreOffice not installed')


def _png_size(data):
    from PIL import Image
    return Image.open(io.BytesIO(data)).size


class TestXmlHelpers:
    def test_paragraph_text_replaced_keeps_tab_and_format(self):
        p = ('<w:p><w:pPr><w:spacing w:line="276"/></w:pPr><w:r><w:tab/></w:r>'
             '<w:r><w:rPr><w:color w:val="000000"/></w:rPr><w:t>รุ่นสินค้า :</w:t></w:r>'
             '<w:r><w:t>APPLE</w:t></w:r><w:r><w:t xml:space="preserve"> old</w:t></w:r></w:p>')
        out = _set_paragraph_text(p, 'รุ่นสินค้า : NEW & X')
        assert out.count('<w:r>') == 2 and '<w:tab/>' in out
        assert '<w:color w:val="000000"/>' in out and 'NEW &amp; X' in out and 'old' not in out

    def test_footer_contact_blank_removes_icon(self):
        footer = ('<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:drawing>x</w:drawing></w:r>'
                  '<w:r><w:t xml:space="preserve">  @namkang</w:t></w:r></w:p>')
        assert '<w:drawing>' not in _replace_footer_contact(footer, LETTER_FOOTER[1], '')
        assert '  @sim' in _replace_footer_contact(footer, LETTER_FOOTER[1], '@sim')

    def test_fit_png_pads_to_ratio(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new('RGBA', (100, 100), (255, 0, 0, 255)).save(buf, 'PNG')
        w, h = _png_size(fit_png(buf.getvalue(), 2.0))
        assert round(w / h, 2) == 2.0 and h == 100
        w, h = _png_size(fit_png(b'', 4.0))
        assert round(w / h, 2) == 4.0

    def test_templates_present(self):
        assert sorted(p.name for p in TEMPLATE_DIR.iterdir()) == [
            'warranty_apple.docx', 'warranty_general.docx', 'warranty_samsung.docx']


@pytest.fixture
def shop_with_images(db, settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = str(tmp_path)
    shop = Shop.objects.get(code='namkang')
    shop.logo.save('l.png', ContentFile(PNG))
    shop.signature.save('s.png', ContentFile(PNG))
    return shop


@pytest.mark.django_db
def test_letter_keeps_word_signature_unless_one_is_set(shop_with_images):
    media = _letter_media(shop_with_images, 'image1.png', 'image4.png')
    assert list(media) == ['word/media/image1.png']           # the receipt signature is not used on the letter
    shop_with_images.letter_signature.save('ls.png', ContentFile(PNG))
    media = _letter_media(shop_with_images, 'image1.png', 'image4.png')
    assert sorted(media) == ['word/media/image1.png', 'word/media/image4.png']
    assert media['word/media/image4.png'][:4] == b'\x89PNG'


@needs_soffice
@pytest.mark.django_db
class TestRender:
    def test_warranty_letter_pdf(self, shop_with_images, admin_user):
        doc = ShopDocument.objects.create(
            shop=shop_with_images, doc_type='WARRANTY', number='WR691009-001', date=date(2026, 10, 9),
            warranty_type='APPLE', product_text='APPLE IPHONE 17 512 GB', serial_no='GM9KL41914',
            activated_on=date(2026, 10, 9), warranty_until=date(2027, 1, 9), created_by=admin_user)
        pdf = render_warranty_docx(doc)
        assert pdf[:4] == b'%PDF'
        assert _page_count(pdf) == 1


def _page_count(pdf):
    import pypdfium2 as pdfium
    return len(pdfium.PdfDocument(pdf))
