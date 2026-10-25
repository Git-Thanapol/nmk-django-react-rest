from decimal import Decimal

from django import forms
from django.forms import inlineformset_factory
from django.utils import timezone
from .models import Vendor, Product, Transaction,PurchaseOrder, PurchaseItem, Product, Invoice, InvoiceItem,Company
from django.core.validators import FileExtensionValidator
from django import forms
from django import forms
from .models import PurchaseOrder, Company # <--- Make sure Company is imported
from .models import PurchaseCreditNote, SalesCreditNote, SellingChannel, TaxInvoiceRequest

class VendorForm(forms.ModelForm):
    company_selection = forms.CharField(
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-control', 
            'list': 'company_list',
            'placeholder': 'เลือกบริษัท (เว้นว่างได้)...',
            'autocomplete': 'off'
        })
    )

    class Meta:
        model = Vendor
        fields = ['name', 'contact_person', 'phone', 'email', 'address', 'national_id', 'tax_id', 'branch_number', 'is_active']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ชื่อผู้ขาย / บริษัท'}),
            'contact_person': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ชื่อผู้ติดต่อ'}),
            'phone': forms.TextInput(attrs={'class': 'form-control', 'placeholder': '081-234-5678'}),
            'email': forms.EmailInput(attrs={'class': 'form-control', 'placeholder': 'vendor@email.com'}),
            'address': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'ที่อยู่ผู้ขาย'}),
            'national_id': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เลขประจำตัวประชาชน 13 หลัก', 'maxlength': '13'}),
            'tax_id': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เลขประจำตัวผู้เสียภาษีอากรไม่ต้องมีขีด', 'maxlength': '13'}),
            'branch_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เว้นว่าง = สำนักงานใหญ่ เช่น 00055', 'maxlength': '5'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def clean_branch_number(self):
        raw = (self.cleaned_data.get('branch_number') or '').strip()
        if not raw:
            return ''
        if not raw.isdigit():
            raise forms.ValidationError('สาขาที่ต้องเป็นตัวเลข เช่น 00055')
        return '' if int(raw) == 0 else raw.zfill(5)

    # ADD THIS METHOD
    def __init__(self, *args, **kwargs):
        super(VendorForm, self).__init__(*args, **kwargs)
        # If we are editing an existing vendor (instance exists and has a company)
        if self.instance and self.instance.pk and self.instance.company:
            # Pre-fill the custom company_selection field
            self.fields['company_selection'].initial = self.instance.company.name

