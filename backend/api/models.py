from django.db import models
from django.contrib.auth.models import User
from django.db.models.signals import post_delete
from django.dispatch import receiver

from .storage import PrivateMediaStorage

from django.core.validators import MinValueValidator
from django.utils import timezone
from decimal import Decimal
from django.db import migrations, models
from django.db.models import Sum
from django.db.models.functions import Coalesce
from pybaht import bahttext


DATE_INPUT_FORMATS = ['%d-%m-%Y']

# Create your models here.
class Note(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE,related_name='notes')
    title = models.CharField(max_length=100)
    content = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title
    
class Company(models.Model):
    """Multi-company support (Our Operating Companies)"""
    name = models.CharField(max_length=200, verbose_name="ชื่อบริษัท")
    nick_name = models.CharField(max_length=100, blank=True, verbose_name="ชื่อย่อ")
    national_id = models.CharField(max_length=13, blank=True, null=True, verbose_name="เลขประจำตัวประชาชน (กรรมการ)")
    tax_id = models.CharField(max_length=20, blank=True, null=True, verbose_name="เลขผู้เสียภาษี")
    address = models.TextField(blank=True, null=True, verbose_name="ที่อยู่")
    phone = models.CharField(max_length=20, blank=True, null=True, verbose_name="เบอร์โทร")
    email = models.EmailField(blank=True, null=True, verbose_name="อีเมล")
    is_active = models.BooleanField(default=True, verbose_name="สถานะใช้งาน")
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        db_table = 'companies'
        verbose_name_plural = 'Companies'
        ordering = ['-is_active', 'name']
    
    def __str__(self):
        return self.name

class SellingChannel(models.Model):
    """Dynamic selling channels (can add more than 4)"""
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=50, unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        db_table = 'selling_channels'
        ordering = ['sort_order', 'name']
    
    def __str__(self):
        return self.name

class Vendor(models.Model):
    """Supplier/vendor for purchasing items"""
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='vendors', null=True, blank=True)
    name = models.CharField(max_length=200)
    contact_person = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=20, blank=True,null=True)
    email = models.EmailField(blank=True,null=True)
    address = models.TextField(blank=True,null=True)
    national_id = models.CharField(max_length=13, blank=True, null=True, verbose_name="เลขประจำตัวประชาชน")
    tax_id = models.CharField(max_length=20, blank=True, null=True)
    # Blank = สำนักงานใหญ่; otherwise the 5-digit branch number from the tax invoice
    branch_number = models.CharField(max_length=5, blank=True, default='', verbose_name="สาขาที่")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        db_table = 'vendors'
        unique_together = ['company', 'name']
    
    def __str__(self):
        return f"{self.name} ({self.company})"

class Product(models.Model):
    """Product/Item that can be purchased and sold (Your Master Data)"""
    PRODUCT_CATEGORIES = [
        ('SMARTPHONE', 'Smartphone'),
        ('ACCESSORY', 'Accessory'),
        ('TABLET', 'Tablet'),
        ('OTHER', 'Other'),
    ]
    
    # --- Your existing columns ---
    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='products', null=True, blank=True)
    sku = models.CharField(max_length=50)
    name = models.CharField(max_length=200) # The clean "Master Name"
    description = models.TextField(blank=True)
    category = models.CharField(max_length=100)
    cost_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    selling_price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        db_table = 'products'
        unique_together = ['company', 'sku']
    
    def __str__(self):
        return f"{self.sku} - {self.name} ({self.company})"

    @property
    def current_stock(self):
        """
        Calculate current stock: Total Purchased - Total Sold.
        Uses Coalesce ensures we get 0 instead of None if no records exist.
        """
        # Note: We use 'purchase_items' and 'invoice_items' here. 
        # This requires related_name to be set in the child models (see below).
        total_in = self.purchase_items.aggregate(
            total=Coalesce(Sum('quantity'), 0)
        )['total']
        
        # Cancelled and converted documents gave their stock back
        total_out = self.invoice_items.exclude(invoice__status__in=Invoice.STOCK_RELEASED_STATUSES).aggregate(
            total=Coalesce(Sum('quantity'), 0)
        )['total']

        returned = self.credit_note_items.filter(credit_note__status='ISSUED').aggregate(
            total=Coalesce(Sum('quantity'), 0)
        )['total']

        sales_returned = self.sales_credit_note_items.filter(credit_note__status='ISSUED').aggregate(
            total=Coalesce(Sum('quantity'), 0)
        )['total']

        return total_in - total_out - returned + sales_returned

class PurchaseOrder(models.Model):
    """Purchase order from vendors"""
    STATUS_CHOICES = [
        ('PAID', 'ชำระเงินแล้ว'),
        ('PENDING_REVIEW', 'รอการตรวจสอบ'),
        ('CANCELLED', 'ยกเลิก'),
    ]

    PURCHASE_TYPE_CHOICES = [
        ('Credit', 'เครดิต'),
        ('Cash', 'เงินสด'),
        ('Check', 'เงินเช็ค'),
        ('Transfer', 'โอน'),
    ]

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='purchase_orders')
    po_number = models.CharField(max_length=100)
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name='purchase_orders')
    purchase_type = models.CharField(max_length=20, choices=PURCHASE_TYPE_CHOICES, default='Cash')
    order_date = models.DateField(default=timezone.now)
    vendor_invoice_number = models.CharField(max_length=100, blank=True)
    expected_delivery_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PAID')
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    tax_include = models.BooleanField(default=True)
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=7)  # Default 7% VAT
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    notes = models.TextField(blank=True, null=True)

    tax_sender_date = models.DateField(null=True, blank=True)
    tax_sequence_number = models.CharField(max_length=100, blank=True, null=True)
    created_by = models.ForeignKey('auth.User', on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey('auth.User', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    cancel_reason = models.CharField(max_length=255, blank=True)
    # PDF import: lines read by AI, shown as hints until staff confirm (PENDING_REVIEW)
    extracted_data = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = 'purchase_orders'
        #unique_together = ['company', 'po_number'] # Changed 12-12-2025 Allow duplicate PO numbers for testing
        ordering = ['-order_date']
    
    def __str__(self):
        return f"{self.po_number} ({self.company})"
    
    def calculate_totals(self):
        """Calculate order totals from items"""
        from .models import PurchaseItem
        items = PurchaseItem.objects.filter(purchase_order=self)
        self.subtotal = sum((item.total_price for item in items), Decimal('0'))

        # Helper to convert to Decimal for math safety
        t_percent = Decimal(str(self.tax_percent))
        divisor = Decimal('1') + (t_percent / Decimal('100'))
        after_discount = self.subtotal - Decimal(str(self.discount_amount or 0))

        if self.tax_include:
            # Reverse Calc: NET = after discount, Tax = NET - (NET / 1.07)
            self.total_amount = after_discount
            self.tax_amount = (after_discount - after_discount / divisor).quantize(Decimal('0.01'))
        else:
            # Forward Calc: PRE-VAT = after discount, NET = PRE-VAT + Tax
            self.tax_amount = (after_discount * t_percent / Decimal('100')).quantize(Decimal('0.01'))
            self.total_amount = after_discount + self.tax_amount
        self.save()

    @property
    def pre_vat_amount(self):
        """จำนวนเงินก่อนภาษี / PRE-VAT Amount"""
        return self.total_amount - self.tax_amount
    
    def get_item_count(self):
        """Get item count without using reverse relation in property"""
        from .models import PurchaseItem
        return PurchaseItem.objects.filter(purchase_order=self).count()
    
    item_count = property(get_item_count)

class PurchaseItem(models.Model):
    """Individual items in a purchase order"""
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name='purchase_items')
    product = models.ForeignKey(Product, on_delete=models.PROTECT,related_name='purchase_items')
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)],default=1 )
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2)
    total_price = models.DecimalField(max_digits=12, decimal_places=2, editable=False)
    remaining_quantity = models.PositiveIntegerField(default=0)  # Track unsold quantity
    
    class Meta:
        db_table = 'purchase_items'
    
    def __str__(self):
        return f"{self.product.name} x {self.quantity}"
    
    def save(self, *args, **kwargs):
        # Calculate total price
        self.total_price = self.quantity * self.unit_cost
        
        # Set remaining quantity on first save
        if not self.pk:
            self.remaining_quantity = self.quantity
        
        super().save(*args, **kwargs)
        # Update purchase order totals
        self.purchase_order.calculate_totals()
    
    @property
    def available_quantity(self):
        """Get available quantity for selling"""
        return self.remaining_quantity

