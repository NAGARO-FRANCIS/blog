from django.urls import path

from . import views


app_name = 'financepanel'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('transactions/', views.transactions, name='transactions'),
    path('commissions/', views.commissions, name='commissions'),
    path('abonnements/', views.subscriptions, name='subscriptions'),
    path('services/', views.services, name='services'),
    path('remboursements/', views.refunds, name='refunds'),
    path('depenses/', views.expenses, name='expenses'),
    path('rapports/', views.reports, name='reports'),
    path('tresorerie/', views.treasury, name='treasury'),
    path('historique/', views.history, name='history'),
]