class ProductForm(forms.ModelForm):
    # Override category to allow custom input (Select or Type)
    category = forms.CharField(
        required=True,
        widget=forms.TextInput(attrs={
            'class': 'form-control', 
            'list': 'category_list', 
            'placeholder': 'เลือกประเภท หรือ เพิ่มประเภทใหม่...',
            'autocomplete': 'off'
        })
    )

    class Meta:
        model = Product
        fields = ['sku', 'name', 'description', 'category', 'cost_price', 'selling_price', 'is_active', 'company']
        widgets = {
            'sku': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'รหัสสินค้า (SKU) ต้องไม่ซ้ำ'}),
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ระบุชื่อสินค้า...'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'ระบุรายละเอียดสินค้า...'}),
            'cost_price': forms.NumberInput(attrs={'class': 'form-control', 'step': '1'}),
            'selling_price': forms.NumberInput(attrs={'class': 'form-control', 'step': '1'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'company': forms.Select(attrs={'class': 'form-select'}),
        }
        labels = {
            'company': 'Company (Optional)',
            'sku': 'SKU Code'
        }

    def clean_sku(self):
        """Ensure SKU is unique, but allow the same SKU if we are editing the same instance."""
        sku = self.cleaned_data.get('sku')
        instance = self.instance
        
        # Check if SKU exists in other products
        qs = Product.objects.filter(sku=sku)
        if instance and instance.pk:
            qs = qs.exclude(pk=instance.pk)
            
        if qs.exists():
            raise forms.ValidationError(f"SKU '{sku}' นี้มีอยู่ในระบบแล้ว กรุณาใช้รหัสอื่น.")
        return sku
    
class TransactionForm(forms.ModelForm):
    class Meta:
        model = Transaction
        fields = ['transaction_number', 'transaction_date', 'type', 'category', 'amount', 'discount_amount', 'tax_percent',
                  'tax_sequence_number', 'tax_sender_date', 'reference', 'description', 'company', 'vendor']
        widgets = {
            'transaction_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ตัวอย่างเช่น .. TX-2024-001'}),
            'transaction_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
            'type': forms.Select(attrs={'class': 'form-select'}),
            'category': forms.Select(attrs={'class': 'form-select'}),
            'amount': forms.NumberInput(attrs={'class': 'form-control text-end', 'step': '0.01', 'placeholder': '0.00', 'id': 'tx_amount'}),
            'discount_amount': forms.NumberInput(attrs={'class': 'form-control text-end', 'step': '0.01', 'min': '0', 'id': 'tx_discount'}),
            'tax_percent': forms.NumberInput(attrs={'class': 'form-control text-end', 'step': '0.01', 'min': '0', 'id': 'tx_tax_percent'}),
            'tax_sequence_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เลขที่ลำดับภาษี'}),
            'tax_sender_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
            'reference': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เลขที่ใบเสร็จ / ใบกำกับภาษีของผู้ขาย'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 2, 'placeholder': 'อธิบายรายละเอียด...'}),
            'company': forms.Select(attrs={'class': 'form-select'}),
            'vendor': forms.Select(attrs={'class': 'form-select'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Set default date to today if not editing
        self.fields['company'].queryset = Company.objects.filter(is_active=True).only('id', 'name')
        self.fields['vendor'].queryset = Vendor.objects.filter(is_active=True)
        self.fields['discount_amount'].required = False
        self.fields['tax_percent'].required = False
        if not self.instance.pk:

            from django.utils import timezone
            self.fields['transaction_date'].initial = timezone.now().date()
            self.fields['tax_percent'].initial = Decimal('7.00')

    def clean(self):
        cleaned = super().clean()
        cleaned['discount_amount'] = cleaned.get('discount_amount') or Decimal('0')
        cleaned['tax_percent'] = cleaned.get('tax_percent') or Decimal('0')
        if cleaned['discount_amount'] > (cleaned.get('amount') or 0):
            self.add_error('discount_amount', 'ส่วนลดต้องไม่เกินจำนวนเงิน')
        if (cleaned['tax_percent'] > 0 and cleaned.get('type') == 'EXPENSE'
                and not (cleaned.get('reference') and cleaned.get('vendor'))):
            self.add_error('reference', 'รายจ่ายที่มีภาษีซื้อ ต้องระบุผู้ขายและเลขที่ใบกำกับภาษี เพื่อแสดงในรายงานภาษีซื้อ')
        return cleaned

class PurchaseOrderForm(forms.ModelForm):
    class Meta:
        model = PurchaseOrder
        fields = ['po_number', 'vendor', 'order_date', 'purchase_type', 'company', 
                  'expected_delivery_date', 'tax_include', 'tax_percent', 'discount_amount', 'notes',
                  'status', 'tax_sender_date', 'tax_sequence_number']
        widgets = {
            'po_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ระบุรหัสคำสั่งซื้อ เช่น PO-2024-XXXX'}),
            'vendor': forms.Select(attrs={'class': 'form-select'}),
            'purchase_type': forms.Select(attrs={'class': 'form-select'}),
            'status': forms.Select(attrs={'class': 'form-select'}),
            'tax_include': forms.CheckboxInput(attrs={'class': 'form-check-input', 'id': 'id_tax_include'}),
            'tax_percent': forms.NumberInput(attrs={'class': 'form-control', 'id': 'id_tax_percent', 'step': '0.01'}),
            'discount_amount': forms.NumberInput(attrs={'class': 'form-control form-control-sm text-end', 'id': 'id_discount_amount', 'step': '0.01', 'min': '0'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'tax_sequence_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ระบุเลขที่ลำดับภาษี'}),
            'company': forms.Select(attrs={'class': 'form-select'}),
            
            # Date Pickers
            'order_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
            'expected_delivery_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
            'tax_sender_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
        }
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        
        # 1. Filter Company Dropdown (Only Active Companies)
        # This overrides the default "All Companies" list
        self.fields['vendor'].queryset = Vendor.objects.filter(is_active=True)
        self.fields['company'].queryset = Company.objects.filter(is_active=True).only('id', 'name')
        self.fields['discount_amount'].required = False

        # PENDING_REVIEW is set only by PDF import; never offered as a manual choice
        if self.instance.status != 'PENDING_REVIEW' or not self.instance.pk:
            self.fields['status'].choices = [
                c for c in self.fields['status'].choices if c[0] != 'PENDING_REVIEW'
            ]

        # 2. Set default date (Your existing logic)
        if not self.instance.pk:
            from django.utils import timezone
            self.fields['order_date'].initial = timezone.now().date()

    def clean_discount_amount(self):
        discount = self.cleaned_data.get('discount_amount') or 0
        if discount < 0:
            raise forms.ValidationError('ส่วนลดต้องไม่ติดลบ')
        return discount