class PurchaseAttachment(models.Model):
    """File attachments for a purchase order"""
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name='attachments')
    file = models.FileField(upload_to='purchase_attachments/%Y/%m/')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'purchase_attachments'
        ordering = ['-uploaded_at']

    def __str__(self):
        return f"Attachment for {self.purchase_order} - {self.file.name}"

class PurchaseCreditNote(models.Model):
    """ใบลดหนี้ที่เราออกให้ผู้ขาย เมื่อคืนสินค้าจากใบซื้อเข้า (ยอดเป็นค่าลบในรายงานภาษีซื้อ)"""
    STATUS_CHOICES = [
        ('ISSUED', 'ออกแล้ว'),
        ('CANCELLED', 'ยกเลิก'),
    ]

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='purchase_credit_notes')
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, related_name='credit_notes')
    credit_note_number = models.CharField(max_length=100, verbose_name="เลขที่ใบลดหนี้")
    issue_date = models.DateField(default=timezone.now, verbose_name="วันที่ใบลดหนี้")
    reason = models.CharField(max_length=255, verbose_name="เหตุผลการลดหนี้")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ISSUED')

    # Copied from the source PO so the credit is taxed the same way
    tax_include = models.BooleanField(default=True)
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=7)
    # Stored positive; reports show them negative
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    notes = models.TextField(blank=True, null=True)

    tax_sender_date = models.DateField(null=True, blank=True)
    tax_sequence_number = models.CharField(max_length=100, blank=True, null=True)
    created_by = models.ForeignKey('auth.User', on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey('auth.User', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    cancel_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = 'purchase_credit_notes'
        ordering = ['-issue_date', '-id']

    def __str__(self):
        return f"{self.credit_note_number} ({self.company})"

    def calculate_totals(self):
        self.subtotal = sum((i.total_price for i in self.items.all()), Decimal('0'))
        t_percent = Decimal(str(self.tax_percent))
        if self.tax_include:
            self.total_amount = self.subtotal
            self.tax_amount = (self.subtotal - self.subtotal / (1 + t_percent / 100)).quantize(Decimal('0.01'))
        else:
            self.tax_amount = (self.subtotal * t_percent / 100).quantize(Decimal('0.01'))
            self.total_amount = self.subtotal + self.tax_amount
        self.save(update_fields=['subtotal', 'tax_amount', 'total_amount'])

    @property
    def pre_vat_amount(self):
        return self.total_amount - self.tax_amount

    @property
    def original_pre_vat(self):
        """มูลค่าตามใบกำกับเดิม (ก่อนภาษี)"""
        return self.purchase_order.pre_vat_amount

class PurchaseCreditNoteAttachment(models.Model):
    """External documents for a purchase credit note (e.g. the vendor's copy)"""
    credit_note = models.ForeignKey(PurchaseCreditNote, on_delete=models.CASCADE, related_name='attachments')
    file = models.FileField(upload_to='credit_note_attachments/%Y/%m/')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'purchase_credit_note_attachments'
        ordering = ['-uploaded_at']

    def __str__(self):
        return f"Attachment for {self.credit_note} - {self.file.name}"

class PurchaseCreditNoteItem(models.Model):
    """สินค้าที่คืน — ตัดจาก batch (PurchaseItem) เดิม"""
    credit_note = models.ForeignKey(PurchaseCreditNote, on_delete=models.CASCADE, related_name='items')
    purchase_item = models.ForeignKey(PurchaseItem, on_delete=models.PROTECT, related_name='credit_note_items')
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='credit_note_items')
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2)
    total_price = models.DecimalField(max_digits=12, decimal_places=2, editable=False)

    class Meta:
        db_table = 'purchase_credit_note_items'

    def save(self, *args, **kwargs):
        self.total_price = self.quantity * self.unit_cost
        super().save(*args, **kwargs)

