"""Customer tax invoice requests: matching to imported orders and staff-portal access."""
from django.db import transaction
from django.utils import timezone

from .models import Invoice, TaxInvoiceRequest, Vendor

STAFF_GROUP = 'Admin Staff'


def is_admin_staff(user):
    """Portal-only staff: in the Admin Staff group and not an accounting/admin user."""
    if not user.is_authenticated or user.is_staff or user.is_superuser:
        return False
    return user.groups.filter(name=STAFF_GROUP).exists()


def _customer_for(req, company):
    """The company's customer record for this requester; created from the request when missing.

    An existing customer is reused as is, so a request never rewrites shared master data.
    """
    branch = '' if req.is_head_office else req.branch_number
    vendor = Vendor.objects.filter(company=company, tax_id=req.tax_id, branch_number=branch).first()
    if vendor:
        return vendor
    name = req.name
    if Vendor.objects.filter(company=company, name=name).exists():
        # Same name, different tax ID: keep both apart
        name = f"{req.name} ({req.tax_id})"
        vendor = Vendor.objects.filter(company=company, name=name).first()
        if vendor:
            return vendor
    return Vendor.objects.create(
        company=company, name=name, phone=req.phone, email=req.email,
        address=req.full_address, tax_id=req.tax_id, branch_number=branch,
        national_id=req.tax_id if req.customer_type == 'PERSON' else None,
    )


def match_request(req):
    """Link the request to its order's tax documents and put the customer on them.

    Returns the number of documents matched. Requests already issued or rejected are left alone.
    """
    if req.status not in TaxInvoiceRequest.OPEN_STATUSES:
        return 0
    invoices = list(
        # Any receipt of the order, including an abbreviated one (not in the sales tax report since ticket #28)
        Invoice.objects.filter(platform_order_id=req.order_id.strip(), doc_type__in=Invoice.TAX_DOC_TYPES + ('ABBREVIATED',))
        .exclude(status__in=Invoice.STOCK_RELEASED_STATUSES)
        .select_related('company', 'vendor')
    )
    if not invoices:
        return 0
    with transaction.atomic():
        for inv in invoices:
            customer = _customer_for(req, inv.company)
            changes = {'tax_invoice_requested': True}
            # Keep a customer someone already set by hand
            if inv.vendor_id is None:
                changes['vendor'] = customer
            if not inv.recipient_phone:
                changes['recipient_phone'] = req.phone[:30]
            if not inv.recipient_address:
                changes['recipient_address'] = req.full_address
            # update() skips Invoice.save side effects on totals
            Invoice.objects.filter(pk=inv.pk).update(**changes)
        req.invoices.add(*invoices)
        if req.status == 'NEW':
            req.status = 'MATCHED'
            req.matched_at = timezone.now()
            req.save(update_fields=['status', 'matched_at', 'updated_at'])
    return len(invoices)


def rematch_open_requests():
    """Try every request still waiting for its order; run after each platform import."""
    return sum(1 for req in TaxInvoiceRequest.objects.filter(status='NEW') if match_request(req))
