from django.urls import path
from .views import (
    home, listings_all_types, choisir_type_annonce, ajouter_logement, modifier_logement, supprimer_logement,
    equipe_etablissement, accepter_invitation_employe,
    mes_logements, gestion_logements,
    mes_reservations, mes_reservations_client, changer_statut_reservation, annuler_reservation,
    calendrier_reservations, mes_paiements, confirmer_paiement_especes, marquer_paiement_rembourse,
    mes_clients, avis_clients, statistiques_professionnel,
    detail_logement, ajouter_avis, toggle_favori, mes_favoris, reserver_logement,
    paiement_reservation, saspay_retour, confirmation_reservation,
)
from .cinetpay_paiement import cinetpay_notify, cinetpay_retour

app_name = 'logement'

urlpatterns = [
    path('', home, name='home'),
    path('all-listings/', listings_all_types, name='listings_all_types'),
    
    # Publication d'annonce
    path('publier/', choisir_type_annonce, name='choisir_type_annonce'),
    path('ajouter/', ajouter_logement, name='ajouter_logement'),
    path('<int:id>/modifier/', modifier_logement, name='modifier_logement'),
    path('<int:id>/supprimer/', supprimer_logement, name='supprimer_logement'),
    path('mes-logements/', mes_logements, name='mes_logements'),
    path('gestion/', gestion_logements, name='gestion_logements'),
    path('equipe/', equipe_etablissement, name='equipe_etablissement'),
    path('equipe/invitation/<uuid:token>/', accepter_invitation_employe, name='accepter_invitation_employe'),
    
    # Gestion des réservations
    path('reservations/', mes_reservations, name='mes_reservations'),
    path('mes-reservations/', mes_reservations_client, name='mes_reservations_client'),
    path('reservation/<int:reservation_id>/statut/', changer_statut_reservation, name='changer_statut_reservation'),
    path('reservation/<int:reservation_id>/annuler/', annuler_reservation, name='annuler_reservation'),
    path('calendrier/', calendrier_reservations, name='calendrier_reservations'),
    
    # Gestion des paiements
    path('paiements/', mes_paiements, name='mes_paiements'),
    path('paiements/<int:paiement_id>/encaisser/', confirmer_paiement_especes, name='confirmer_paiement_especes'),
    path('paiements/<int:paiement_id>/rembourser/', marquer_paiement_rembourse, name='marquer_paiement_rembourse'),
    
    # Gestion des clients
    path('clients/', mes_clients, name='mes_clients'),
    
    # Avis et statistiques
    path('avis/', avis_clients, name='avis_clients'),
    path('statistiques/', statistiques_professionnel, name='statistiques'),

    # Favoris (doit venir AVANT les routes avec <int:id>/)
    path('favoris/', mes_favoris, name='mes_favoris'),
    
    # Détail, favoris et réservation (routes dynamiques en dernier)
    path('<int:id>/avis/', ajouter_avis, name='ajouter_avis'),
    path('<int:id>/', detail_logement, name='detail_logement'),
    path('<int:id>/toggle-favori/', toggle_favori, name='toggle_favori'),
    path('<int:id>/reserver/', reserver_logement, name='reserver_logement'),
    path('reservation/<int:reservation_id>/paiement/', paiement_reservation, name='paiement'),
    path('reservation/<int:reservation_id>/paiement/retour-saspay/', saspay_retour, name='saspay_retour'),
    path('reservation/<int:reservation_id>/paiement/retour/', cinetpay_retour, name='cinetpay_retour'),
    path('paiement/cinetpay/notify/', cinetpay_notify, name='cinetpay_notify'),
    path('reservation/<int:reservation_id>/confirmation/', confirmation_reservation, name='confirmation_reservation'),
]