class Invoice(models.Model):
    """Sales Invoice with platform integration fields"""
    STATUS_CHOICES = [
        ('UNPRINTED', 'ยังไม่ได้ปริ้น'),
        ('BILLED', 'ออกใบกำกับภาษีแล้ว'),
        ('CONVERTED', 'แปลงเป็นเอกสารอื่นแล้ว'),
        ('CANCELLED', 'ยกเลิก'),
    ]
    # Items of these documents no longer hold stock
    STOCK_RELEASED_STATUSES = ('CANCELLED', 'CONVERTED')

    DOC_TYPE_CHOICES = [
        ('QUOTATION', 'ใบเสนอราคา'),
        ('BILLING', 'ใบแจ้งหนี้'),
        ('DELIVERY', 'ใบส่งของ'),
        ('DEPOSIT', 'ใบรับเงินมัดจำ / ใบกำกับภาษี'),
        ('RECEIPT', 'ใบเสร็จรับเงิน / ใบกำกับภาษี'),
        ('ABBREVIATED', 'ใบเสร็จรับเงิน / ใบกำกับภาษีอย่างย่อ'),
    ]
    # Shown in the sales tax report (with the sales credit notes). Quotations, billing and delivery notes only
    # move stock; abbreviated receipts are left out as well (ticket #28)
    TAX_DOC_TYPES = ('DEPOSIT', 'RECEIPT')
    # Can be converted into a later document of the same sale
    CONVERTIBLE_DOC_TYPES = ('QUOTATION', 'BILLING', 'DELIVERY', 'DEPOSIT')

    # Identifiers
    doc_type = models.CharField(max_length=20, choices=DOC_TYPE_CHOICES, default='RECEIPT', verbose_name="ประเภทเอกสาร")
    invoice_number = models.CharField(max_length=100) # Unique per company + doc type
    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='invoices')
    # Earlier document of the same sale this one was converted from
    source = models.ForeignKey('self', on_delete=models.PROTECT, null=True, blank=True, related_name='derived_docs')
    payment_terms = models.CharField(max_length=100, blank=True, default='', verbose_name="เงื่อนไขการชำระเงิน")
    due_date = models.DateField(null=True, blank=True, verbose_name="วันที่ครบกำหนด")
    
    # Customer - Nullable for high volume platform imports
    vendor = models.ForeignKey('Vendor', on_delete=models.PROTECT, related_name='invoices', null=True, blank=True)
    
    invoice_date = models.DateField(default=timezone.now)      
    
    tax_sender_date = models.DateField(null=True, blank=True)
    tax_sequence_number = models.CharField(max_length=100, blank=True, null=True)
    saleperson = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='UNPRINTED')

    # Financials
    tax_include = models.BooleanField(default=True)
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=7)  
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)    

    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)    
    shipping_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    
    # Renamed from total_amount
    grand_total = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    notes = models.TextField(blank=True, null=True)
    created_by = models.ForeignKey('auth.User', on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey('auth.User', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    cancel_reason = models.CharField(max_length=255, blank=True)

    # Print / Request Tracking
    is_printed = models.BooleanField(default=False, verbose_name="เคยพิมพ์ใบกำกับแล้ว")
    print_datetime = models.DateTimeField(null=True, blank=True, verbose_name="เวลาพิมพ์ล่าสุด")
    tax_invoice_requested = models.BooleanField(default=False, verbose_name="ลูกค้าร้องขอใบกำกับภาษี")

    # Platform Fields
    platform_name = models.CharField(max_length=100, blank=True) 
    platform_order_id = models.CharField(max_length=100, blank=True) 
    platform_order_status = models.CharField(max_length=100, blank=True) 
    platform_tracking_number = models.CharField(max_length=100, blank=True) 
    recipient_name = models.CharField(max_length=200, blank=True)
    recipient_phone = models.CharField(max_length=30, blank=True)
    recipient_address = models.TextField(blank=True)
    warehouse_name = models.CharField(max_length=100, blank=True) 
    
    class Meta:
        db_table = 'invoices'
        # A deposit and its receipt may share one number
        unique_together = ['company', 'doc_type', 'invoice_number']
        ordering = ['-invoice_date']
    
    def __str__(self):
        return f"{self.invoice_number} ({self.company})"
    
    def calculate_totals(self):
        """
        Standard calculation logic for MANUAL inputs.
        Import logic bypasses this.
        """
        from .models import InvoiceItem # Avoid circular import
        # Using iterator to avoid loading all objects into memory if huge, though unlikely for invoice items
        items = InvoiceItem.objects.filter(invoice=self)
        
        # FIX: Ensure we start with Decimal(0) to avoid type errors if list is empty or types mixed
        self.subtotal = sum((item.total_price for item in items), Decimal(0))

        # Helper to convert to Decimal for math safety
        t_percent = Decimal(str(self.tax_percent))
        divisor = Decimal(1) + (t_percent / Decimal(100))
        # VAT is on the value after discount. Shipping is no longer billed on sales.
        after_discount = self.subtotal - Decimal(str(self.discount_amount or 0))

        if self.tax_include:
            # Reverse Calc: NET = after discount, Tax = NET - (NET / 1.07)
            self.grand_total = after_discount
            self.tax_amount = (after_discount - after_discount / divisor).quantize(Decimal('0.01'))
        else:
            # Forward Calc: PRE-VAT = after discount, NET = PRE-VAT + Tax
            self.tax_amount = (after_discount * t_percent / Decimal(100)).quantize(Decimal('0.01'))
            self.grand_total = after_discount + self.tax_amount

        self.save()
    
    def get_item_count(self):
        """Get item count without using reverse relation in property"""
        from .models import InvoiceItem
        return InvoiceItem.objects.filter(invoice=self).count()
    
    item_count = property(get_item_count)
    
    def get_profit_margin(self):
        """Calculate profit margin for this invoice"""
        from .models import InvoiceItem
        items = InvoiceItem.objects.filter(invoice=self)
        # FIX: Ensure initial value is Decimal
        total_cost = sum((item.total_cost for item in items), Decimal(0))
        return self.subtotal - total_cost
    
    profit_margin = property(get_profit_margin)

class InvoiceItem(models.Model):
    """Individual items in an invoice with purchase item tracking"""
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name='invoice_items')
    product = models.ForeignKey('Product', on_delete=models.PROTECT, null=True, blank=True, related_name='invoice_items')
    purchase_item = models.ForeignKey('PurchaseItem', on_delete=models.PROTECT, related_name='invoice_items', null=True, blank=True)

    sku = models.CharField(max_length=255, blank=True)  # Store platform SKU/name for reference
    item_name = models.TextField(blank=True)    
    # One-line sub-row under the item (e.g. "Color Pink"); not printed when blank
    note = models.CharField(max_length=255, blank=True, default='', verbose_name="ข้อความย่อย")
    # Set on a negative "หักเงินมัดจำ" line: the deposit document it uses up
    deposit_invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, null=True, blank=True,
                                        related_name='deposit_deductions')
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    total_price = models.DecimalField(max_digits=12, decimal_places=2, editable=False)
    
    class Meta:
        db_table = 'invoice_items'
    
    def __str__(self):
        # FIX: Handle case where product is None
        name = self.product.name if self.product else self.item_name or "Unknown Item"
        return f"{name} x {self.quantity}"
    
    def clean(self):
        """Validate that purchase item has enough quantity"""
        from django.core.exceptions import ValidationError

        if self.purchase_item and self.quantity is not None:
            available = self.purchase_item.available_quantity
            # When editing an existing item, the old quantity is already deducted
            # from remaining_quantity — add it back before comparing.
            if self.pk:
                try:
                    old_qty = InvoiceItem.objects.get(pk=self.pk).quantity or 0
                except InvoiceItem.DoesNotExist:
                    old_qty = 0
                available += old_qty
            # Converting an earlier document of the same sale: the units it holds in this batch are handed
            # over to the new document, so they count as available (set by the view as {batch id: qty}).
            available += (getattr(self, 'stock_credit', None) or {}).get(self.purchase_item_id, 0)

            if self.quantity > available:
                raise ValidationError(
                    f"จำนวนสินค้าไม่เพียงพอ มีอยู่: {available} ต้องการ: {self.quantity}"
                )
    
    def save(self, *args, **kwargs):
        # 1. Ensure total_price is set (vital for manual saves)
        self.total_price = Decimal(self.quantity) * self.unit_price

        # NOTE: clean() is NOT called here intentionally.
        # Stock validation is handled by invoice_view before remaining_quantity
        # is decremented in memory. Calling clean() here would read the already-
        # decremented value and raise a false "ไม่เพียงพอ" error.

        super().save(*args, **kwargs)
        
        # 4. Trigger Parent Update
        # This will save the parent invoice, updating subtotal/grand_total
        self.invoice.calculate_totals()

    # --- SAFE PROPERTIES ---
    @property
    def unit_cost(self):
        if self.purchase_item:
            return self.purchase_item.unit_cost
        return Decimal(0)

    @property
    def total_cost(self):
        return Decimal(self.quantity) * self.unit_cost

    @property
    def profit(self):
        return self.total_price - self.total_cost

    @property
    def profit_margin_percentage(self):
        if self.total_price > 0:
            return (self.profit / self.total_price) * 100
        return Decimal(0)