class PurchaseCreditNoteForm(forms.ModelForm):
    class Meta:
        model = PurchaseCreditNote
        fields = ['credit_note_number', 'issue_date', 'reason', 'tax_sequence_number', 'tax_sender_date', 'notes']
        widgets = {
            'credit_note_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เช่น CN-2026-0001'}),
            'issue_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
            'reason': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เช่น คืนสินค้าชำรุด'}),
            'tax_sequence_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ระบุเลขที่ลำดับภาษี'}),
            'tax_sender_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company
        if not self.instance.pk:
            self.fields['issue_date'].initial = timezone.now().date()

    def clean_credit_note_number(self):
        number = self.cleaned_data['credit_note_number'].strip()
        if PurchaseCreditNote.objects.filter(company=self.company, credit_note_number=number).exists():
            raise forms.ValidationError('เลขที่ใบลดหนี้นี้มีอยู่แล้วในบริษัทนี้')
        return number

class SalesCreditNoteForm(forms.ModelForm):
    class Meta:
        model = SalesCreditNote
        fields = ['credit_note_number', 'issue_date', 'reason', 'saleperson', 'tax_sequence_number', 'tax_sender_date', 'notes']
        widgets = {
            'credit_note_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เช่น RT1-691012'}),
            'issue_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
            'reason': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เช่น ลูกค้าคืนสินค้าชำรุด'}),
            'saleperson': forms.TextInput(attrs={'class': 'form-control'}),
            'tax_sequence_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ระบุเลขที่ลำดับภาษี'}),
            'tax_sender_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company
        if not self.instance.pk:
            self.fields['issue_date'].initial = timezone.now().date()

    def clean_credit_note_number(self):
        number = self.cleaned_data['credit_note_number'].strip()
        if SalesCreditNote.objects.filter(company=self.company, credit_note_number=number).exists():
            raise forms.ValidationError('เลขที่ใบลดหนี้นี้มีอยู่แล้วในบริษัทนี้')
        return number

class PurchaseItemForm(forms.ModelForm):
    class Meta:
        model = PurchaseItem
        fields = ['product', 'quantity', 'unit_cost']
        widgets = {
            'product': forms.Select(attrs={'class': 'form-select product-select'}),
            'quantity': forms.NumberInput(attrs={'class': 'form-control qty', 'min': '1'}),
            'unit_cost': forms.NumberInput(attrs={'class': 'form-control price', 'step': '1'}),
        }

# Logic: Link Parent (PurchaseOrder) to Child (PurchaseItem)
PurchaseItemFormSet = inlineformset_factory(
    PurchaseOrder, 
    PurchaseItem, 
    form=PurchaseItemForm,
    extra=1,       # Show 1 empty row by default
    can_delete=True # Allow deleting rows
)

