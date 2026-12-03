"""
URL configuration for ivoire project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Import views
    3. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path
from django.conf import settings
from django.conf.urls.static import static
from colocation.views import home
from accounts.views import set_account_language

urlpatterns = [
    path('admin/', admin.site.urls),
    path('i18n/setlang/', set_account_language, name='set_language'),
    path('i18n/', include('django.conf.urls.i18n')),
    path('', home, name='home'),
    path('logement/', include('logement.urls')),
    path('colocation/', include('colocation.urls')),
    path('messagerie/', include('messagerie.urls')),
    path('accounts/', include('accounts.urls')),
    path("admin-ivoire/", include("adminpanel.urls")),
    path('ivoire-finance/', include('financepanel.urls')),
]

# Servir les fichiers media en développement
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