class SalesCreditNote(models.Model):
    """ใบลดหนี้ / ใบกำกับภาษี ที่เราออกให้ลูกค้าเมื่อรับคืนสินค้า (ยอดเป็นค่าลบในรายงานภาษีขาย)"""
    STATUS_CHOICES = [
        ('ISSUED', 'ออกแล้ว'),
        ('CANCELLED', 'ยกเลิก'),
    ]

    company = models.ForeignKey('Company', on_delete=models.CASCADE, related_name='sales_credit_notes')
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name='credit_notes')
    credit_note_number = models.CharField(max_length=100, verbose_name="เลขที่ใบรับคืน")
    issue_date = models.DateField(default=timezone.now, verbose_name="วันที่ใบลดหนี้")
    reason = models.CharField(max_length=255, verbose_name="เหตุผลการลดหนี้")
    saleperson = models.CharField(max_length=100, blank=True, verbose_name="พนักงานขาย")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ISSUED')

    # Copied from the source invoice so the credit is taxed the same way
    tax_include = models.BooleanField(default=True)
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=7)
    # Stored positive; reports show them negative
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    notes = models.TextField(blank=True, null=True)

    tax_sender_date = models.DateField(null=True, blank=True)
    tax_sequence_number = models.CharField(max_length=100, blank=True, null=True)
    created_by = models.ForeignKey('auth.User', on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey('auth.User', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    cancel_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = 'sales_credit_notes'
        ordering = ['-issue_date', '-id']

    def __str__(self):
        return f"{self.credit_note_number} ({self.company})"

    def calculate_totals(self):
        self.subtotal = sum((i.total_price for i in self.items.all()), Decimal('0'))
        t_percent = Decimal(str(self.tax_percent))
        if self.tax_include:
            self.total_amount = self.subtotal
            self.tax_amount = (self.subtotal - self.subtotal / (1 + t_percent / 100)).quantize(Decimal('0.01'))
        else:
            self.tax_amount = (self.subtotal * t_percent / 100).quantize(Decimal('0.01'))
            self.total_amount = self.subtotal + self.tax_amount
        self.save(update_fields=['subtotal', 'tax_amount', 'total_amount'])

    @property
    def pre_vat_amount(self):
        return self.total_amount - self.tax_amount

    @property
    def original_pre_vat(self):
        """มูลค่าตามใบกำกับเดิม (ก่อนภาษี)"""
        return self.invoice.grand_total - self.invoice.tax_amount

class SalesCreditNoteItem(models.Model):
    """สินค้าที่ลูกค้าคืน — คืนเข้า batch (PurchaseItem) ที่ขายออกไป"""
    credit_note = models.ForeignKey(SalesCreditNote, on_delete=models.CASCADE, related_name='items')
    invoice_item = models.ForeignKey(InvoiceItem, on_delete=models.PROTECT, related_name='credit_note_items')
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name='sales_credit_note_items')
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    total_price = models.DecimalField(max_digits=12, decimal_places=2, editable=False)

    class Meta:
        db_table = 'sales_credit_note_items'

    def save(self, *args, **kwargs):
        self.total_price = self.quantity * self.unit_price
        super().save(*args, **kwargs)

class Transaction(models.Model):
    """Other income/expense transactions"""
    TRANSACTION_TYPES = [
        ('INCOME', 'รายรับ'),
        ('EXPENSE', 'รายจ่าย'),
    ]
    
    CATEGORY_CHOICES = [
        ('REPAIR_SERVICE', 'ค่าซ่อมบริการ'),
        ('DELIVERY', 'ค่าส่งสินค้า'),
        ('SALARY', 'เงินเดือนพนักงาน'),
        ('RENT', 'ค่าเช่า'),
        ('UTILITY', 'ค่าสาธารณูปโภค'),
        ('MARKETING', 'ค่าโฆษณา'),
        ('OTHER', 'อื่นๆ'),
    ]
    
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='transactions')
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name='transactions', null=True, blank=True) 
    transaction_number = models.CharField(max_length=50)
    transaction_date = models.DateField(default=timezone.now)
    type = models.CharField(max_length=10, choices=TRANSACTION_TYPES)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    # Before VAT, as in the old program (ticket #23)
    amount = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0.01)],
                                 verbose_name='จำนวนเงิน')
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name='ส่วนลด')
    tax_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0, verbose_name='อัตราภาษี')
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    total_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    tax_sequence_number = models.CharField(max_length=100, blank=True, verbose_name='เลขที่ลำดับภาษี')
    tax_sender_date = models.DateField(null=True, blank=True, verbose_name='วันที่กำหนดส่งภาษี')
    description = models.TextField()
    reference = models.CharField(max_length=100, blank=True)  # Vendor's receipt / tax invoice number
    created_by = models.ForeignKey('auth.User', on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'transactions'
        unique_together = ['company', 'transaction_number']
        ordering = ['-transaction_date']

    def __str__(self):
        return f"{self.transaction_number} - {self.description} ({self.company})"

    @property
    def net_amount(self):
        """ยอดเงินสุทธิ: before VAT, after the discount."""
        return (self.amount or Decimal('0')) - (self.discount_amount or Decimal('0'))

    def save(self, *args, **kwargs):
        net = self.net_amount
        self.tax_amount = (net * Decimal(str(self.tax_percent or 0)) / Decimal('100')).quantize(Decimal('0.01'))
        self.total_amount = net + self.tax_amount
        if kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = set(kwargs['update_fields']) | {'tax_amount', 'total_amount'}
        super().save(*args, **kwargs)

    @property
    def signed_amount(self):
        """Return positive for income, negative for expense"""
        return self.total_amount if self.type == 'INCOME' else -self.total_amount

class TransactionAttachment(models.Model):
    """File attachments for a transaction"""
    transaction = models.ForeignKey(Transaction, on_delete=models.CASCADE, related_name='attachments')
    file = models.FileField(upload_to='transaction_attachments/%Y/%m/')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'transaction_attachments'
        ordering = ['-uploaded_at']

    def __str__(self):
        return f"Attachment for {self.transaction} - {self.file.name}"

    @property
    def filename(self):
        return self.file.name.split('/')[-1]

class CSVImportLog(models.Model):
    """Track CSV imports for online platforms"""
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='csv_import_logs', null=True, blank=True)
    selling_channel = models.ForeignKey(SellingChannel, on_delete=models.PROTECT, default=1) # Default to 'OFFLINE'
    file_name = models.CharField(max_length=255)
    records_processed = models.PositiveIntegerField(default=0)
    records_imported = models.PositiveIntegerField(default=0)
    errors = models.TextField(blank=True)
    imported_by = models.ForeignKey('auth.User', on_delete=models.PROTECT)
    imported_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        db_table = 'csv_import_logs'
        ordering = ['-imported_at']
    
    def __str__(self):
        return f"{self.selling_channel} import - {self.imported_at} ({self.company})"