class InvoiceForm(forms.ModelForm):
    class Meta:
        model = Invoice
        fields = [
            'doc_type', 'invoice_number', 'vendor', 'invoice_date', 'platform_name', 'company',
            'status', 'tax_include', 'tax_percent', 'discount_amount', 'notes',
            'tax_sender_date', 'tax_sequence_number', 'saleperson', 'payment_terms', 'due_date'
        ]
        widgets = {
            'doc_type': forms.Select(attrs={'class': 'form-select', 'id': 'id_doc_type'}),
            'payment_terms': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เช่น เงินสด / เครดิต 30 วัน'}),
            'due_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
            'invoice_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'INV-2024-XXXX'}),
            'vendor': forms.Select(attrs={'class': 'form-select'}),
            'company': forms.Select(attrs={'class': 'form-select'}),
            'status': forms.Select(attrs={'class': 'form-select'}),
            'platform_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ระบุช่องทางการขาย'}),
            
            'tax_include': forms.CheckboxInput(attrs={'class': 'form-check-input', 'id': 'id_tax_include'}),
            'tax_percent': forms.NumberInput(attrs={'class': 'form-control', 'id': 'id_tax_percent', 'step': '0.01'}),
            
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'tax_sequence_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ระบุเลขที่ลำดับภาษี'}),
            'saleperson': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'ระบุชื่อผู้ขาย'}),

            # Date Pickers with YYYY-MM-DD enforcement
            'invoice_date': forms.DateInput(
                attrs={'class': 'form-control', 'type': 'date'}, 
                format='%Y-%m-%d'
            ),
            'tax_sender_date': forms.DateInput(
                attrs={'class': 'form-control', 'type': 'date'}, 
                format='%Y-%m-%d'
            ),
        }
        labels = {
            'status': 'Status',
            'platform_name': 'Platform / Channel',
            'vendor': 'Customer / Vendor',
        }
            
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # Filter active companies and vendors
        self.fields['vendor'].queryset = Vendor.objects.filter(is_active=True)
        self.fields['company'].queryset = Company.objects.filter(is_active=True).only('id', 'name')

        # Set Initial Defaults
        if not self.instance.pk:
            self.fields['invoice_date'].initial = timezone.now().date()
            self.fields['status'].initial = 'UNPRINTED'
        else:
            # Changing type would skip the conversion rules; convert instead
            self.fields['doc_type'].disabled = True
        # Older clients post no type: they mean a receipt / tax invoice
        self.fields['doc_type'].required = False
        self.fields['discount_amount'].required = False
        # CONVERTED is set by the system when a later document takes over
        if self.instance.status != 'CONVERTED':
            self.fields['status'].choices = [c for c in self.fields['status'].choices if c[0] != 'CONVERTED']

    def clean(self):
        cleaned = super().clean()
        # No discount posted: keep the saved one (0 for a new document)
        if cleaned.get('discount_amount') is None:
            cleaned['discount_amount'] = self.instance.discount_amount or Decimal('0')
        number = (cleaned.get('invoice_number') or '').strip()
        company = cleaned.get('company') or Company.objects.first()
        doc_type = cleaned.get('doc_type') or self.instance.doc_type or 'RECEIPT'
        cleaned['doc_type'] = doc_type
        if number:
            cleaned['invoice_number'] = number
            dup = Invoice.objects.filter(company=company, doc_type=doc_type, invoice_number=number)
            if self.instance.pk:
                dup = dup.exclude(pk=self.instance.pk)
            if dup.exists():
                self.add_error('invoice_number', f'เลขที่ {number} มีอยู่แล้วใน{dict(Invoice.DOC_TYPE_CHOICES)[doc_type]}ของบริษัทนี้')
        return cleaned

    def validate_unique(self):
        # Checked in clean() with a Thai message (company may be filled in by the view)
        pass

class InvoiceItemCustomChoiceField(forms.ModelChoiceField):
    """Custom field to display detailed stock info in the dropdown"""
    def label_from_instance(self, obj):
        # Display: Product Name | PO Number | Cost | Remaining Stock
        return f"{obj.product.name} | PO: {obj.purchase_order.po_number} | Stock: {obj.remaining_quantity} | Cost: {obj.unit_cost}"

