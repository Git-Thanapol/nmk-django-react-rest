"""Shop documents rendered from the client's Word/Excel templates through LibreOffice (ticket #25)."""
import io
import re
import shutil
import zipfile
from datetime import date
from decimal import Decimal

import pytest
from django.core.files.base import ContentFile

from api.models import Shop, ShopDocument, ShopDocumentItem
from api.utils_office import (DRAWING, LETTER_FOOTER, _drop_bullet_shapes, TEMPLATE_DIR, XLSX_TEMPLATE, _replace_footer_contact, _set_paragraph_text,
                              _single_sheet, fit_png, render_shop_xlsx, render_warranty_docx, set_cells)

PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89'
       b'\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82')
needs_soffice = pytest.mark.skipif(not shutil.which('soffice'), reason='LibreOffice not installed')


def _png_size(data):
    from PIL import Image
    return Image.open(io.BytesIO(data)).size


class TestXmlHelpers:
    def test_set_cells_keeps_styles_and_creates_rows(self):
        sheet = ('<sheetData><row r="19" ht="15"><c r="A19" s="22"><v>1</v></c><c r="B19" s="54" t="s"><v>3</v></c>'
                 '<c r="H19" s="24"><v>5</v></c></row><row r="20"><c r="A20" s="10"/><c r="B20" s="66"/></row>'
                 '<row r="31"><c r="B31" s="1"/></row></sheetData>')
        out = set_cells(sheet, {'B19': 'iPhone', 'H19': 100.5, 'H20': 7, 'A30': 'terms'}, style_from={20: 19})
        assert '<c r="B19" s="54" t="inlineStr"><is><t xml:space="preserve">iPhone</t></is></c>' in out
        assert '<c r="H19" s="24"><v>100.5</v></c>' in out
        assert '<c r="H20" s="24"><v>7</v></c>' in out            # new cell copies row 19's style
        assert out.index('<row r="30">') < out.index('<row r="31">')
        assert '<c r="A30"' in out and '<c r="A20" s="10"/>' in out

    def test_set_cells_after_self_closing_row(self):
        sheet = ('<sheetData><row r="10" ht="15" thickBot="1"/><row r="11"><c r="B11" s="78" t="s"><v>29</v></c></row>'
                 '</sheetData>')
        out = set_cells(sheet, {'B11': ''}, fixed_styles={'B11': '9'})
        assert '<c r="B11" s="9"/>' in out and '<v>29</v>' not in out and out.count('<row r="11"') == 1

    def test_set_cells_escapes_text(self):
        out = set_cells('<sheetData><row r="1"><c r="A1" s="2"/></row></sheetData>', {'A1': 'a <b> & c'})
        assert 'a &lt;b&gt; &amp; c' in out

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

    def test_single_sheet_drops_other_sheets(self):
        with zipfile.ZipFile(XLSX_TEMPLATE) as z:
            wb, rels, ct = (z.read(n).decode() for n in ('xl/workbook.xml', 'xl/_rels/workbook.xml.rels', '[Content_Types].xml'))
        wb, rels, ct = _single_sheet(wb, rels, ct, 'rId2')
        assert wb.count('<sheet ') == 1 and 'sheet2.xml' in rels and 'sheet1.xml' not in rels
        assert '/xl/worksheets/sheet1.xml' not in ct and '/xl/worksheets/sheet2.xml' in ct and 'calcChain' not in ct

    def test_fit_png_pads_to_ratio(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new('RGBA', (100, 100), (255, 0, 0, 255)).save(buf, 'PNG')
        w, h = _png_size(fit_png(buf.getvalue(), 2.0))
        assert round(w / h, 2) == 2.0 and h == 100
        w, h = _png_size(fit_png(b'', 4.0))
        assert round(w / h, 2) == 4.0

    def test_bullet_shapes_dropped_but_pictures_kept(self):
        with zipfile.ZipFile(XLSX_TEMPLATE) as z:
            drawing = z.read(DRAWING).decode()
        out = _drop_bullet_shapes(drawing)
        assert drawing.count('<xdr:twoCellAnchor') + drawing.count('<xdr:oneCellAnchor') == 4
        assert out.count('<a:blip') == 2 and out.count('<xdr:twoCellAnchor') + out.count('<xdr:oneCellAnchor') == 2

    def test_templates_present(self):
        assert sorted(p.name for p in TEMPLATE_DIR.iterdir()) == [
            'shop_document.xlsx', 'warranty_apple.docx', 'warranty_general.docx', 'warranty_samsung.docx']


@pytest.fixture
def shop_with_images(db, settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = str(tmp_path)
    shop = Shop.objects.get(code='namkang')
    shop.logo.save('l.png', ContentFile(PNG))
    shop.signature.save('s.png', ContentFile(PNG))
    return shop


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

    def test_receipt_pdf_pages(self, shop_with_images, admin_user):
        doc = ShopDocument.objects.create(shop=shop_with_images, doc_type='RECEIPT', number='SV690629-015',
                                          date=date(2026, 6, 29), customer_name='K', terms='a\nb', created_by=admin_user)
        for i in range(4):   # 4 items with serial lines = 8 lines > 6 → 2 pages
            ShopDocumentItem.objects.create(document=doc, product_name=f'P{i}', detail='S/N: X', quantity=1,
                                            unit_price=Decimal('10'), amount=Decimal('10'), sort=i)
        doc.total = Decimal('40')
        doc.save()
        pdf = render_shop_xlsx(doc)
        assert pdf[:4] == b'%PDF' and _page_count(pdf) == 2


def _page_count(pdf):
    import pypdfium2 as pdfium
    return len(pdfium.PdfDocument(pdf))