class ProductMapping(models.Model):
    """
    Maps external platform names to internal Products.
    Example: "Airpods 4/07 (ANC)" -> Product ID 1 (AirPods 4)
    """
    PLATFORMS = [
        ('SHOPEE', 'Shopee'),
        ('LAZADA', 'Lazada'),
        ('TIKTOK', 'TikTok'),
        ('OTHER', 'Other'),
    ]

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='mappings')
    platform_name = models.CharField(max_length=500, db_index=True) # The messy name from Shopee/Lazada

    platform = models.CharField(max_length=20, choices=PLATFORMS, default='OTHER')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'product_mappings'
        # Ensure one platform name doesn't map to multiple internal products
        unique_together = ['platform_name', 'platform'] 

    def __str__(self):
        return f"{self.platform}: {self.platform_name} -> {self.product.sku}"

class ProductAlias(models.Model):
    """
    Maps external platform names/SKUs to internal Django Products.
    """
    # The string we receive from the CSV (e.g., "iPhone 15 Black" or "TT-SKU-001")

    PLATFORMS = [
        ('SHOPEE', 'Shopee'),
        ('LAZADA', 'Lazada'),
        ('TIKTOK', 'TikTok'),
        ('OTHER', 'Other'),
    ]

    external_key = models.CharField(max_length=255, db_index=True) 
    
    # The actual product in your warehouse
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='aliases')
    platform = models.CharField(max_length=20, choices=PLATFORMS, default='OTHER')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Prevent duplicate mappings for the same external string
        unique_together = ['external_key'] 
        verbose_name_plural = "Product Aliases"

    def __str__(self):
        return f"{self.external_key} -> {self.product.name}"

class ImportLog(models.Model):
    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('PROCESSING', 'Processing'),
        ('COMPLETED', 'Completed'),
        ('FAILED', 'Failed'), # General script failure
        ('COMPLETED_WITH_ERRORS', 'Finished (With Errors)'), # Import ran, but some rows failed
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    platform = models.CharField(max_length=50)
    filename = models.CharField(max_length=255)
    
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='PENDING')
    total_records = models.IntegerField(default=0)
    success_count = models.IntegerField(default=0)
    failed_count = models.IntegerField(default=0)
    
    # We will save the generated Error Excel here
    error_file = models.FileField(upload_to='import_errors/', null=True, blank=True)
    # Per-file results for multi-file imports: [{file, status, message, po_id}]
    details = models.JSONField(default=list, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.platform} - {self.created_at}"
    
class WithholdingTaxCert(models.Model):
    INCOME_TYPE_CHOICES = [
        ('1',  '1. เงินเดือน ค่าจ้าง เบี้ยเลี้ยง โบนัส ฯลฯ ตามมาตรา 40(1)'),
        ('2',  '2. ค่าธรรมเนียม ค่านายหน้า ฯลฯ ตามมาตรา 40(2)'),
        ('3',  '3. ค่าแห่งลิขสิทธิ์ ฯลฯ ตามมาตรา 40(3)'),
        ('4a', '4. (ก) ค่าดอกเบี้ย ฯลฯ ตามมาตรา 40(4)(ก)'),
        ('4b', '4. (ข) เงินปันผล ส่วนแบ่งของกำไร ฯลฯ ตามมาตรา 40(4)(ข)'),
        ('6',  '6. อื่นๆ (ระบุ)'),
    ]

    STATUS_CHOICES = [
        ('DRAFT', 'แบบร่าง'),
        ('ISSUED', 'ออกใบรับแล้ว'),
    ]

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name='wht_certs')
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name='wht_certs')
    
    # Link Sources (Nullable: เลือกอย่างใดอย่างหนึ่ง)
    purchase_order = models.OneToOneField(PurchaseOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name='wht_cert')
    transaction = models.OneToOneField(Transaction, on_delete=models.SET_NULL, null=True, blank=True, related_name='wht_cert')
    
    # Running Numbers
    book_number = models.CharField(max_length=20, default='1', verbose_name='เล่มที่') 
    cert_number = models.CharField(max_length=50, verbose_name='เลขที่') 
    
    date_issued = models.DateField(default=timezone.now)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='DRAFT')
    
    # Tax Details
    income_type = models.CharField(max_length=5, choices=INCOME_TYPE_CHOICES, default='6')
    income_description = models.CharField(max_length=200, blank=True, verbose_name="ระบุ (ถ้าเลือกอื่นๆ)")
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=3.00)
    
    # Amounts
    amount_before_tax = models.DecimalField(max_digits=12, decimal_places=2)
    tax_amount = models.DecimalField(max_digits=12, decimal_places=2)
    
    # Extra fields for Excel template (TWI50)
    sequence_no = models.CharField(max_length=10, blank=True, verbose_name="ลำดับที่ในแบบ")
    provident_fund_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="เงินสะสมกองทุนสำรองฯ")
    social_security_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="เงินสมทบประกันสังคม")
    social_security_id = models.CharField(max_length=20, blank=True, verbose_name="เลขบัตรประกันสังคม")

    pdf_file = models.FileField(upload_to='wht_certs/%Y/', null=True, blank=True)
    xlsx_file = models.FileField(upload_to='wht_certs/%Y/', null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'withholding_tax_certs'
        ordering = ['-date_issued', '-cert_number']

    @property
    def total_text_thai(self):
        """แปลงยอดภาษีเป็นตัวอักษรไทย"""
        return bahttext(self.tax_amount)
    
    def save(self, *args, **kwargs):
        # Auto-generate running number if empty
        if not self.cert_number:
            current_year = self.date_issued.year
            
            # Find the last number for THIS company and THIS year
            last_cert = WithholdingTaxCert.objects.filter(
                company=self.company,
                date_issued__year=current_year
            ).exclude(cert_number='').order_by('cert_number').last()
            
            if last_cert and '/' in last_cert.cert_number:
                try:
                    # Example: 2025/0001 -> split -> 0001 -> int -> +1
                    last_seq = int(last_cert.cert_number.split('/')[-1])
                    new_seq = last_seq + 1
                except ValueError:
                    new_seq = 1
            else:
                new_seq = 1
            
            # Format: 2025/0001
            self.cert_number = f"{current_year}/{new_seq:04d}"
            
        super().save(*args, **kwargs)

# ---------------------------------------------------------------------------
# VAT Orders Tracking (Standalone Section)
# ---------------------------------------------------------------------------

class VatOrderBuy(models.Model):
    """Header for imported POS Buy-in data"""
    document_no = models.CharField(max_length=100, unique=True, verbose_name="เลขที่เอกสาร")
    date = models.DateField(default=timezone.now, verbose_name="วันที่ซื้อ")
    supplier_name = models.CharField(max_length=200, blank=True, verbose_name="ชื่อผู้จำหน่าย")
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'vat_order_buy'
        ordering = ['-date', '-document_no']

    def __str__(self):
        return f"{self.document_no} - {self.supplier_name}"


class VatOrderBuyItem(models.Model):
    """Item for imported POS Buy-in data, keyed by Serial No"""
    vat_order = models.ForeignKey(VatOrderBuy, on_delete=models.CASCADE, related_name='items')
    serial_no = models.CharField(max_length=100, unique=True, db_index=True, verbose_name="Serial No")
    product_name = models.CharField(max_length=500, verbose_name="ชื่อสินค้า")
    unit = models.CharField(max_length=50, blank=True, verbose_name="หน่วย")
    purchase_price = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="ราคาซื้อ")
    
    # User editable fields inline in the report
    vat_company = models.CharField(max_length=100, blank=True, default="NONE", verbose_name="บริษัท VAT")
    payment_method_in = models.CharField(max_length=100, blank=True, verbose_name="วิธีชำระ(เข้า)")
    bank_in = models.CharField(max_length=100, blank=True, verbose_name="ธนาคาร(เข้า)")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'vat_order_buy_items'
        ordering = ['-vat_order__date', 'serial_no']

    def __str__(self):
        return f"{self.serial_no} - {self.product_name}"