class InvoiceItemForm(forms.ModelForm):
    # 1. Product Field (User selects this first when adding manually)
    product = forms.ModelChoiceField(
        queryset=Product.objects.filter(is_active=True),
        widget=forms.Select(attrs={'class': 'form-select product-select'}),
        required=False
    )

    # 2. Batch Field (Optional - filtered by JS on frontend)
    purchase_item = forms.ModelChoiceField(
        queryset=PurchaseItem.objects.filter(remaining_quantity__gt=0),
        widget=forms.Select(attrs={'class': 'form-select batch-select'}),
        required=False, # Allow blank (Backend will handle auto-assign)
        empty_label="Auto-Assign (FIFO) or Select Batch"
    )

    class Meta:
        model = InvoiceItem
        fields = ['product', 'purchase_item', 'sku', 'item_name', 'quantity', 'unit_price', 'note', 'deposit_invoice']
        widgets = {
            'deposit_invoice': forms.HiddenInput(),
            'note': forms.TextInput(attrs={'class': 'form-control form-control-sm item-note', 'placeholder': 'ข้อความย่อย (ไม่บังคับ) เช่น Color Pink', 'maxlength': '255'}),
            'quantity': forms.NumberInput(attrs={'class': 'form-control qty', 'min': '1'}),
            'unit_price': forms.NumberInput(attrs={'class': 'form-control price', 'step': '0.01'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Additional logic can be added here if needed
        # Mapping for batch-product logic will be handled in the template via JS/Loop

# The Formset remains the same
InvoiceItemFormSet = inlineformset_factory(
    Invoice, 
    InvoiceItem, 
    form=InvoiceItemForm,
    fk_name='invoice',
    extra=1, 
    can_delete=True
)

class ImportFileForm(forms.Form):
    import_file = forms.FileField(
        label="Select Data File",
        help_text="Supported formats: .csv, .xlsx, .xls",
        validators=[FileExtensionValidator(allowed_extensions=['csv', 'xlsx', 'xls'])],
        widget=forms.FileInput(attrs={'class': 'form-control', 'accept': '.csv, .xlsx, .xls'})
    )
    # Hidden field to track which platform is being imported
    platform = forms.CharField(widget=forms.HiddenInput(), initial='tiktok')

class ReportFilterForm(forms.Form):
    REPORT_BASIS_CHOICES = [
        ('create_date', 'ตามวันที่เอกสาร (Document Date)'),
        ('tax_date', 'ตามวันที่ยื่นภาษี (Tax Filing Date)'),
    ]

    # Changed from ModelChoiceField to ChoiceField to support "All" manually
    company = forms.ChoiceField(
        choices=[], # Populated in __init__
        widget=forms.Select(attrs={'class': 'form-select'}),
        label="Select Company",
        required=True
    )
    
    report_basis = forms.ChoiceField(
        choices=REPORT_BASIS_CHOICES,
        widget=forms.Select(attrs={'class': 'form-select'}),
        label="Report Basis",
        initial='create_date'
    )
    start_date = forms.DateField(
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
        label="Start Date"
    )
    end_date = forms.DateField(
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}),
        label="End Date"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 1. Fetch companies
        companies = Company.objects.filter(is_active=True).order_by('name')
        
        # 2. Create Custom Choices: [('all', '--- All Companies ---'), (1, 'Company A'), ...]
        company_choices = [('all', '--- ทุกบริษัท (All Companies) ---')]
        company_choices += [(c.id, c.name) for c in companies]
        
        self.fields['company'].choices = company_choices

class CompanyForm(forms.ModelForm):
    class Meta:
        model = Company
        fields = ['name', 'nick_name', 'national_id', 'tax_id', 'address', 'phone', 'email', 'is_active']
        labels = {
            'name': 'ชื่อบริษัท (จดทะเบียน)',
            'nick_name': 'ชื่อย่อ / ชื่อเรียก',
            'national_id': 'เลขประจำตัวประชาชน (กรรมการ/50ทวิ)',
            'tax_id': 'เลขประจำตัวผู้เสียภาษี',
            'address': 'ที่อยู่บริษัท (สำหรับออกใบกำกับภาษี)',
            'phone': 'เบอร์โทรศัพท์',
            'email': 'อีเมล',
            'is_active': 'เปิดใช้งาน (Active)'
        }
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เช่น บริษัท เคไอที23 จำกัด'}),
            'nick_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เช่น KIT23'}),
            'national_id': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'เลขบัตรประชาชน 13 หลัก', 'maxlength': '13'}),
            'tax_id': forms.TextInput(attrs={'class': 'form-control'}),
            'address': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'phone': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input', 'role': 'switch'}),
        }

