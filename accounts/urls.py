from django.urls import include, path
from django.urls import reverse_lazy
from django.contrib.auth import views as auth_views
from .views import (
    inscription, inscription_individu, inscription_individu_form, inscription_residence, inscription_hotel,
    inscription_pending, activate_account,
    resend_activation,
    verify_phone, resend_phone_code,
    dashboard, dashboard_individu, dashboard_residence, dashboard_hotel,
    profil, profil_user, rechercher_profils, edit_profil, account_settings, verification_docs, verification_pending, identity_document_file, upload_document, verify_profile,
    PasswordChangeView, PasswordResetConfirmView, PasswordResetView,
)
from .subscription_views import (
    subscribe, unsubscribe, is_subscribed, get_subscriber_count,
    notifications_list, mark_as_read, open_notification_listing, unread_notifications_count,
    mark_all_as_read, notifications_api
)

app_name = 'accounts'

urlpatterns = [
    # Inscription
    path('inscription/', inscription, name='inscription'),
    path('inscription/individu/', inscription_individu, name='inscription_individu'),
    path('inscription/individu/formulaire/', inscription_individu_form, name='inscription_individu_form'),
    path('inscription/residence/', inscription_residence, name='inscription_residence'),
    path('inscription/hotel/', inscription_hotel, name='inscription_hotel'),
    path('inscription/pending/', inscription_pending, name='inscription_pending'),
    path('inscription/resend-activation/', resend_activation, name='resend_activation'),
    path('inscription/verify-phone/', verify_phone, name='verify_phone'),
    path('inscription/resend-phone-code/', resend_phone_code, name='resend_phone_code'),
    path('activer/<uidb64>/<token>/', activate_account, name='activate_account'),
    
    # Dashboard
    path('dashboard/', dashboard, name='dashboard'),
    path('dashboard/individu/', dashboard_individu, name='dashboard_individu'),
    path('dashboard/residence/', dashboard_residence, name='dashboard_residence'),
    path('dashboard/hotel/', dashboard_hotel, name='dashboard_hotel'),
    
    # Profil
    path('profil/', profil, name='profil'),
    path('profils/rechercher/', rechercher_profils, name='rechercher_profils'),
    path('profil/<int:user_id>/', profil_user, name='profil_user'),
    path('profil/editer/', edit_profil, name='edit_profil'),
    path('settings/', account_settings, name='settings'),
    path('profil/verifier/<int:user_id>/', verify_profile, name='verify_profile'),
    
    # Vérification
    path('verification-docs/', verification_docs, name='verification_docs'),
    path('verification-docs/en-attente/', verification_pending, name='verification_pending'),
    path('verification-docs/document/<str:document_type>/', identity_document_file, name='identity_document_file'),
    path('upload-document/', upload_document, name='upload_document'),
    
    # Abonnements & Notifications
    path('subscribe/<int:user_id>/', subscribe, name='subscribe'),
    path('unsubscribe/<int:user_id>/', unsubscribe, name='unsubscribe'),
    path('is-subscribed/<int:user_id>/', is_subscribed, name='is_subscribed'),
    path('subscriber-count/<int:user_id>/', get_subscriber_count, name='subscriber_count'),
    path('notifications/', notifications_list, name='notifications'),
    path('notifications/mark-as-read/<int:notification_id>/', mark_as_read, name='mark_notification_as_read'),
    path('notifications/<int:notification_id>/voir-annonce/', open_notification_listing, name='open_notification_listing'),
    path('notifications/mark-all-as-read/', mark_all_as_read, name='mark_all_notifications_as_read'),
    path('notifications/unread-count/', unread_notifications_count, name='unread_notifications_count'),
    path('api/notifications/', notifications_api, name='notifications_api'),

    # Authentication
    path('password_reset/', PasswordResetView.as_view(
        success_url=reverse_lazy('accounts:password_reset_done')
    ), name='password_reset'),
    path('password_reset/done/', auth_views.PasswordResetDoneView.as_view(), name='password_reset_done'),
    path('reset/<uidb64>/<token>/', PasswordResetConfirmView.as_view(), name='password_reset_confirm'),
    path('reset/done/', auth_views.PasswordResetCompleteView.as_view(), name='password_reset_complete'),
    path('login/', auth_views.LoginView.as_view(), name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('password_change/', PasswordChangeView.as_view(), name='password_change'),
    path('password_change/done/', auth_views.PasswordChangeDoneView.as_view(), name='password_change_done'),
]