class VatOrderSale(models.Model):
    """Header for imported POS Sales data"""
    document_no = models.CharField(max_length=100, unique=True, verbose_name="เลขที่เอกสาร")
    date = models.DateField(default=timezone.now, verbose_name="วันที่ขาย")
    customer_name = models.CharField(max_length=200, blank=True, verbose_name="ชื่อลูกค้า")
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'vat_order_sale'
        ordering = ['-date', '-document_no']

    def __str__(self):
        return f"{self.document_no} - {self.customer_name}"


class VatOrderSaleItem(models.Model):
    """Item for imported POS Sales data, keyed by Serial No to match with Buy"""
    vat_order = models.ForeignKey(VatOrderSale, on_delete=models.CASCADE, related_name='items')
    serial_no = models.CharField(max_length=100, db_index=True, verbose_name="Serial No")
    product_name = models.CharField(max_length=500, verbose_name="ชื่อสินค้า")
    unit = models.CharField(max_length=50, blank=True, verbose_name="หน่วย")
    sale_price = models.DecimalField(max_digits=12, decimal_places=2, default=0, verbose_name="ราคาขาย")

    payment_method_out = models.CharField(max_length=100, blank=True, verbose_name="วิธีชำระ(ออก)")
    company_out = models.CharField(max_length=100, blank=True, verbose_name="บริษัท(ออก)")
    tax_invoice_request = models.BooleanField(default=False, verbose_name="ขอใบกำกับภาษี")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'vat_order_sale_items'
        unique_together = ['vat_order', 'serial_no']
        ordering = ['-vat_order__date', 'serial_no']

    def __str__(self):
        return f"{self.serial_no} - {self.product_name}"


# ---------------------------------------------------------------------------
# Bug / Feature Request System
# ---------------------------------------------------------------------------

class BugReport(models.Model):
    TYPE_CHOICES = [('BUG', 'รายงานบั๊ก'), ('FEATURE', 'ขอฟีเจอร์ใหม่')]
    STATUS_CHOICES = [
        ('NEW', 'ใหม่'),
        ('IN_PROGRESS', 'กำลังดำเนินการ'),
        ('RESOLVED', 'แก้ไขแล้ว'),
        ('REJECTED', 'ปฏิเสธ'),
    ]

    title = models.CharField(max_length=200, verbose_name='หัวเรื่อง')
    report_type = models.CharField(max_length=10, choices=TYPE_CHOICES, default='BUG')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='NEW')
    summary = models.TextField(verbose_name='รายละเอียด')
    conversation = models.JSONField(default=list, blank=True)
    degraded = models.BooleanField(default=False)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='bug_reports')
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    admin_notes = models.TextField(blank=True)

    class Meta:
        db_table = 'bug_reports'
        ordering = ['-created_at']

    def __str__(self):
        return f"[{self.report_type}] {self.title}"


class BugReportImage(models.Model):
    bug_report = models.ForeignKey(
        BugReport, on_delete=models.CASCADE, null=True, blank=True, related_name='images'
    )
    image = models.ImageField(upload_to='bug_reports/%Y/%m/')
    session_key = models.CharField(max_length=40, blank=True, db_index=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'bug_report_images'
        ordering = ['uploaded_at']

    def __str__(self):
        return f"Image for {self.bug_report_id or 'draft'}"

def bug_report_file_path(instance, filename):
    import os
    import uuid
    from datetime import date
    ext = os.path.splitext(filename)[1].lower()
    return f'{date.today():%Y/%m}/{uuid.uuid4().hex}{ext}'


class BugReportAttachment(models.Model):
    """Non-image attachment (platform CSV/XLSX etc.). Stored in private storage and
    served only via a login-protected view."""
    ALLOWED_EXTENSIONS = ('.csv', '.xlsx', '.xls', '.txt', '.json', '.pdf', '.zip')
    MAX_SIZE = 20 * 1024 * 1024  # 20 MB

    bug_report = models.ForeignKey(
        BugReport, on_delete=models.CASCADE, null=True, blank=True, related_name='attachments'
    )
    file = models.FileField(upload_to=bug_report_file_path, storage=PrivateMediaStorage())
    original_name = models.CharField(max_length=255)
    size = models.PositiveIntegerField(default=0)
    session_key = models.CharField(max_length=40, blank=True, db_index=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'bug_report_attachments'
        ordering = ['uploaded_at']

    def __str__(self):
        return self.original_name


@receiver(post_delete, sender=BugReportAttachment)
@receiver(post_delete, sender=BugReportImage)
def _delete_bug_report_file(sender, instance, **kwargs):
    """Remove the stored file when a row is deleted (queryset delete and CASCADE included)."""
    f = instance.file if sender is BugReportAttachment else instance.image
    if f:
        f.delete(save=False)


# ---------------------------------------------------------------------------
# Customer tax invoice requests (public form, no login)
# ---------------------------------------------------------------------------

class TaxInvoiceRequest(models.Model):
    """A customer's request for a full tax invoice, matched to imported orders by order ID."""
    CUSTOMER_TYPE_CHOICES = [('PERSON', 'บุคคลธรรมดา'), ('COMPANY', 'นิติบุคคล')]
    STATUS_CHOICES = [
        ('NEW', 'รอ Match ออเดอร์'),
        ('MATCHED', 'พบออเดอร์แล้ว'),
        ('ISSUED', 'ออกเอกสารแล้ว'),
        ('REJECTED', 'ยกเลิก/ปฏิเสธ'),
    ]
    # Still waiting on the accountant; a resubmit for the same order updates these
    OPEN_STATUSES = ('NEW', 'MATCHED')

    customer_type = models.CharField(max_length=10, choices=CUSTOMER_TYPE_CHOICES, default='PERSON', verbose_name='ประเภทผู้เสียภาษี')
    name = models.CharField(max_length=200, verbose_name='ชื่อ / นามบริษัท')
    tax_id = models.CharField(max_length=13, verbose_name='เลขประจำตัวผู้เสียภาษี')
    is_head_office = models.BooleanField(default=True, verbose_name='สำนักงานใหญ่')
    branch_number = models.CharField(max_length=5, blank=True, default='', verbose_name='สาขาที่')
    phone = models.CharField(max_length=20, verbose_name='เบอร์โทรที่ติดต่อได้')
    email = models.EmailField(verbose_name='E-mail')
    address_no = models.CharField(max_length=255, verbose_name='ที่อยู่เลขที่')
    subdistrict = models.CharField(max_length=100, verbose_name='ตำบล / แขวง')
    district = models.CharField(max_length=100, verbose_name='อำเภอ / เขต')
    province = models.CharField(max_length=100, verbose_name='จังหวัด')
    postcode = models.CharField(max_length=5, verbose_name='รหัสไปรษณีย์')
    channel = models.ForeignKey(SellingChannel, on_delete=models.PROTECT, related_name='tax_requests', verbose_name='ช่องทางการสั่งซื้อ')
    order_id = models.CharField(max_length=100, db_index=True, verbose_name='หมายเลขออเดอร์')

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='NEW')
    invoices = models.ManyToManyField('Invoice', blank=True, related_name='tax_requests')
    matched_at = models.DateTimeField(null=True, blank=True)
    staff_note = models.TextField(blank=True, verbose_name='หมายเหตุ')
    submitted_ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        db_table = 'tax_invoice_requests'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.order_id} — {self.name}"

    @property
    def branch_label(self):
        return 'สำนักงานใหญ่' if self.is_head_office else f'สาขาที่ {self.branch_number}'

    @property
    def full_address(self):
        # Bangkok uses แขวง/เขต; elsewhere ตำบล/อำเภอ
        bkk = 'กรุงเทพ' in self.province
        return (f"{self.address_no} {'แขวง' if bkk else 'ตำบล'}{self.subdistrict} "
                f"{'เขต' if bkk else 'อำเภอ'}{self.district} "
                f"{'' if bkk else 'จังหวัด'}{self.province} {self.postcode}")