class TaxInvoiceRequestForm(forms.ModelForm):
    """Public customer form; digits-only fields accept dashes and spaces."""
    OFFICE_CHOICES = [('HEAD', 'สำนักงานใหญ่'), ('BRANCH', 'สาขาที่')]
    office = forms.ChoiceField(choices=OFFICE_CHOICES, initial='HEAD', widget=forms.RadioSelect, label='สำนักงานใหญ่ / สาขา')

    class Meta:
        model = TaxInvoiceRequest
        fields = ['customer_type', 'name', 'tax_id', 'branch_number', 'phone', 'email',
                  'address_no', 'subdistrict', 'district', 'province', 'postcode', 'channel', 'order_id']
        widgets = {
            'customer_type': forms.RadioSelect,
            'tax_id': forms.TextInput(attrs={'inputmode': 'numeric', 'placeholder': '13 หลัก'}),
            'branch_number': forms.TextInput(attrs={'inputmode': 'numeric', 'placeholder': 'เช่น 00001'}),
            'phone': forms.TextInput(attrs={'inputmode': 'tel', 'placeholder': 'เช่น 0812345678'}),
            'email': forms.EmailInput(attrs={'placeholder': 'example@email.com'}),
            'postcode': forms.TextInput(attrs={'inputmode': 'numeric'}),
            'order_id': forms.TextInput(attrs={'placeholder': 'เลขคำสั่งซื้อจากแอป'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Dashes and spaces are allowed on input; clean_* strips them before the length checks
        for name in ('tax_id', 'phone', 'postcode'):
            self.fields[name].validators = []
            self.fields[name].widget.attrs.pop('maxlength', None)
        self.fields['channel'].queryset = SellingChannel.objects.filter(is_active=True)
        self.fields['channel'].empty_label = '-- เลือกช่องทาง --'
        self.fields['customer_type'].choices = TaxInvoiceRequest.CUSTOMER_TYPE_CHOICES
        if self.instance.pk:
            self.fields['office'].initial = 'HEAD' if self.instance.is_head_office else 'BRANCH'
        for name, field in self.fields.items():
            if not isinstance(field.widget, forms.RadioSelect):
                field.widget.attrs.setdefault('class', 'form-select' if name == 'channel' else 'form-control')

    @staticmethod
    def _digits(value):
        return ''.join(ch for ch in value if ch.isdigit())

    def clean_tax_id(self):
        value = self._digits(self.cleaned_data['tax_id'])
        if len(value) != 13:
            raise forms.ValidationError('เลขประจำตัวผู้เสียภาษีต้องมี 13 หลัก')
        return value

    def clean_phone(self):
        value = self._digits(self.cleaned_data['phone'])
        if not 9 <= len(value) <= 10:
            raise forms.ValidationError('กรุณากรอกเบอร์โทร 9-10 หลัก')
        return value

    def clean_postcode(self):
        value = self._digits(self.cleaned_data['postcode'])
        if len(value) != 5:
            raise forms.ValidationError('รหัสไปรษณีย์ต้องมี 5 หลัก')
        return value

    def clean_order_id(self):
        return self.cleaned_data['order_id'].strip()

    def clean(self):
        data = super().clean()
        head = data.get('customer_type') == 'PERSON' or data.get('office') != 'BRANCH'
        self.instance.is_head_office = head
        if head:
            data['branch_number'] = ''
        else:
            branch = self._digits(data.get('branch_number') or '')
            if not branch or len(branch) > 5 or int(branch) == 0:
                self.add_error('branch_number', 'กรุณากรอกเลขสาขา (ไม่เกิน 5 หลัก)')
            else:
                data['branch_number'] = branch.zfill(5)
        return data
