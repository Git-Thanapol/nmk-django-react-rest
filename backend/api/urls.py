from django.urls import path
from . import views, views_bank_statement, views_shop_docs, views_staff, views_stock_match, views_tax_request
from django.contrib import admin
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [

    # --- Standard Paths ---
    # path('admin/', admin.site.urls, name='admin_home'),
    path('notes/', views.NoteListCreateView.as_view(), name='note_list_create'),
    path('notes/<int:pk>/', views.NoteDeleteView.as_view(), name='note_delete'),

    path('', views.login_view, name='login'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),

    # --- Purchases ---
    path('purchases/', views.purchase_order_view, name='purchase_list'),
    path('purchases/edit/<int:pk>/', views.purchase_order_view, name='purchase_edit'),
    path('purchases/import-pdf/', views.purchase_pdf_import_view, name='purchase_pdf_import'),
    path('purchases/credit-notes/', views.purchase_credit_note_list_view, name='purchase_credit_note_list'),
    path('purchases/credit-notes/new/', views.purchase_credit_note_create_view, name='purchase_credit_note_create'),
    path('purchases/credit-notes/<int:pk>/', views.purchase_credit_note_detail_view, name='purchase_credit_note_detail'),
    path('purchases/credit-notes/<int:pk>/pdf/', views.purchase_credit_note_pdf_view, name='purchase_credit_note_pdf'),
    path('api/purchases/check-duplicate/', views.check_duplicate_po_fields, name='api_check_duplicate_po'),

    # --- Invoices ---
    path('invoices/', views.invoice_view, name='invoice_list'),
    path('invoices/edit/<int:pk>/', views.invoice_view, name='invoice_edit'),
    path('invoices/credit-notes/', views.sales_credit_note_list_view, name='sales_credit_note_list'),
    path('invoices/credit-notes/new/', views.sales_credit_note_create_view, name='sales_credit_note_create'),
    path('invoices/credit-notes/<int:pk>/', views.sales_credit_note_detail_view, name='sales_credit_note_detail'),
    path('invoices/credit-notes/<int:pk>/pdf/', views.sales_credit_note_pdf_view, name='sales_credit_note_pdf'),
    path('invoice/<int:pk>/pdf/', views.invoice_pdf_view, name='invoice_pdf'),
    path('invoice/<int:pk>/excel/', views.invoice_excel_view, name='invoice_excel'),
    path('invoices/tax-requests/', views_tax_request.tax_request_list, name='tax_request_list'),
    path('invoices/tax-requests/<int:pk>/', views_tax_request.tax_request_detail, name='tax_request_detail'),
    path('invoices/tax-requests/rematch/', views_tax_request.tax_request_rematch, name='tax_request_rematch'),
    path('invoices/stock-matching/', views_stock_match.stock_match, name='stock_match'),
    path('invoices/stock-matching/history/', views_stock_match.stock_match_history, name='stock_match_history'),
    path('invoices/stock-matching/undo/<int:pk>/', views_stock_match.stock_match_undo, name='stock_match_undo'),
    path('invoice/sync-google-sheet/', views.sync_google_sheet_requests, name='invoice_sync_google_sheet'),

    # --- Vendors ---
    path('vendors/', views.vendor_view, name='vendor_list'),
    path('vendors/edit/<int:pk>/', views.vendor_view, name='vendor_edit'),

    # --- Products ---
    path('products/', views.product_view, name='product_list'),
    path('products/edit/<int:pk>/', views.product_view, name='product_edit'),

    # --- Transactions ---
    path('transaction_form/', views.transaction_form, name='transaction_form'),
    path('transactions/', views.transaction_view, name='transaction_list'),
    path('transactions/edit/<int:pk>/', views.transaction_view, name='transaction_edit'),
    path('transactions/attachment/<int:pk>/delete/', views.transaction_attachment_delete, name='transaction_attachment_delete'),

    # --- Bank statements ---
    path('bank-statements/', views_bank_statement.bank_statement_list, name='bank_statement_list'),
    path('bank-statements/upload/', views_bank_statement.bank_statement_upload, name='bank_statement_upload'),
    path('bank-statements/<int:pk>/note/', views_bank_statement.bank_statement_note, name='bank_statement_note'),
    path('bank-statements/<int:pk>/candidates/', views_bank_statement.bank_statement_candidates, name='bank_statement_candidates'),
    path('bank-statements/notes/import/', views_bank_statement.bank_notes_import, name='bank_notes_import'),
    path('bank-statements/accounts/', views_bank_statement.bank_account_list, name='bank_account_list'),
    path('bank-statements/accounts/new/', views_bank_statement.bank_account_save, name='bank_account_new'),
    path('bank-statements/accounts/<int:pk>/', views_bank_statement.bank_account_save, name='bank_account_save'),
    path('bank-statements/accounts/<int:pk>/files/', views_bank_statement.bank_account_files, name='bank_account_files'),
    path('bank-statements/files/<int:pk>/download/', views_bank_statement.bank_file_download, name='bank_file_download'),
    path('bank-statements/files/<int:pk>/delete/', views_bank_statement.bank_file_delete, name='bank_file_delete'),

    # --- Shop-front documents (ticket #25): names start with staff_ so shop staff may use them ---
    path('shop-docs/', views_shop_docs.shopdoc_list, name='staff_shopdoc_list'),
    path('shop-docs/new/<slug:kind>/', views_shop_docs.shopdoc_new, name='staff_shopdoc_new'),
    path('shop-docs/products/', views_shop_docs.shopdoc_products, name='staff_shopdoc_products'),
    path('shop-docs/shops/', views_shop_docs.shop_list, name='staff_shopdoc_shops'),
    path('shop-docs/shops/<int:pk>/', views_shop_docs.shop_edit, name='staff_shopdoc_shop_edit'),
    path('shop-docs/shops/<int:pk>/<slug:kind>.png', views_shop_docs.shop_image, name='staff_shopdoc_shop_image'),
    path('shop-docs/<int:pk>/', views_shop_docs.shopdoc_edit, name='staff_shopdoc_edit'),
    path('shop-docs/<int:pk>/pdf/', views_shop_docs.shopdoc_pdf, name='staff_shopdoc_pdf'),
    path('shop-docs/<int:pk>/cancel/', views_shop_docs.shopdoc_cancel, name='staff_shopdoc_cancel'),
    path('shop-docs/<int:pk>/copy/<slug:kind>/', views_shop_docs.shopdoc_copy, name='staff_shopdoc_copy'),

    # --- Imports & Mapping ---
    path('import/platforms/', views.platform_import_view, name='platform_import'),
    path('product_mapping/', views.product_mapping_view, name='product_mapping'),
    path('product_mapping/edit/<int:pk>/', views.product_mapping_view, name='product_mapping_edit'),
    path('api/product-mapping/suggest/', views.product_mapping_suggest_view, name='product_mapping_suggest'),

    # --- Global Search ---
    path('api/search/', views.global_search_view, name='global_search'),

    # --- Customer tax invoice request (public, no login) ---
    path('tax-invoice-request/', views_tax_request.tax_request_public, name='tax_request_public'),
    path('tax-invoice-request/postcode/', views_tax_request.tax_request_postcode, name='tax_request_postcode'),

    # --- Admin staff portal (no accounting access) ---
    path('staff/', views_tax_request.staff_home, name='staff_home'),
    path('staff/login/', views_tax_request.staff_login, name='staff_login'),
    path('staff/logout/', views_tax_request.staff_logout, name='staff_logout'),
    path('staff/tax-requests/', views_tax_request.staff_tax_request_list, name='staff_tax_request_list'),
    path('staff/tax-requests/<int:pk>/', views_tax_request.staff_tax_request_detail, name='staff_tax_request_detail'),
    path('staff/tax-requests/<int:pk>/invoice/<int:invoice_pk>/pdf/', views_tax_request.staff_tax_request_invoice_pdf,
         name='staff_tax_request_invoice_pdf'),
    path('staff/purchases/', views_staff.staff_purchase_list, name='staff_purchase_list'),
    path('staff/vat-buy-summary/', views_staff.staff_vat_buy_summary, name='staff_vat_buy_summary'),
    path('staff/vat-stock/', views_staff.staff_vat_stock, name='staff_vat_stock'),

    # --- Bug / Feature Reports ---
    path('bug-reports/', views.bug_report_list, name='bug_report_list'),
    path('bug-reports/<int:pk>/', views.bug_report_detail, name='bug_report_detail'),
    path('bug-reports/<int:pk>/status/', views.bug_report_update_status, name='bug_report_status'),
    path('bug-reports/chat/', views.bug_report_chat, name='bug_report_chat'),
    path('bug-reports/upload-image/', views.bug_report_upload_image, name='bug_report_upload_image'),
    path('bug-reports/upload-file/', views.bug_report_upload_file, name='bug_report_upload_file'),
    path('bug-reports/attachment/<int:pk>/', views.bug_report_attachment_download, name='bug_report_attachment'),
    path('bug-reports/attachment/<int:pk>/discard/', views.bug_report_attachment_discard, name='bug_report_attachment_discard'),
    path('bug-reports/submit/', views.bug_report_submit, name='bug_report_submit'),

    # --- Dashboard ---
    path('dashboard/', views.dashboard_view, name='dashboard'),
    path('dashboard/api/kpi-summary/', views.dashboard_kpi_summary, name='dashboard_kpi_summary'),
    path('dashboard/api/sales-trend/', views.dashboard_sales_trend, name='dashboard_sales_trend'),
    path('dashboard/api/top-skus/', views.dashboard_top_skus, name='dashboard_top_skus'),
    path('dashboard/api/purchase-vs-sales/', views.dashboard_purchase_vs_sales, name='dashboard_purchase_vs_sales'),
    path('dashboard/api/stock-alerts/', views.dashboard_stock_alerts, name='dashboard_stock_alerts'),

    # --- Help & Reports ---
    path('help/', views.help, name='help'),
    path('api/help/ask/', views.help_ask_view, name='help_ask'),
    path('reports/', views.report_dashboard_view, name='reports'),

    # --- Companies ---
    path('companies/', views.company_list_view, name='company_list'),
    path('companies/add/', views.company_create_view, name='company_create'),
    path('companies/<int:pk>/edit/', views.company_edit_view, name='company_edit'),

    # --- FIXED: 50 Tawi Path ---
    # Changed from include('...') to direct view reference
    path('tax/50tawi/', views.wht_cert_list_view, name='wht_list'),

    # --- API ---
    path('api/get-source-details/', views.get_source_details, name='api_get_source_details'),
    
    # --- VAT Tracking (Django View + API) ---
    path('vat-tracking/', views.vat_tracking_view, name='vat_tracking'),
    path('vat-buy-summary/', views.vat_buy_summary_view, name='vat_buy_summary'),
    path('api/vat/import/', views.VatImportDataView.as_view(), name='api_vat_import'),
    path('api/vat/report/', views.VatReportView.as_view(), name='api_vat_report'),
    path('api/vat/export/', views.VatExportExcelView.as_view(), name='api_vat_export'),
    path('api/vat/buy-orders/export/', views.VatBuySummaryExportExcelView.as_view(), name='api_vat_buy_orders_export'),
    path('api/vat/buy-orders/', views.VatBuyOrderSummaryView.as_view(), name='api_vat_buy_orders'),
    path('api/vat/buy-orders/<int:pk>/items/', views.VatBuyOrderDetailView.as_view(), name='api_vat_buy_order_items'),
]

# --- Media Files Configuration (For serving PDF in DEBUG mode) ---
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