class StockMatchLog(models.Model):
    """One link of an online sale line to the stock item actually shipped. Undo puts it back."""
    REASON_CHOICES = [
        ('CHAT_CHANGE', 'ลูกค้าเปลี่ยนรุ่น/สีทางแชท'),
        ('AS_SHIPPED', 'ผูกสินค้าตามที่จัดส่งจริง'),
        ('NAME_MISMATCH', 'ชื่อในแพลตฟอร์มไม่ตรงกับรหัสสต็อก'),
        ('OTHER', 'อื่นๆ'),
    ]
    # These need a note: which chat / what happened
    NOTE_REQUIRED = ('CHAT_CHANGE', 'OTHER')

    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name='stock_match_logs')
    invoice_item = models.ForeignKey(InvoiceItem, on_delete=models.CASCADE, related_name='stock_match_logs')
    # Platform line as imported, kept even if the line changes later
    platform_sku = models.CharField(max_length=255, blank=True)
    platform_item_name = models.TextField(blank=True)
    quantity = models.PositiveIntegerField()
    old_product = models.ForeignKey('Product', on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    old_purchase_item = models.ForeignKey(PurchaseItem, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    new_product = models.ForeignKey('Product', on_delete=models.PROTECT, related_name='+')
    new_purchase_item = models.ForeignKey(PurchaseItem, on_delete=models.PROTECT, related_name='+')
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2)
    reason = models.CharField(max_length=20, choices=REASON_CHOICES)
    note = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey('auth.User', on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    undone_at = models.DateTimeField(null=True, blank=True)
    undone_by = models.ForeignKey('auth.User', on_delete=models.PROTECT, null=True, blank=True, related_name='+')

    class Meta:
        db_table = 'stock_match_logs'
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"{self.invoice.invoice_number}: {self.new_product.sku} x {self.quantity}"


def bank_statement_file_path(instance, filename):
    from datetime import date
    return f'bank_statements/{date.today():%Y/%m}/{filename}'


class BankAccount(models.Model):
    """A bank account whose statement PDFs are uploaded (ticket #24)."""
    BANK_CHOICES = [
        ('SCB', 'ไทยพาณิชย์ (SCB)'), ('SCB_CORP', 'ไทยพาณิชย์ นิติบุคคล (SCB Business)'),
        ('KBANK', 'กสิกรไทย (KBANK)'), ('BBL', 'กรุงเทพ (BBL)'), ('TTB', 'ทีทีบี (TTB)'),
    ]
    bank = models.CharField(max_length=10, choices=BANK_CHOICES)
    account_number = models.CharField(max_length=20, unique=True, verbose_name='เลขที่บัญชี')  # digits only
    name = models.CharField(max_length=120, verbose_name='ชื่อที่แสดง')
    owner_name = models.CharField(max_length=200, blank=True, verbose_name='ชื่อเจ้าของบัญชี')
    company = models.ForeignKey(Company, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='bank_accounts', verbose_name='บริษัท')
    # Fernet token (utils_bank_statement.encrypt_password); never shown back
    pdf_password = models.TextField(blank=True)
    is_active = models.BooleanField(default=True, verbose_name='ใช้งาน')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'bank_accounts'
        ordering = ['name']

    def __str__(self):
        return self.name

    @property
    def number_display(self):
        n = self.account_number
        return f'{n[:3]}-{n[3]}-{n[4:9]}-{n[9:]}' if len(n) == 10 else n


class BankStatementFile(models.Model):
    """One uploaded statement PDF; the same file uploaded twice is kept once."""
    account = models.ForeignKey(BankAccount, on_delete=models.CASCADE, related_name='files')
    file = models.FileField(upload_to=bank_statement_file_path, storage=PrivateMediaStorage(), blank=True)
    original_name = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64)
    size = models.PositiveIntegerField(default=0)
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    opening_balance = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    row_count = models.PositiveIntegerField(default=0)
    new_rows = models.PositiveIntegerField(default=0)
    warnings = models.TextField(blank=True)
    uploaded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'bank_statement_files'
        ordering = ['-uploaded_at']
        constraints = [models.UniqueConstraint(fields=['account', 'sha256'], name='uniq_bank_statement_file')]

    def __str__(self):
        return self.original_name


class BankTransaction(models.Model):
    """One statement row. Money in or out, never both."""
    account = models.ForeignKey(BankAccount, on_delete=models.CASCADE, related_name='transactions')
    source = models.ForeignKey(BankStatementFile, on_delete=models.SET_NULL, null=True, related_name='transactions')
    date = models.DateField(db_index=True)
    time = models.TimeField(null=True, blank=True)
    seq = models.PositiveIntegerField(default=0)  # order within the statement, for rows at the same minute
    code = models.CharField(max_length=60, blank=True)
    channel = models.CharField(max_length=80, blank=True)
    cheque_no = models.CharField(max_length=30, blank=True)
    withdrawal = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    deposit = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    balance = models.DecimalField(max_digits=15, decimal_places=2)
    description = models.TextField(blank=True)
    note = models.CharField(max_length=500, blank=True)
    note_updated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    note_updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'bank_transactions'
        ordering = ['date', 'time', 'seq']
        indexes = [models.Index(fields=['account', 'date'])]

    def __str__(self):
        return f'{self.account} {self.date} {self.withdrawal or self.deposit}'


class BankPendingNote(models.Model):
    """A note from the old Google Sheet whose statement row is not uploaded yet; applied on import."""
    account_number = models.CharField(max_length=20, db_index=True)
    date = models.DateField()
    time = models.TimeField(null=True, blank=True)
    amount = models.DecimalField(max_digits=15, decimal_places=2)
    balance = models.DecimalField(max_digits=15, decimal_places=2)
    note = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'bank_pending_notes'

    @property
    def key(self):
        return (self.account_number, self.date, self.time, self.amount, self.balance)


# ---------------------------------------------------------------------------
# Shop-front documents: quotation, receipt, warranty letter (ticket #25)
# ---------------------------------------------------------------------------

def shop_image_path(instance, filename):
    import os
    import uuid
    ext = os.path.splitext(filename)[1].lower() or '.png'
    return f'shops/{uuid.uuid4().hex}{ext}'


class Shop(models.Model):
    """A retail shop that issues customer documents. Not a legal company: no VAT, no stock."""
    code = models.SlugField(max_length=20, unique=True)
    name = models.CharField(max_length=100, verbose_name='ชื่อร้าน')
    address = models.TextField(blank=True, verbose_name='ที่อยู่')
    phone = models.CharField(max_length=50, blank=True, verbose_name='โทร')
    email = models.CharField(max_length=100, blank=True, verbose_name='อีเมล')
    logo = models.ImageField(upload_to=shop_image_path, storage=PrivateMediaStorage(), blank=True, null=True)
    signature = models.ImageField(upload_to=shop_image_path, storage=PrivateMediaStorage(), blank=True, null=True,
                                  verbose_name='ลายเซ็น')
    # Blank = the letter keeps the signature picture that is inside the shop's Word file
    letter_signature = models.ImageField(upload_to=shop_image_path, storage=PrivateMediaStorage(), blank=True, null=True,
                                         verbose_name='ลายเซ็นหนังสือรับประกัน')
    warranty_terms = models.TextField(blank=True, verbose_name='เงื่อนไขการรับประกัน (ท้ายใบเสร็จ)')
    # Warranty letter: the shop name as written in the letter and the 4 footer contacts (phone, LINE, TikTok, store)
    letter_name = models.CharField(max_length=100, blank=True, verbose_name='ชื่อร้านในหนังสือรับประกัน')
    contact_phone = models.CharField(max_length=50, blank=True, verbose_name='โทร (ท้ายหนังสือ)')
    contact_line = models.CharField(max_length=50, blank=True, verbose_name='LINE')
    contact_tiktok = models.CharField(max_length=50, blank=True, verbose_name='TikTok')
    contact_shop = models.CharField(max_length=50, blank=True, verbose_name='ชื่อร้านค้าออนไลน์')
    sort_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = 'shops'
        ordering = ['sort_order', 'id']

    def __str__(self):
        return self.name

    @property
    def letter_title(self):
        return self.letter_name or self.name

    @property
    def footer_contacts(self):
        """(icon, text) pairs printed at the foot of the warranty letter; blank ones are skipped."""
        return [(icon, v) for icon, v in (('phone', self.contact_phone), ('line', self.contact_line),
                                          ('tiktok', self.contact_tiktok), ('shop', self.contact_shop)) if v]


class ShopDocument(models.Model):
    DOC_TYPES = [('QUOTATION', 'ใบเสนอราคา'), ('RECEIPT', 'ใบเสร็จรับเงิน'), ('WARRANTY', 'หนังสือรับประกัน')]
    STATUS_CHOICES = [('ACTIVE', 'ใช้งาน'), ('CANCELLED', 'ยกเลิก')]
    WARRANTY_TYPES = [('GENERAL', 'ทั่วไป'), ('SAMSUNG', 'Samsung'), ('APPLE', 'Apple')]
    SERIES = {'QUOTATION': 'SV', 'RECEIPT': 'SV', 'WARRANTY': 'WR'}

    shop = models.ForeignKey(Shop, on_delete=models.PROTECT, related_name='documents')
    doc_type = models.CharField(max_length=10, choices=DOC_TYPES)
    number = models.CharField(max_length=20)
    date = models.DateField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='ACTIVE')
    customer_name = models.CharField(max_length=200, blank=True)
    customer_address = models.TextField(blank=True)
    customer_phone = models.CharField(max_length=50, blank=True)
    payment_note = models.CharField(max_length=200, blank=True, verbose_name='โอนชำระ')
    terms = models.TextField(blank=True, verbose_name='เงื่อนไขการรับประกัน')
    remark = models.TextField(blank=True)
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    source = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='derived',
                               help_text='The quotation or receipt this document was made from')
    # Warranty letter
    warranty_type = models.CharField(max_length=10, choices=WARRANTY_TYPES, blank=True)
    product_text = models.CharField(max_length=300, blank=True, verbose_name='รุ่นสินค้า')
    serial_no = models.CharField(max_length=100, blank=True)
    activated_on = models.DateField(null=True, blank=True, verbose_name='วันที่เปิดใช้งานจริง')
    warranty_months = models.PositiveSmallIntegerField(null=True, blank=True)
    warranty_until = models.DateField(null=True, blank=True)
    warranty_reason = models.TextField(blank=True)
    # Audit trail
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='shop_documents')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)
    printed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    printed_at = models.DateTimeField(null=True, blank=True)
    print_count = models.PositiveIntegerField(default=0)
    cancelled_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'shop_documents'
        ordering = ['-date', '-id']
        constraints = [models.UniqueConstraint(fields=['shop', 'number'], name='uniq_shop_document_number')]
        indexes = [models.Index(fields=['doc_type', 'date'])]

    def __str__(self):
        return f'{self.get_doc_type_display()} {self.number}'

    @property
    def is_warranty(self):
        return self.doc_type == 'WARRANTY'

    @property
    def is_cancelled(self):
        return self.status == 'CANCELLED'

    @property
    def search_text(self):
        return ' '.join(filter(None, [self.number, self.customer_name, self.customer_phone, self.serial_no]))


class ShopDocumentItem(models.Model):
    document = models.ForeignKey(ShopDocument, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    product_name = models.CharField(max_length=300)
    detail = models.CharField(max_length=300, blank=True, help_text='Second line: serial number etc.')
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    sort = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = 'shop_document_items'
        ordering = ['sort', 'id']

    def __str__(self):
        return self.product_name
