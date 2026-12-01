from django.shortcuts import redirect

from .utils_tax_request import is_admin_staff

# Pages an admin-staff user may open outside the /staff/ portal
STAFF_ALLOWED_URL_NAMES = {'login', 'logout', 'tax_request_public', 'tax_request_postcode'}


class StaffPortalMiddleware:
    """Keep admin-staff users (no accounting access) inside the staff portal."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not is_admin_staff(request.user):
            return None
        name = request.resolver_match.url_name or ''
        if name.startswith('staff_') or name in STAFF_ALLOWED_URL_NAMES:
            return None
        if view_func.__module__.startswith('django.views.static'):
            return None
        return redirect('staff_home')
