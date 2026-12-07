import hashlib

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.utils import translation
from django.utils.translation import gettext as _

from .models import Profile


class AccountRateLimitMiddleware:
    """Apply per-IP limits to authentication and account creation POSTs."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        scope = self._scope_for_request(request)

        if scope:
            limit, window_seconds = settings.ACCOUNT_RATE_LIMITS[scope]

            remote_addr = self._get_client_ip(request)

            address_hash = hashlib.sha256(
                remote_addr.encode("utf-8")
            ).hexdigest()

            cache_key = f"account-rate-limit:{scope}:{address_hash}"

            if not cache.add(cache_key, 1, timeout=window_seconds):
                try:
                    attempts = cache.incr(cache_key)
                except ValueError:
                    cache.add(
                        cache_key,
                        1,
                        timeout=window_seconds
                    )
                    attempts = 1

                if attempts > limit:
                    return HttpResponse(
                        _("Trop de tentatives. Réessayez plus tard."),
                        status=429,
                        headers={
                            "Retry-After": str(window_seconds)
                        },
                    )

        return self.get_response(request)

    @staticmethod
    def _get_client_ip(request):
        """Retrieve the visitor IP from trusted proxy headers."""

        remote_addr = request.META.get(
            "HTTP_CF_CONNECTING_IP", ""
        ).strip()

        if remote_addr:
            return remote_addr

        forwarded_for = request.META.get(
            "HTTP_X_FORWARDED_FOR", ""
        )

        if forwarded_for:
            return forwarded_for.split(",")[0].strip()

        return request.META.get("REMOTE_ADDR", "unknown")

    @staticmethod
    def _scope_for_request(request):
        """Limit only actual login and final registration submissions."""

        if request.method != "POST":
            return None

        path = request.path_info.rstrip("/")

        if path == "/accounts/login":
            return "login"

        if path == "/accounts/inscription/verify-code":
            return "email_verification"

        if path == "/accounts/inscription/resend-activation":
            return "email_verification_resend"

        signup_final_paths = {
            "/accounts/inscription/individu/formulaire",
            "/accounts/inscription/residence",
            "/accounts/inscription/hotel",
        }

        if path in signup_final_paths:
            return "signup"

        return None


class AccountLanguageMiddleware:
    """Apply the authenticated user's saved language to this request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            profile = Profile.objects.filter(
                user_id=request.user.pk
            ).only("preferred_language").first()

            if profile:
                translation.activate(profile.preferred_language)
                request.LANGUAGE_CODE = profile.preferred_language

        return self.get_response(request)
