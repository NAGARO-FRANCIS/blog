import calendar as calendar_module
import logging
import uuid
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.contrib import messages
from django.contrib.auth import authenticate, login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Q, Sum, Avg, Count
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST
from django.http import Http404, JsonResponse
from accounts.decorators import verified_identity_required
from accounts.models import Profile
from .forms import (
    AvisLogementForm, InvitationEmployeEtablissementForm, InvitationEmployeInscriptionForm, EtablissementForm,
    LogementProprietaireForm, LogementTouristeForm, LogementHotelForm,
    LogementResidenceForm, BlocageCalendrierForm, TarifSaisonnierForm, RechercheLogementForm, PhotoLogementFormSet,
    VideoLogementFormSet, LogementTypeFormSet,
)
from .invitations import send_establishment_invitation
from .access import (
    OWNER_ROLE,
    ROLE_PERMISSIONS,
    accessible_professional_logements,
    ensure_owner_establishment,
    require_establishment_permission,
)
from .models import (
    BlocageCalendrier, DisponibiliteCalendrier, EmployeEtablissement, Etablissement, FavoriLogement,
    InvitationEmployeEtablissement, Logement, PhotoLogement, Reservation,
    VideoLogement, Paiement, AvisLogement,
)


def _apply_logement_filters(logements, cleaned_data):
    """Applique les filtres de recherche directement à la requête SQL."""
    q = cleaned_data.get('q')
    if q:
        logements = logements.filter(
            Q(titre__icontains=q) |
            Q(description__icontains=q) |
            Q(ville__icontains=q) |
            Q(etablissement__commune__icontains=q) |
            Q(quartier__icontains=q)
        )

    location_fields = {
        'ville': 'ville',
        'commune': 'etablissement__commune',
        'quartier': 'quartier',
    }
    for field, model_field in location_fields.items():
        value = cleaned_data.get(field)
        if value:
            logements = logements.filter(**{f'{model_field}__icontains': value})

    price_fields = ('prix', 'prix_par_nuit', 'prix_par_mois')
    prix_min = cleaned_data.get('prix_min')
    prix_max = cleaned_data.get('prix_max')
    if prix_min is not None:
        logements = logements.filter(
            Q(prix__gte=prix_min) | Q(prix_par_nuit__gte=prix_min) | Q(prix_par_mois__gte=prix_min)
        )
    if prix_max is not None:
        logements = logements.filter(
            Q(prix__lte=prix_max) | Q(prix_par_nuit__lte=prix_max) | Q(prix_par_mois__lte=prix_max)
        )

    type_logement = cleaned_data.get('type_logement')
    if type_logement:
        logements = logements.filter(type_logement=type_logement)
    account_type = cleaned_data.get('account_type')
    if account_type:
        logements = logements.filter(account_type=account_type)
    chambres_min = cleaned_data.get('nombre_chambres_min')
    if chambres_min is not None:
        logements = logements.filter(nombre_chambres__gte=chambres_min)

    amenity_fields = {
        'meuble': 'meuble',
        'wifi': 'wifi',
        'garage': 'garage',
        'climatisation': 'climatisation',
        'securite': 'securite',
        'eau': 'etablissement__eau',
        'electricite': 'etablissement__electricite',
    }
    for field, model_field in amenity_fields.items():
        value = cleaned_data.get(field)
        if value in ('0', '1'):
            logements = logements.filter(**{model_field: value == '1'})

    if cleaned_data.get('disponible_immediatement'):
        logements = logements.filter(disponible_depuis__lte=date.today())
    distance_universite_max = cleaned_data.get('distance_universite_max')
    if distance_universite_max is not None:
        logements = logements.filter(distance_universite__lte=distance_universite_max)
    distance_hopital_max = cleaned_data.get('distance_hopital_max')
    if distance_hopital_max is not None:
        logements = logements.filter(distance_hopital__lte=distance_hopital_max)

    return logements.distinct()


def _map_items(logements):
    items = []
    for logement in logements:
        if logement.latitude is None or logement.longitude is None:
            continue
        latitude = float(logement.latitude)
        longitude = float(logement.longitude)
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            continue
        items.append({
            'id': logement.id,
            'title': logement.titre,
            'lat': latitude,
            'lng': longitude,
            'url': f'/logement/{logement.id}/',
        })
    return items


@login_required
def choisir_type_annonce(request):
    """Affiche la page de sélection du type d'annonce"""
    return render(request, 'logement/choisir_type_annonce.html')


def home(request):
    """Page d'accueil avec annonces filtrées selon le rôle"""
    form = RechercheLogementForm(request.GET or None)

    if request.user.is_authenticated:
        try:
            profile      = request.user.profile
            role         = profile.role
            account_type = profile.account_type
        except Exception:
            role         = None
            account_type = None

        if account_type in ['hotel', 'residence']:
            # Hôtel / Résidence → voient tout
            logements = Logement.objects.all()
            is_tourist = False

        elif role == 'touriste':
            # Touriste → voit hôtels, résidences, propriétaires ET locataires
            # mais voit aussi ses propres annonces s'il en publie
            logements = Logement.objects.filter(
                Q(proprietaire=request.user) |
                Q(account_type__in=['hotel', 'residence']) |
                (Q(account_type='individu') & 
                 Q(proprietaire__isnull=False) & 
                 Q(proprietaire__profile__role__in=['proprietaire', 'locataire']))
            )
            is_tourist = True

        elif role == 'locataire':
            # Locataire → voit hôtels, résidences, propriétaires individuels
            # mais voit aussi ses propres annonces s'il en publie
            logements = Logement.objects.filter(
                Q(proprietaire=request.user) |
                Q(account_type__in=['hotel', 'residence']) |
                (Q(account_type='individu') & 
                 Q(proprietaire__isnull=False) & 
                 Q(proprietaire__profile__role='proprietaire'))
            )
            is_tourist = False

        elif role == 'proprietaire':
            # Propriétaire → voit hôtels, résidences ET autres propriétaires individuels
            # mais voit aussi ses propres annonces
            logements = Logement.objects.filter(
                Q(proprietaire=request.user) |
                Q(account_type__in=['hotel', 'residence']) |
                (Q(account_type='individu') & 
                 Q(proprietaire__isnull=False) & 
                 Q(proprietaire__profile__role='proprietaire'))
            )
            is_tourist = False

        else:
            logements = Logement.objects.all()
            is_tourist = False

    else:
        # Non connecté → voit tout
        logements = Logement.objects.all()
        is_tourist = False

    if form.is_valid():
        logements = _apply_logement_filters(logements, form.cleaned_data)

    logements = logements.select_related(
        'proprietaire__profile',
    ).prefetch_related('photos').order_by('-created_at', '-pk')
    page_obj = Paginator(logements, 12).get_page(request.GET.get('page'))
    annonces = list(page_obj.object_list)
    map_items = _map_items(annonces)
    favoris_ids = set()
    if request.user.is_authenticated and annonces:
        favoris_ids = set(
            FavoriLogement.objects.filter(
                utilisateur=request.user,
                logement_id__in=[annonce.id for annonce in annonces],
            ).values_list('logement_id', flat=True)
        )

    # ── GROUPER LES ANNONCES POUR LES TOURISTES EN 4 CATÉGORIES ─────────────
    if is_tourist:
        hotels = [l for l in annonces if l.account_type == 'hotel']
        residences = [l for l in annonces if l.account_type == 'residence']
        locataires = [l for l in annonces if l.account_type == 'individu' and l.proprietaire and l.proprietaire.profile.role == 'locataire']
        proprietaires = [l for l in annonces if l.account_type == 'individu' and l.proprietaire and l.proprietaire.profile.role == 'proprietaire']
        
        context = {
            'form': form,
            'is_tourist': True,
            'annonces': annonces,
            'hotels': hotels,
            'residences': residences,
            'locataires': locataires,
            'proprietaires': proprietaires,
            'favoris_ids': favoris_ids,
            'user_type': 'touriste',
            'map_items': map_items,
            'page_obj': page_obj,
            'total_annonces': page_obj.paginator.count,
        }
    else:
        context = {
            'form': form,
            'logements': annonces,
            'annonces': annonces,
            'favoris_ids': favoris_ids,
            'user_type': request.user.profile.account_type if request.user.is_authenticated else 'anonymous',
            'is_tourist': False,
            'map_items': map_items,
            'page_obj': page_obj,
            'total_annonces': page_obj.paginator.count,
        }

    return render(request, 'acceuil.html', context)


@require_http_methods(["GET"])
def listings_all_types(request):
    """Page professionnelle affichant tous les types de propriétés distincts"""

    hotels = Logement.objects.filter(account_type='hotel')
    residences = Logement.objects.filter(account_type='residence')
    individuals = Logement.objects.filter(account_type='individu')

    form = RechercheLogementForm(request.GET or None)
    if form.is_valid():
        hotels = _apply_logement_filters(hotels, form.cleaned_data)
        residences = _apply_logement_filters(residences, form.cleaned_data)
        individuals = _apply_logement_filters(individuals, form.cleaned_data)

    def paginate(queryset, parameter):
        queryset = queryset.select_related(
            'proprietaire__profile',
        ).prefetch_related('photos').order_by('-created_at', '-pk')
        return Paginator(queryset, 12).get_page(request.GET.get(parameter))

    hotel_page = paginate(hotels, 'hotel_page')
    residence_page = paginate(residences, 'residence_page')
    individual_page = paginate(individuals, 'individual_page')

    context = {
        'form':             form,
        'hotels':           hotel_page.object_list,
        'residences':       residence_page.object_list,
        'individuals':      individual_page.object_list,
        'hotel_page':       hotel_page,
        'residence_page':   residence_page,
        'individual_page':  individual_page,
        'hotel_count':      hotel_page.paginator.count,
        'residence_count':  residence_page.paginator.count,
        'individu_count':   individual_page.paginator.count,
        'total_count':      hotel_page.paginator.count + residence_page.paginator.count + individual_page.paginator.count,
    }

    return render(request, 'logement/listings_all_types.html', context)


@require_http_methods(["GET"])
def detail_logement(request, id):
    """Page de détail d'un logement"""
    from .models import FavoriLogement
    
    logement = get_object_or_404(Logement, id=id)
    map_location = None
    if logement.latitude is not None and logement.longitude is not None:
        latitude = float(logement.latitude)
        longitude = float(logement.longitude)
        if -90 <= latitude <= 90 and -180 <= longitude <= 180:
            map_location = {'lat': latitude, 'lng': longitude}
    photos   = logement.photos.filter(image__isnull=False).exclude(image='')
    videos   = logement.videos.filter(video__isnull=False).exclude(video='')
    reservations_count = logement.reservations.filter(
        statut__in=['confirmed', 'checked_in'],
    ).count()
    
    # Vérifier si le logement est dans les favoris de l'utilisateur
    is_favorite = False
    avis_reservations = Reservation.objects.none()
    if request.user.is_authenticated:
        is_favorite = FavoriLogement.objects.filter(
            utilisateur=request.user,
            logement=logement
        ).exists()
        avis_reservations = Reservation.objects.filter(
            logement=logement,
            client_user=request.user,
            statut='completed',
        ).exclude(
            avis__auteur=request.user,
        ).order_by('-date_depart', '-pk')

    context = {
        'logement':           logement,
        'photos':             photos,
        'videos':             videos,
        'reservations_count': reservations_count,
        'is_favorite':        is_favorite,
        'map_location':       map_location,
        'avis': logement.avis.filter(
            est_visible=True,
            parent__isnull=True,
        ).select_related('auteur', 'reservation'),
        'avis_form': AvisLogementForm(reservations=avis_reservations),
        'avis_reservations': avis_reservations,
        'etablissement':      logement.etablissement,
        'etablissement_categories': (
            logement.etablissement.categories.exclude(id=logement.id)
            if logement.etablissement else []
        ),
    }

    return render(request, 'logement/detail_logement.html', context)


@login_required
@require_http_methods(["POST"])
def ajouter_avis(request, id):
    logement = get_object_or_404(Logement, pk=id)
    reservations = Reservation.objects.filter(
        logement=logement,
        client_user=request.user,
        statut='completed',
    ).exclude(
        avis__auteur=request.user,
    ).order_by('-date_depart', '-pk')
    if not reservations.exists():
        messages.error(
            request,
            _('Un avis est possible uniquement après un séjour terminé, et une seule fois par séjour.'),
        )
        return redirect('logement:detail_logement', id=logement.pk)

    form = AvisLogementForm(request.POST, reservations=reservations)
    if form.is_valid():
        reservation = form.cleaned_data['reservation'] or reservations.first()
        avis, created = AvisLogement.objects.get_or_create(
            reservation=reservation,
            auteur=request.user,
            defaults={
                'logement': logement,
                'note_logement': form.cleaned_data['note_logement'],
                'note_proprietaire': form.cleaned_data['note_proprietaire'],
                'commentaire': form.cleaned_data['commentaire'],
            },
        )
        if created:
            messages.success(request, _('Merci pour votre avis vérifié après séjour.'))
        else:
            messages.info(request, _('Vous avez déjà laissé un avis pour ce séjour.'))
    else:
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
    return redirect('logement:detail_logement', id=logement.pk)


@login_required
@require_http_methods(["POST"])
def toggle_favori(request, id):
    """Toggle un logement en favoris (AJAX)"""
    from .models import FavoriLogement
    
    logement = get_object_or_404(Logement, id=id)
    favori, created = FavoriLogement.objects.get_or_create(
        utilisateur=request.user,
        logement=logement,
    )
    
    if not created:
        favori.delete()
        is_favorite = False
    else:
        is_favorite = True
        from accounts.notification_service import favorite_added
        favorite_added(favori)

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({'is_favorite': is_favorite})
    return redirect('logement:home')


@login_required
@require_http_methods(["GET"])
def mes_favoris(request):
    """Afficher les favoris de l'utilisateur"""
    from .models import FavoriLogement
    
    favoris = FavoriLogement.objects.filter(utilisateur=request.user).select_related('logement').prefetch_related('logement__photos')
    
    context = {
        'favoris': favoris,
    }
    
    return render(request, 'logement/mes_favoris.html', context)


def _can_access_reservation(request, reservation):
    if reservation.client_user_id is not None:
        return request.user.is_authenticated and reservation.client_user_id == request.user.id
    guest_reservation_ids = request.session.get('guest_reservation_ids', [])
    return str(reservation.pk) in {str(reservation_id) for reservation_id in guest_reservation_ids}


@require_http_methods(["GET", "POST"])
@login_required
@verified_identity_required
def reserver_logement(request, id):
    """Créer une réservation (pour hôtels et résidences)"""
    from django.contrib import messages
    
    logement = get_object_or_404(Logement, id=id)

    if request.user.is_authenticated and logement.proprietaire_id == request.user.id:
        messages.error(
            request,
            _('❌ Vous ne pouvez pas réserver votre propre annonce.')
        )
        return redirect('logement:detail_logement', id=logement.id)

    if logement.account_type not in ['hotel', 'residence']:
        messages.error(
            request, 
            _('❌ Les annonces particulières ne sont pas réservables en ligne. '
              'Veuillez contacter directement le propriétaire.')
        )
        return redirect('logement:detail_logement', id=logement.id)

    if request.method == 'POST':
        from .forms import ReservationForm
        form = ReservationForm(request.POST, logement=logement)

        if form.is_valid():
            reservation          = form.save(commit=False)
            logement_reserve = form.cleaned_data.get('categorie_logement') or logement
            reservation.logement = logement_reserve
            
            reservation.prix_par_nuit = logement_reserve.prix_reservation_par_nuit or 0
            if logement_reserve.frais_nettoyage:
                reservation.frais_nettoyage_reservation = logement_reserve.frais_nettoyage
            
            if request.user.is_authenticated:
                reservation.client_user  = request.user
                reservation.client_nom   = request.user.get_full_name() or request.user.username
                reservation.client_email = request.user.email

            with transaction.atomic():
                locked_logement = Logement.objects.select_for_update().get(pk=logement_reserve.pk)
                requested_units = reservation.nombre_chambres or 1
                available_units = list(
                    locked_logement.available_units_for_period(
                        reservation.date_arrivee,
                        reservation.date_depart,
                    )[:requested_units]
                )
                if len(available_units) < requested_units:
                    form.add_error(
                        None,
                        'Les chambres demandées ne sont plus disponibles pour ces dates.',
                    )
                else:
                    reservation.logement = locked_logement
                    nights = (reservation.date_depart - reservation.date_arrivee).days
                    seasonal_total = locked_logement.prix_total_pour_periode(
                        reservation.date_arrivee,
                        reservation.date_depart,
                    )
                    reservation.prix_total = seasonal_total
                    reservation.prix_par_nuit = (
                        seasonal_total / nights
                    ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                    reservation.statut = 'confirmed'
                    reservation.save()
                    reservation.unites.set(available_units)
                    Paiement.objects.create(
                        reservation=reservation,
                        montant=reservation.montant_final,
                        methode='cash',
                        statut='pending',
                        description="Paiement à l'arrivée",
                    )

            if reservation.pk is None:
                return render(request, 'logement/reserver_logement.html', {
                    'logement': logement,
                    'form': form,
                })
            if not request.user.is_authenticated:
                guest_reservation_ids = request.session.get('guest_reservation_ids', [])
                guest_reservation_ids.append(reservation.pk)
                request.session['guest_reservation_ids'] = guest_reservation_ids[-20:]
            from accounts.notification_service import reservation_created
            reservation_created(reservation)
            from accounts.notification_service import reservation_confirmed
            reservation_confirmed(reservation)
            return redirect('logement:paiement', reservation_id=reservation.id)
    else:
        from .forms import ReservationForm
        form = ReservationForm(logement=logement)

    return render(request, 'logement/reserver_logement.html', {
        'logement': logement,
        'form':     form,
    })


@require_http_methods(["GET", "POST"])
def paiement_reservation(request, reservation_id):
    """Affiche le choix de paiement et initialise SasPay ou le paiement sur place."""
    from .models import Reservation, Paiement
    import importlib
    import os
    import json
    import logging
    from django.conf import settings
    from django.http import JsonResponse
    from django.contrib import messages

    stripe = None
    try:
        stripe_spec = importlib.util.find_spec('stripe')
        if stripe_spec is not None:
            stripe = importlib.import_module('stripe')
    except Exception:
        stripe = None
    reservation = get_object_or_404(Reservation, id=reservation_id)
    reservation = get_object_or_404(Reservation, id=reservation_id)

    if not _can_access_reservation(request, reservation):
        if request.method == 'POST':
            return JsonResponse({
                'success': False,
                'message': 'Vous n\'êtes pas autorisé à payer cette réservation.'
            }, status=403)
        return redirect('accounts:login' if not request.user.is_authenticated else 'logement:home')

    if reservation.statut == 'cancelled':
        if request.method == 'POST':
            return JsonResponse({
                'success': False,
                'message': _('Cette réservation a été annulée et ne peut plus être payée.'),
            }, status=400)
        messages.error(request, _('Cette réservation a été annulée et ne peut plus être payée.'))
        return redirect('logement:confirmation_reservation', reservation_id=reservation.id)

    if stripe is not None:
        stripe.api_key = os.getenv('STRIPE_SECRET_KEY', '')

    # Traitement POST (traitement du paiement)
    if request.method == 'POST':
        payment_method = request.POST.get('payment_method', 'saspay')
        is_hospitality_reservation = reservation.logement.account_type in ('hotel', 'residence')
        if is_hospitality_reservation and payment_method not in ('saspay', 'cash'):
            return JsonResponse({
                'success': False,
                'message': _('Choisissez SasPay ou le paiement sur place.'),
            }, status=422)

        if payment_method == 'cash':
            with transaction.atomic():
                paiement, created = Paiement.objects.get_or_create(
                    reservation=reservation,
                    defaults={
                        'montant': reservation.montant_final,
                        'methode': 'cash',
                        'statut': 'pending',
                    },
                )
                paiement = Paiement.objects.select_for_update().get(pk=paiement.pk)
                if paiement.statut == 'completed':
                    return JsonResponse({
                        'success': True,
                        'message': _('Cette réservation est déjà payée.'),
                        'redirect_url': reverse(
                            'logement:confirmation_reservation',
                            args=[reservation.id],
                        ),
                    })
                if (
                    paiement.methode == 'saspay'
                    and paiement.statut == 'pending'
                    and paiement.saspay_checkout_session_id
                ):
                    return JsonResponse({
                        'success': False,
                        'message': _(
                            'Un paiement SasPay est déjà en cours. Terminez-le ou attendez sa vérification avant de choisir le paiement sur place.'
                        ),
                    }, status=409)

                if paiement.statut == 'failed':
                    paiement.saspay_checkout_session_id = None
                    paiement.saspay_checkout_url = ''
                paiement.methode = 'cash'
                paiement.statut = 'pending'
                paiement.montant = reservation.montant_final
                paiement.description = _("Paiement à l'arrivée")
                paiement.save(update_fields=[
                    'methode',
                    'statut',
                    'montant',
                    'description',
                    'saspay_checkout_session_id',
                    'saspay_checkout_url',
                ])

                if reservation.statut != 'confirmed':
                    reservation.statut = 'confirmed'
                    reservation.save(update_fields=['statut', 'updated_at'])

            return JsonResponse({
                'success': True,
                'message': _('Réservation confirmée. Paiement à l’arrivée.'),
                'redirect_url': reverse(
                    'logement:confirmation_reservation',
                    args=[reservation.id],
                ),
            })

        if payment_method == 'saspay':
            from .saspay_paiement import (
                SasPayAPIError,
                SasPayNotConfigured,
                initier_paiement,
            )

            paiement = None
            try:
                with transaction.atomic():
                    paiement, created = Paiement.objects.get_or_create(
                        reservation=reservation,
                        defaults={
                            'montant': reservation.montant_final,
                            'methode': 'saspay',
                            'statut': 'pending',
                        },
                    )
                    paiement = Paiement.objects.select_for_update().get(pk=paiement.pk)
                    if paiement.statut == 'completed':
                        return JsonResponse({
                            'success': True,
                            'message': _('Cette réservation est déjà payée.'),
                            'redirect_url': reverse(
                                'logement:confirmation_reservation',
                                args=[reservation.id],
                            ),
                        })
                    if not created and paiement.methode not in ('cash', 'saspay'):
                        return JsonResponse({
                            'success': False,
                            'message': _(
                                'Un autre mode de paiement est déjà associé à cette réservation.'
                            ),
                        }, status=409)

                    if paiement.statut == 'failed':
                        paiement.saspay_checkout_session_id = None
                        paiement.saspay_checkout_url = ''
                    paiement.statut = 'pending'
                    paiement.methode = 'saspay'
                    paiement.montant = reservation.montant_final
                    paiement.description = _('Paiement sécurisé via SasPay')
                    paiement.save(update_fields=[
                        'statut',
                        'methode',
                        'montant',
                        'description',
                        'saspay_checkout_session_id',
                        'saspay_checkout_url',
                    ])

                    app_url = (
                        getattr(settings, 'APP_URL', '')
                        or request.build_absolute_uri('/').rstrip('/')
                    )
                    return_url = app_url + reverse(
                        'logement:saspay_retour',
                        args=[reservation.id],
                    )
                    checkout_url = initier_paiement(paiement, return_url)
            except SasPayNotConfigured:
                return JsonResponse({
                    'success': False,
                    'message': _("Le paiement SasPay n'est pas encore configuré."),
                }, status=503)
            except SasPayAPIError as exc:
                logging.getLogger(__name__).exception(
                    'SasPay : initialisation impossible pour le paiement %s',
                    paiement.pk if paiement is not None else None,
                )
                if exc.status_code in (401, 403):
                    status_code = 503
                    message = _(
                        'La configuration ou les autorisations SasPay doivent être vérifiées.'
                    )
                elif exc.status_code == 429:
                    status_code = 503
                    message = _('SasPay est temporairement limité. Réessayez plus tard.')
                elif exc.status_code == 409:
                    status_code = 409
                    message = _(
                        'SasPay signale un conflit. Vérifiez le paiement avant de réessayer.'
                    )
                else:
                    status_code = 502
                    message = _("Impossible d'initialiser le paiement SasPay. Réessayez.")
                return JsonResponse({
                    'success': False,
                    'message': message,
                }, status=status_code)

            return JsonResponse({
                'success': True,
                'message': _('Redirection vers la page de paiement SasPay...'),
                'redirect_url': checkout_url,
            })
        
        # Créer ou mettre à jour le paiement
        try:
            paiement, created = Paiement.objects.get_or_create(
                reservation=reservation,
                defaults={
                    'montant': reservation.montant_final,
                    'methode': payment_method,
                    'statut': 'pending'
                }
            )

            if not created:
                paiement.methode = payment_method
                paiement.save()
        except Exception as e:
            return JsonResponse({
                'success': False,
                'message': f'Impossible de préparer le paiement: {str(e)}'
            }, status=500)
        
        # Traiter selon la méthode
        try:
            if payment_method in ('mobile_money', 'mouv', 'orange', 'wave'):
                # Mobile Money (Orange, MTN, Moov, Wave) via la page sécurisée CinetPay
                import logging
                from cinetpay import CinetPayError
                from .cinetpay_paiement import CinetPayNonConfigure, initier_paiement

                if paiement.statut == 'completed':
                    return JsonResponse({
                        'success': True,
                        'message': _('Cette réservation est déjà payée.'),
                        'redirect_url': f'/logement/reservation/{reservation.id}/confirmation/'
                    })
                try:
                    url_paiement = initier_paiement(paiement)
                except CinetPayNonConfigure:
                    return JsonResponse({
                        'success': False,
                        'message': _("Le paiement en ligne n'est pas encore configuré.")
                    }, status=503)
                except CinetPayError:
                    logging.getLogger(__name__).exception('CinetPay : initialisation impossible')
                    return JsonResponse({
                        'success': False,
                        'message': _("Impossible d'initialiser le paiement. Réessayez dans un instant.")
                    }, status=502)
                return JsonResponse({
                    'success': True,
                    'message': _('Redirection vers la page de paiement sécurisée...'),
                    'redirect_url': url_paiement
                })

            elif payment_method == 'mouv_ancien':
                # Ancien code MOUV (désormais inutilisé)
                mouv_number = request.POST.get('mouv_number', '')
                if not mouv_number:
                    return JsonResponse({
                        'success': False,
                        'message': 'Veuillez entrer votre numéro MOUV'
                    })
                
                paiement.statut = 'pending'
                paiement.description = f"MOUV: {mouv_number}"
                paiement.save()
                
                messages.success(request, _('✅ Paiement MOUV en cours de traitement. Veuillez confirmer sur votre téléphone.'))
                return JsonResponse({
                    'success': True,
                    'message': 'Paiement MOUV en cours...',
                    'redirect_url': f'/logement/reservation/{reservation.id}/confirmation/'
                })
            
            elif payment_method == 'orange':
                # Orange Money
                orange_number = request.POST.get('orange_number', '')
                if not orange_number:
                    return JsonResponse({
                        'success': False,
                        'message': 'Veuillez entrer votre numéro Orange'
                    })
                
                paiement.statut = 'pending'
                paiement.description = f"Orange Money: {orange_number}"
                paiement.save()
                
                messages.success(request, _('✅ Paiement Orange Money en cours de traitement.'))
                return JsonResponse({
                    'success': True,
                    'message': 'Paiement Orange Money en cours...',
                    'redirect_url': f'/logement/reservation/{reservation.id}/confirmation/'
                })
            
            elif payment_method == 'wave':
                # Wave
                wave_number = request.POST.get('wave_number', '')
                if not wave_number:
                    return JsonResponse({
                        'success': False,
                        'message': 'Veuillez entrer votre numéro Wave'
                    })
                
                paiement.statut = 'pending'
                paiement.description = f"Wave: {wave_number}"
                paiement.save()
                
                messages.success(request, _('✅ Paiement Wave en cours de traitement.'))
                return JsonResponse({
                    'success': True,
                    'message': 'Paiement Wave en cours...',
                    'redirect_url': f'/logement/reservation/{reservation.id}/confirmation/'
                })
            
            elif payment_method == 'stripe':
                # Carte bancaire via Stripe
                paiement.statut = 'pending'
                paiement.save()
                
                # TODO: Implémenter la création du PaymentIntent Stripe
                messages.info(request, _('💳 Paiement par carte bancaire en cours...'))
                return JsonResponse({
                    'success': True,
                    'message': 'Paiement Stripe en cours...',
                    'redirect_url': f'/logement/reservation/{reservation.id}/confirmation/'
                })
            
            elif payment_method == 'virement':
                # Virement bancaire
                paiement.statut = 'pending'
                paiement.description = f"En attente du virement bancaire"
                paiement.save()
                
                # Envoyer email avec coordonnées bancaires
                messages.info(request, _('🏦 Nos coordonnées bancaires ont été envoyées par email.'))
                return JsonResponse({
                    'success': True,
                    'message': 'Coordonnées bancaires envoyées par email',
                    'redirect_url': f'/logement/reservation/{reservation.id}/confirmation/'
                })
            
            elif payment_method == 'cash':
                # Paiement à l'arrivée
                paiement.statut = 'pending'
                paiement.description = f"Paiement à l'arrivée"
                paiement.save()
                
                # Marquer la réservation comme confirmée en attente
                reservation.statut = 'confirmed'
                reservation.save()
                from accounts.notification_service import reservation_confirmed
                reservation_confirmed(reservation)
                
                messages.success(request, _('✅ Réservation confirmée. Paiement à l\'arrivée.'))
                return JsonResponse({
                    'success': True,
                    'message': 'Réservation confirmée',
                    'redirect_url': f'/logement/reservation/{reservation.id}/confirmation/'
                })
            
            else:
                return JsonResponse({
                    'success': False,
                    'message': 'Méthode de paiement non reconnue'
                })
        
        except Exception as e:
            return JsonResponse({
                'success': False,
                'message': f'Erreur lors du traitement: {str(e)}'
            })
    
    # GET - Afficher la page de paiement
    context = {
        'reservation': reservation,
        'stripe_public_key': os.getenv('STRIPE_PUBLIC_KEY', ''),
    }
    
    return render(request, 'logement/paiement_reservation.html', context)


@require_http_methods(["GET"])
def saspay_retour(request, reservation_id):
    """Re-check the hosted checkout status before confirming a reservation."""
    import logging
    from django.contrib import messages
    from .saspay_paiement import SasPayError, verifier_statut

    reservation = get_object_or_404(Reservation, id=reservation_id)
    if not _can_access_reservation(request, reservation):
        return redirect('accounts:login' if not request.user.is_authenticated else 'logement:home')

    paiement = Paiement.objects.filter(
        reservation=reservation,
        methode='saspay',
    ).first()
    if paiement is None or not paiement.saspay_checkout_session_id:
        messages.info(request, _('Aucun paiement SasPay à vérifier.'))
        return redirect('logement:paiement', reservation_id=reservation.id)

    try:
        paiement = verifier_statut(paiement)
    except SasPayError:
        logging.getLogger(__name__).exception(
            'SasPay : vérification au retour impossible (paiement %s)',
            paiement.pk,
        )
        messages.info(
            request,
            _('Le statut du paiement est temporairement indisponible. Réessayez dans un instant.'),
        )
        return redirect('logement:confirmation_reservation', reservation_id=reservation.id)

    if paiement.statut == 'completed':
        if reservation.statut == 'cancelled':
            messages.warning(
                request,
                _('Le paiement a été reçu après l’annulation de la réservation. Contactez le propriétaire.'),
            )
        else:
            messages.success(request, _('Paiement SasPay confirmé. Votre réservation est validée.'))
        return redirect('logement:confirmation_reservation', reservation_id=reservation.id)

    if paiement.statut == 'failed':
        messages.error(request, _('Le paiement SasPay a échoué. Vous pouvez réessayer.'))
        return redirect('logement:paiement', reservation_id=reservation.id)
    messages.info(request, _('Le paiement SasPay est toujours en cours de vérification.'))
    return redirect('logement:confirmation_reservation', reservation_id=reservation.id)


@require_http_methods(["GET"])
def confirmation_reservation(request, reservation_id):
    """Page de confirmation de réservation"""
    from .models import Reservation
    
    reservation = get_object_or_404(Reservation, id=reservation_id)
    
    if not _can_access_reservation(request, reservation):
        return redirect('accounts:login' if not request.user.is_authenticated else 'logement:home')
    
    context = {
        'reservation': reservation,
        'can_cancel_reservation': (
            reservation.statut in ('pending', 'confirmed')
            and reservation.date_arrivee >= timezone.localdate()
        ),
    }
    
    return render(request, 'logement/confirmation_reservation.html', context)


@login_required
def mes_reservations_client(request):
    reservations = list(Reservation.objects.filter(
        client_user=request.user,
    ).select_related(
        'logement', 'paiement',
    ).prefetch_related(
        'unites',
    ).order_by('-created_at'))
    today = timezone.localdate()
    for reservation in reservations:
        reservation.can_be_cancelled = (
            reservation.statut in ('pending', 'confirmed')
            and reservation.date_arrivee >= today
        )
    return render(request, 'logement/mes_reservations_client.html', {
        'reservations': reservations,
    })


@require_POST
def annuler_reservation(request, reservation_id):
    reservation = get_object_or_404(
        Reservation.objects.select_related('logement', 'client_user'),
        pk=reservation_id,
    )
    is_owner = (
        request.user.is_authenticated
        and reservation.logement.proprietaire_id == request.user.id
    )
    if not is_owner and not _can_access_reservation(request, reservation):
        return redirect('accounts:login' if not request.user.is_authenticated else 'logement:home')

    payment = None
    cancelled = False
    refund_due = False
    with transaction.atomic():
        reservation = Reservation.objects.select_for_update().select_related(
            'logement',
        ).get(pk=reservation_id)
        is_owner = (
            request.user.is_authenticated
            and reservation.logement.proprietaire_id == request.user.id
        )
        if not is_owner and not _can_access_reservation(request, reservation):
            return redirect('accounts:login' if not request.user.is_authenticated else 'logement:home')

        if (
            reservation.statut not in ('pending', 'confirmed')
            or reservation.date_arrivee < timezone.localdate()
        ):
            messages.error(
                request,
                _('Cette réservation ne peut plus être annulée : l’arrivée a commencé ou le séjour est terminé.'),
            )
        else:
            payment = Paiement.objects.select_for_update().filter(
                reservation=reservation,
            ).first()
            reservation.statut = 'cancelled'
            reservation.save(update_fields=['statut', 'updated_at'])
            if payment and payment.statut == 'pending':
                payment.statut = 'cancelled'
                payment.save(update_fields=['statut'])
            refund_due = bool(payment and payment.statut == 'completed')
            cancelled = True

    if cancelled:
        if is_owner:
            if reservation.client_user:
                from accounts.notification_service import notify_user
                notify_user(
                    reservation.client_user,
                    'reservation',
                    'Réservation annulée',
                    f'Votre réservation de « {reservation.logement.titre} » a été annulée par le propriétaire.',
                    actor=request.user,
                    listing_id=reservation.logement_id,
                    reservation_id=reservation.pk,
                    email_subject='Annulation de votre réservation',
                )
        else:
            from accounts.notification_service import notify_user
            notify_user(
                reservation.logement.proprietaire,
                'reservation',
                'Annulation de réservation',
                f'La réservation de {reservation.client_nom} pour « {reservation.logement.titre} » a été annulée.',
                actor=request.user if request.user.is_authenticated else None,
                listing_id=reservation.logement_id,
                reservation_id=reservation.pk,
                email_subject='Annulation d’une réservation',
            )

        if refund_due:
            messages.warning(
                request,
                _('Réservation annulée et chambre libérée. Appliquez la politique de l’annonce et effectuez tout remboursement manuellement.'),
            )
        else:
            messages.success(request, _('Réservation annulée ; la chambre est de nouveau disponible.'))

    return redirect(
        'logement:mes_reservations' if is_owner
        else 'logement:confirmation_reservation',
        **({'reservation_id': reservation_id} if not is_owner else {}),
    )


@login_required
@require_http_methods(["GET", "POST"])
def ajouter_logement(request):
    """Ajouter un logement — formulaire différencié selon le type de compte."""

    try:
        profile = request.user.profile
    except Profile.DoesNotExist:
        messages.error(request, _('Votre profil doit être complété avant de publier une annonce.'))
        return redirect('accounts:profil')

    account_type = profile.account_type
    role = profile.role
    professional_profile = profile._professional_profile()
    if professional_profile and account_type not in ['hotel', 'residence']:
        account_type = professional_profile.establishment_type or account_type
        profile.account_type = account_type
        profile.role = 'proprietaire'
        profile.save(update_fields=['account_type', 'role'])

    if account_type == 'individu' and role == 'touriste':
        messages.info(request, _('Le compte Touriste peut consulter les annonces, mais ne peut pas en publier.'))
        return redirect('logement:home')

    if not profile.can_publish:
        messages.warning(
            request,
            profile.publication_block_reason,
        )
        return redirect('accounts:verification_docs')

    if account_type == 'individu' and role == 'colocataire':
        messages.error(request, _('En tant que colocataire, vous ne pouvez pas publier d\'annonces.'))
        return redirect('logement:home')

    if account_type in ['hotel', 'residence']:
        etablissement = Etablissement.objects.filter(proprietaire=request.user).first()
        if request.method == 'POST':
            etablissement_form = EtablissementForm(request.POST, request.FILES, instance=etablissement)
            type_formset = LogementTypeFormSet(request.POST, request.FILES, prefix='types', queryset=Logement.objects.none())
            etablissement_valid = etablissement_form.is_valid()
            type_formset_valid = type_formset.is_valid()
            media_formsets_valid = True
            media_without_title = False
            room_media_formsets = []

            for index, room_form in enumerate(type_formset.forms):
                prefix = f'types-{index}'
                photo_formset = PhotoLogementFormSet(
                    request.POST,
                    request.FILES,
                    instance=Logement(),
                    prefix=f'{prefix}-photos',
                )
                video_formset = VideoLogementFormSet(
                    request.POST,
                    request.FILES,
                    instance=Logement(),
                    prefix=f'{prefix}-videos',
                )
                room_media_formsets.append((photo_formset, video_formset))
                room_form.photo_formset = photo_formset
                room_form.video_formset = video_formset
                if room_form.cleaned_data.get('DELETE'):
                    continue

                photo_valid = photo_formset.is_valid()
                video_valid = video_formset.is_valid()
                media_formsets_valid = media_formsets_valid and photo_valid and video_valid

                has_media = any(
                    form.cleaned_data.get('image')
                    for form in photo_formset
                    if form.cleaned_data
                ) or any(
                    form.cleaned_data.get('video')
                    for form in video_formset
                    if form.cleaned_data
                )
                if has_media and not room_form.cleaned_data.get('titre'):
                    room_form.add_error('titre', _('Ajoutez un titre à ce type pour lui associer des médias.'))
                    media_without_title = True

            empty_photo_formset = PhotoLogementFormSet(
                instance=Logement(),
                prefix='types-__prefix__-photos',
            )
            empty_video_formset = VideoLogementFormSet(
                instance=Logement(),
                prefix='types-__prefix__-videos',
            )

            if (
                etablissement_valid
                and type_formset_valid
                and media_formsets_valid
                and not media_without_title
            ):
                try:
                    with transaction.atomic():
                        etablissement_obj = etablissement_form.save(commit=False)
                        etablissement_obj.proprietaire = request.user
                        etablissement_obj.type_etablissement = account_type
                        etablissement_obj.save()

                        created_types = []
                        for index, room_form in enumerate(type_formset):
                            if room_form.cleaned_data.get('DELETE'):
                                continue
                            title = (room_form.cleaned_data.get('titre') or '').strip()
                            if not title:
                                continue

                            logement = room_form.save(commit=False)
                            logement.proprietaire = request.user
                            logement.account_type = account_type
                            logement.etablissement = etablissement_obj
                            logement.ville = etablissement_obj.ville
                            logement.quartier = etablissement_obj.quartier
                            logement.description = logement.description or etablissement_obj.description or title
                            if account_type == 'hotel':
                                logement.prix = logement.prix_par_nuit or 0
                            else:
                                logement.prix = logement.prix_par_mois or 0
                            logement.save()

                            photo_formset, video_formset = room_media_formsets[index]
                            photo_formset.instance = logement
                            photo_formset.save()
                            video_formset.instance = logement
                            video_formset.save()
                            created_types.append(logement)

                        if not created_types:
                            raise ValueError(_('Ajoutez au moins un type de chambre avant de publier.'))

                        messages.success(request, _('%(count)s type(s) de chambre enregistré(s) avec succès.') % {'count': len(created_types)})
                        return redirect('logement:mes_logements')
                except ValueError as exc:
                    messages.error(request, str(exc))
            else:
                for field, errors in etablissement_form.errors.items():
                    for error in errors:
                        messages.error(request, f"{field}: {error}")
                for error in type_formset.non_form_errors():
                    messages.error(request, _('Types de logement: %(error)s') % {'error': error})
        else:
            etablissement_form = EtablissementForm(instance=etablissement)
            type_formset = LogementTypeFormSet(prefix='types', queryset=Logement.objects.none())
            for index, room_form in enumerate(type_formset.forms):
                room_form.photo_formset = PhotoLogementFormSet(
                    instance=Logement(),
                    prefix=f'types-{index}-photos',
                )
                room_form.video_formset = VideoLogementFormSet(
                    instance=Logement(),
                    prefix=f'types-{index}-videos',
                )
            empty_photo_formset = PhotoLogementFormSet(
                instance=Logement(),
                prefix='types-__prefix__-photos',
            )
            empty_video_formset = VideoLogementFormSet(
                instance=Logement(),
                prefix='types-__prefix__-videos',
            )

        return render(request, 'logement/ajouter_logement_professionnel.html', {
            'etablissement_form': etablissement_form,
            'type_formset': type_formset,
            'empty_photo_formset': empty_photo_formset,
            'empty_video_formset': empty_video_formset,
            'account_type': account_type,
            'role': role,
            'etablissement': etablissement,
        })

    if account_type == 'hotel':
        FormClass = LogementHotelForm
        template = 'logement/ajouter_logement_hotel.html'
    elif account_type == 'residence':
        FormClass = LogementResidenceForm
        template = 'logement/ajouter_logement_residence.html'
    elif account_type == 'individu' and role == 'proprietaire':
        FormClass = LogementProprietaireForm
        template = 'logement/ajouter_logement_base.html'
    elif account_type == 'individu' and role == 'locataire':
        FormClass = LogementTouristeForm
        template = 'logement/ajouter_logement_base.html'
    else:
        FormClass = LogementProprietaireForm
        template = 'logement/ajouter_logement_base.html'

    if request.method == 'POST':
        form = FormClass(request.POST)
        formset = PhotoLogementFormSet(request.POST, request.FILES, prefix='photos')
        video_formset = VideoLogementFormSet(request.POST, request.FILES, prefix='videos')

        if form.is_valid() and formset.is_valid() and video_formset.is_valid():
            logement = form.save(commit=False)
            logement.proprietaire = request.user
            logement.account_type = account_type

            if account_type in ['hotel', 'residence']:
                professional_profile = getattr(request.user.profile, 'professional_profile', None)
                establishment_name = (
                    professional_profile.establishment_name
                    if professional_profile and professional_profile.establishment_name
                    else request.user.get_full_name() or request.user.username
                )
                establishment = Etablissement.objects.get_or_create(
                    proprietaire=request.user,
                    defaults={
                        'nom': establishment_name,
                        'type_etablissement': account_type,
                        'ville': logement.ville,
                        'quartier': logement.quartier,
                    },
                )[0]
                logement.etablissement = establishment

            if account_type == 'hotel' and logement.prix_par_nuit:
                logement.prix = logement.prix_par_nuit
            elif account_type == 'residence' and logement.prix_par_mois:
                logement.prix = logement.prix_par_mois

            logement.save()

            formset.instance = logement
            for form_photo in formset:
                if form_photo.cleaned_data and form_photo.cleaned_data.get('image'):
                    photo = form_photo.save(commit=False)
                    photo.logement = logement
                    photo.save()

            video_formset.instance = logement
            for form_video in video_formset:
                if form_video.cleaned_data and form_video.cleaned_data.get('video'):
                    video = form_video.save(commit=False)
                    video.logement = logement
                    video.save()

            messages.success(request, _('Votre annonce a été publiée avec succès. Vous pouvez en ajouter une autre.'))
            return redirect('logement:mes_logements')
        else:
            if not form.is_valid():
                for field, errors in form.errors.items():
                    for error in errors:
                        messages.error(request, f"{field}: {error}")
            if not formset.is_valid():
                for form_photo in formset:
                    for field, errors in form_photo.errors.items():
                        for error in errors:
                            messages.error(request, _("Photo - %(field)s: %(error)s") % {'field': field, 'error': error})
                if formset.non_form_errors():
                    for error in formset.non_form_errors():
                        messages.error(request, _("Erreur photos: %(error)s") % {'error': error})
            if not video_formset.is_valid():
                for form_video in video_formset:
                    for field, errors in form_video.errors.items():
                        for error in errors:
                            messages.error(request, _("Vidéo - %(field)s: %(error)s") % {'field': field, 'error': error})
                if video_formset.non_form_errors():
                    for error in video_formset.non_form_errors():
                        messages.error(request, _("Erreur vidéos: %(error)s") % {'error': error})
    else:
        form = FormClass()
        formset = PhotoLogementFormSet(queryset=PhotoLogement.objects.none(), prefix='photos')
        video_formset = VideoLogementFormSet(queryset=VideoLogement.objects.none(), prefix='videos')

    etablissement = None
    etablissement_categories = []
    if account_type in ['hotel', 'residence']:
        etablissement = Etablissement.objects.filter(proprietaire=request.user).first()
        if etablissement:
            etablissement_categories = etablissement.categories.order_by('type_logement', 'titre')

    return render(request, template, {
        'form': form,
        'formset': formset,
        'video_formset': video_formset,
        'account_type': account_type,
        'role': role,
        'etablissement': etablissement,
        'etablissement_categories': etablissement_categories,
    })


# ── MODIFICATION ET SUPPRESSION DES ANNONCES ────────────────────────────────

@login_required
@require_http_methods(["GET", "POST"])
def modifier_logement(request, id):
    """Modifier un logement existant"""
    from django.contrib import messages
    
    logement = get_object_or_404(Logement, id=id)
    
    # Vérifier que l'utilisateur est le propriétaire
    if logement.proprietaire != request.user:
        messages.error(request, _('❌ Vous n\'avez pas la permission de modifier cette annonce.'))
        return redirect('logement:detail_logement', id=logement.id)

    if request.user.profile.account_type == 'individu' and request.user.profile.role == 'touriste':
        messages.info(request, _('Le compte Touriste ne peut pas modifier ni republier des annonces.'))
        return redirect('logement:detail_logement', id=logement.id)

    if not request.user.profile.can_publish:
        messages.warning(
            request,
            _('La modification des annonces est réservée aux profils dont les pièces ont été validées.'),
        )
        return redirect('accounts:verification_docs')

    account_type = logement.account_type
    
    # Sélectionner le bon formulaire et template
    if account_type == 'hotel':
        FormClass = LogementHotelForm
        template  = 'logement/modifier_logement_hotel.html'
    elif account_type == 'residence':
        FormClass = LogementResidenceForm
        template  = 'logement/modifier_logement_residence.html'
    elif account_type == 'individu':
        FormClass = LogementProprietaireForm
        template  = 'logement/modifier_logement.html'
    else:
        FormClass = LogementProprietaireForm
        template  = 'logement/modifier_logement.html'
    
    if request.method == 'POST':
        form    = FormClass(request.POST, instance=logement)
        formset = PhotoLogementFormSet(request.POST, request.FILES, instance=logement, prefix='photos')
        video_formset = VideoLogementFormSet(request.POST, request.FILES, instance=logement, prefix='videos')
        
        # Valider le formulaire principal et les formsets
        form_valid = form.is_valid()
        formset_valid = formset.is_valid()
        video_formset_valid = video_formset.is_valid()
        
        if form_valid and formset_valid and video_formset_valid:
            logement = form.save(commit=False)
            
            if account_type == 'hotel' and logement.prix_par_nuit:
                logement.prix = logement.prix_par_nuit
            elif account_type == 'residence' and logement.prix_par_mois:
                logement.prix = logement.prix_par_mois
            
            logement.save()
            
            # Sauvegarder les photos
            formset.instance = logement
            formset.save()
            
            # Sauvegarder les vidéos
            video_formset.instance = logement
            video_formset.save()
            
            messages.success(request, _('✅ Annonce mise à jour avec succès!'))
            return redirect('logement:detail_logement', id=logement.id)
        else:
            # Afficher les erreurs du formulaire principal
            if not form_valid:
                for field, errors in form.errors.items():
                    for error in errors:
                        messages.error(request, f"❌ {field}: {error}")
            
            # Afficher les erreurs du formset photos
            if not formset_valid:
                if formset.non_form_errors():
                    for error in formset.non_form_errors():
                        messages.error(request, _("❌ Erreur photos: %(error)s") % {'error': error})
                for i, form_photo in enumerate(formset):
                    if form_photo.errors:
                        for field, errors in form_photo.errors.items():
                            if field != '__all__':
                                for error in errors:
                                    messages.error(request, _('❌ Photo %(number)s - %(field)s: %(error)s') % {
                                        'number': i + 1,
                                        'field': field,
                                        'error': error,
                                    })
            
            # Afficher les erreurs du formset vidéos
            if not video_formset_valid:
                if video_formset.non_form_errors():
                    for error in video_formset.non_form_errors():
                        messages.error(request, _("❌ Erreur vidéos: %(error)s") % {'error': error})
                for i, form_video in enumerate(video_formset):
                    if form_video.errors:
                        for field, errors in form_video.errors.items():
                            if field != '__all__':
                                for error in errors:
                                    messages.error(request, _('❌ Vidéo %(number)s - %(field)s: %(error)s') % {
                                        'number': i + 1,
                                        'field': field,
                                        'error': error,
                                    })
    else:
        form    = FormClass(instance=logement)
        formset = PhotoLogementFormSet(instance=logement, prefix='photos')
        video_formset = VideoLogementFormSet(instance=logement, prefix='videos')
    
    return render(request, template, {
        'form':          form,
        'formset':       formset,
        'video_formset': video_formset,
        'logement':      logement,
        'is_editing':    True,
    })


@login_required
@require_http_methods(["POST"])
def supprimer_logement(request, id):
    """Supprimer une annonce"""
    from django.contrib import messages
    
    logement = get_object_or_404(Logement, id=id)
    
    # Vérifier que l'utilisateur est le propriétaire
    if logement.proprietaire != request.user:
        messages.error(request, _('❌ Vous n\'avez pas la permission de supprimer cette annonce.'))
        return redirect('logement:detail_logement', id=logement.id)
    
    titre = logement.titre
    logement.delete()
    
    messages.success(request, _('✅ Annonce "%(title)s" supprimée avec succès.') % {'title': titre})
    return redirect('logement:mes_logements')


# ── DASHBOARDS ────────────────────────────────────────────────────────

@login_required
def equipe_etablissement(request):
    etablissement = ensure_owner_establishment(request.user)
    if etablissement is None:
        raise PermissionDenied

    if request.method == 'POST' and request.POST.get('action') == 'retirer':
        employe = get_object_or_404(
            EmployeEtablissement,
            pk=request.POST.get('employe_id'),
            etablissement=etablissement,
        )
        employe.delete()
        messages.success(request, _('Le compte a été retiré de l’équipe.'))
        return redirect('logement:equipe_etablissement')

    if request.method == 'POST' and request.POST.get('action') == 'changer_role':
        employe = get_object_or_404(
            EmployeEtablissement,
            pk=request.POST.get('employe_id'),
            etablissement=etablissement,
        )
        new_role = request.POST.get('role')
        valid_roles = dict(EmployeEtablissement.ROLE_CHOICES)
        if new_role not in valid_roles:
            messages.error(request, _('Cette fonction n’est pas valide.'))
        else:
            employe.role = new_role
            employe.save(update_fields=['role'])
            messages.success(request, _('La fonction du membre a été mise à jour.'))
        return redirect('logement:equipe_etablissement')

    action = request.POST.get('action', '') if request.method == 'POST' else ''
    if request.method == 'POST' and action in ('renvoyer_invitation', 'annuler_invitation'):
        invitation = get_object_or_404(
            InvitationEmployeEtablissement,
            pk=request.POST.get('invitation_id'),
            etablissement=etablissement,
            accepted_at__isnull=True,
            revoked_at__isnull=True,
        )
        if action == 'annuler_invitation':
            invitation.revoked_at = timezone.now()
            invitation.save(update_fields=['revoked_at'])
            messages.success(request, _('L’invitation a été annulée.'))
        else:
            invitation.token = uuid.uuid4()
            invitation.expires_at = timezone.now() + timedelta(days=7)
            invitation.save(update_fields=['token', 'expires_at'])
            if send_establishment_invitation(request, invitation):
                messages.success(request, _('Une nouvelle invitation a été envoyée.'))
            else:
                messages.error(
                    request,
                    _('L’invitation n’a pas pu être envoyée. Vérifiez la configuration e-mail puis réessayez.'),
                )
        return redirect('logement:equipe_etablissement')

    form = InvitationEmployeEtablissementForm(
        request.POST if request.method == 'POST' and action in ('', 'inviter') else None,
        proprietaire=request.user,
    )
    if request.method == 'POST' and action in ('', 'inviter') and form.is_valid():
        email = form.cleaned_data['email']
        now = timezone.now()
        invitation = None
        try:
            with transaction.atomic():
                invitation = InvitationEmployeEtablissement.objects.select_for_update().filter(
                    email__iexact=email,
                    accepted_at__isnull=True,
                    revoked_at__isnull=True,
                ).first()
                if invitation and invitation.etablissement_id != etablissement.pk:
                    form.add_error(
                        'email',
                        _('Une invitation en attente existe déjà pour cette adresse.'),
                    )
                    invitation = None
                elif invitation:
                    invitation.role = form.cleaned_data['role']
                    invitation.invited_by = request.user
                    invitation.token = uuid.uuid4()
                    invitation.expires_at = now + timedelta(days=7)
                    invitation.save(update_fields=[
                        'role', 'invited_by', 'token', 'expires_at',
                    ])
                else:
                    invitation = InvitationEmployeEtablissement.objects.create(
                        etablissement=etablissement,
                        email=email,
                        role=form.cleaned_data['role'],
                        invited_by=request.user,
                        expires_at=now + timedelta(days=7),
                    )
        except IntegrityError:
            invitation = None
            form.add_error(
                'email',
                _('Une invitation pour cette adresse vient d’être créée. Actualisez la page puis réessayez.'),
            )
        if invitation:
            if send_establishment_invitation(request, invitation):
                messages.success(request, _('L’invitation a été envoyée à %(email)s.') % {'email': email})
            else:
                messages.error(
                    request,
                    _('L’invitation a été enregistrée, mais l’e-mail n’a pas pu être envoyé. Vous pouvez réessayer depuis la liste des invitations.'),
                )
            return redirect('logement:equipe_etablissement')

    return render(request, 'logement/equipe_etablissement.html', {
        'etablissement': etablissement,
        'employes': etablissement.employes.select_related('user'),
        'invitations': etablissement.invitations_employes.filter(
            accepted_at__isnull=True,
            revoked_at__isnull=True,
        ),
        'form': form,
        'role_choices': EmployeEtablissement.ROLE_CHOICES,
    })


def _invitation_error(invitation):
    if invitation.accepted_at:
        return _('Cette invitation a déjà été utilisée.')
    if invitation.revoked_at:
        return _('Cette invitation a été annulée par l’établissement.')
    if invitation.expires_at <= timezone.now():
        return _('Cette invitation a expiré. Demandez au propriétaire de vous en envoyer une nouvelle.')
    return None


def accepter_invitation_employe(request, token):
    invitation = get_object_or_404(
        InvitationEmployeEtablissement.objects.select_related('etablissement'),
        token=token,
    )
    invitation_error = _invitation_error(invitation)
    if invitation_error:
        return render(
            request,
            'logement/accepter_invitation_employe.html',
            {'invitation': invitation, 'invitation_error': invitation_error},
            status=410,
        )

    existing_user = User.objects.filter(email__iexact=invitation.email).first()
    if existing_user:
        if request.user.is_authenticated and request.user.pk != existing_user.pk:
            raise PermissionDenied
        if not existing_user.is_active:
            return render(request, 'logement/accepter_invitation_employe.html', {
                'invitation': invitation,
                'existing_user': existing_user,
            })
        if not request.user.is_authenticated:
            return redirect_to_login(
                request.get_full_path(),
                login_url=reverse('accounts:login'),
            )
    elif request.user.is_authenticated:
        raise PermissionDenied

    form = InvitationEmployeInscriptionForm(
        request.POST if request.method == 'POST' else None,
    )
    if request.method == 'POST' and existing_user:
        if request.POST.get('action') != 'accepter':
            raise PermissionDenied
        try:
            with transaction.atomic():
                locked_invitation = InvitationEmployeEtablissement.objects.select_for_update().get(
                    pk=invitation.pk,
                )
                invitation_error = _invitation_error(locked_invitation)
                if invitation_error:
                    return render(request, 'logement/accepter_invitation_employe.html', {
                        'invitation': locked_invitation,
                        'invitation_error': invitation_error,
                    }, status=410)
                if (
                    Etablissement.objects.filter(proprietaire=existing_user).exists()
                    or EmployeEtablissement.objects.filter(user=existing_user).exists()
                ):
                    return render(request, 'logement/accepter_invitation_employe.html', {
                        'invitation': locked_invitation,
                        'invitation_error': _('Ce compte est déjà rattaché à un établissement.'),
                    }, status=409)
                EmployeEtablissement.objects.create(
                    etablissement=locked_invitation.etablissement,
                    user=existing_user,
                    role=locked_invitation.role,
                )
                locked_invitation.accepted_at = timezone.now()
                locked_invitation.save(update_fields=['accepted_at'])
        except IntegrityError:
            messages.error(request, _('Cette invitation ne peut plus être acceptée. Contactez le propriétaire.'))
            return redirect('accounts:dashboard')
        messages.success(request, _('Vous avez rejoint l’équipe de %(name)s.') % {
            'name': invitation.etablissement.nom,
        })
        return redirect('accounts:dashboard')

    if request.method == 'POST' and form.is_valid():
        try:
            with transaction.atomic():
                locked_invitation = InvitationEmployeEtablissement.objects.select_for_update().get(
                    pk=invitation.pk,
                )
                invitation_error = _invitation_error(locked_invitation)
                if invitation_error:
                    return render(request, 'logement/accepter_invitation_employe.html', {
                        'invitation': locked_invitation,
                        'invitation_error': invitation_error,
                    }, status=410)
                if User.objects.filter(email__iexact=locked_invitation.email).exists():
                    form.add_error(
                        None,
                        _('Un compte existe déjà pour cette adresse. Connectez-vous avec ce compte pour accepter l’invitation.'),
                    )
                    return render(request, 'logement/accepter_invitation_employe.html', {
                        'invitation': locked_invitation,
                        'form': form,
                    }, status=409)
                user = form.save(
                    email=locked_invitation.email,
                    etablissement_nom=locked_invitation.etablissement.nom,
                )
                if (
                    Etablissement.objects.filter(proprietaire=user).exists()
                    or EmployeEtablissement.objects.filter(user=user).exists()
                ):
                    raise IntegrityError('The new employee account is already assigned.')
                EmployeEtablissement.objects.create(
                    etablissement=locked_invitation.etablissement,
                    user=user,
                    role=locked_invitation.role,
                )
                locked_invitation.accepted_at = timezone.now()
                locked_invitation.save(update_fields=['accepted_at'])
        except IntegrityError:
            form.add_error(
                None,
                _('Le compte n’a pas pu être rattaché à cet établissement. Contactez le propriétaire.'),
            )
            return render(request, 'logement/accepter_invitation_employe.html', {
                'invitation': invitation,
                'form': form,
            }, status=409)

        authenticated_user = authenticate(
            request,
            username=user.get_username(),
            password=form.cleaned_data['password1'],
        )
        if authenticated_user:
            login(request, authenticated_user)
        else:
            messages.success(request, _('Votre compte a été créé. Connectez-vous pour accéder à votre espace.'))
            return redirect('accounts:login')
        messages.success(request, _('Vous avez rejoint l’équipe de %(name)s.') % {
            'name': invitation.etablissement.nom,
        })
        return redirect('accounts:dashboard')

    return render(request, 'logement/accepter_invitation_employe.html', {
        'invitation': invitation,
        'existing_user': existing_user,
        'form': form,
    })


@login_required
def mes_logements(request):
    logements = Logement.objects.filter(proprietaire=request.user).prefetch_related('photos')
    return render(request, 'logement/mes_logements.html', {
        'logements': logements,
        'total':     logements.count(),
    })


@login_required
def gestion_logements(request):
    logements = Logement.objects.filter(proprietaire=request.user).prefetch_related('photos')
    return render(request, 'logement/gestion_logements.html', {
        'logements': logements,
        'total':     logements.count(),
    })


@login_required
def mes_reservations(request):
    establishment, role = require_establishment_permission(
        request.user,
        'view_reservations',
    )
    account_type = (
        establishment.type_etablissement
        if establishment
        else request.user.profile.account_type
    )
    titre = 'Réservations — Hôtel' if account_type == 'hotel' else 'Réservations — Résidence'
    template = (
        'logement/reservations_hotel.html'
        if account_type == 'hotel'
        else 'logement/reservations_residence.html'
    )

    reservations = Reservation.objects.filter(
        logement__in=accessible_professional_logements(
            request.user,
            establishment,
            role,
        ),
    ).select_related(
        'logement', 'client_user', 'client_user__profile', 'paiement',
    ).prefetch_related('unites').order_by('-created_at')

    search_query = request.GET.get('q', '').strip()
    if search_query:
        search_filter = (
            Q(client_nom__icontains=search_query) |
            Q(client_user__first_name__icontains=search_query) |
            Q(client_user__last_name__icontains=search_query) |
            Q(client_user__username__icontains=search_query) |
            Q(client_email__icontains=search_query) |
            Q(client_user__email__icontains=search_query) |
            Q(client_telephone__icontains=search_query) |
            Q(logement__titre__icontains=search_query) |
            Q(unites__numero__icontains=search_query)
        )
        if search_query.isdigit():
            search_filter |= Q(nombre_chambres=int(search_query))
        reservations = reservations.filter(search_filter).distinct()

    selected_status = request.GET.get('statut', '')
    status_values = {value for value, _label in Reservation.STATUT_CHOICES}
    if selected_status in status_values:
        reservations = reservations.filter(statut=selected_status)
    else:
        selected_status = ''

    reservations = list(reservations)
    today = timezone.localdate()
    for reservation in reservations:
        reservation.can_be_cancelled = (
            role == OWNER_ROLE
            and reservation.statut in ('pending', 'confirmed')
            and reservation.date_arrivee >= today
        )

    return render(request, template, {
        'titre':        titre,
        'reservations': reservations,
        'nb_reservations': len(reservations),
        'search_query': search_query,
        'selected_status': selected_status,
        'status_choices': Reservation.STATUT_CHOICES,
        'establishment_role': role,
    })


@login_required
@require_POST
def changer_statut_reservation(request, reservation_id):
    establishment, role = require_establishment_permission(
        request.user,
        'update_reservations',
    )
    reservation = get_object_or_404(
        Reservation,
        pk=reservation_id,
        logement__in=accessible_professional_logements(
            request.user,
            establishment,
            role,
        ),
    )
    transitions = {
        'check_in': (
            'confirmed',
            'checked_in',
            _('L’arrivée du client a été enregistrée.'),
        ),
        'check_out': (
            'checked_in',
            'completed',
            _('Le séjour est clôturé ; la chambre est de nouveau disponible.'),
        ),
    }
    transition = transitions.get(request.POST.get('action'))
    if transition and reservation.statut == transition[0]:
        if (
            request.POST.get('action') == 'check_in'
            and not reservation.date_arrivee <= timezone.localdate() < reservation.date_depart
        ):
            messages.error(request, _('L’arrivée ne peut être enregistrée que pendant les dates prévues du séjour.'))
        else:
            reservation.statut, message = transition[1:]
            reservation.save(update_fields=['statut', 'updated_at'])
            messages.success(request, message)
    else:
        messages.error(request, _('Cette réservation ne peut pas changer de statut.'))
    return redirect('logement:mes_reservations')


@login_required
def calendrier_reservations(request):
    establishment, role = require_establishment_permission(
        request.user,
        'view_calendar',
    )
    if request.method == 'POST':
        require_establishment_permission(request.user, 'manage_calendar')

    account_type = (
        establishment.type_etablissement
        if establishment
        else request.user.profile.account_type
    )
    titre = 'Calendrier — Hôtel' if account_type == 'hotel' else 'Calendrier — Résidence'
    logements = accessible_professional_logements(
        request.user,
        establishment,
        role,
    ).order_by('titre')

    try:
        year = int(request.GET.get('year', date.today().year))
        month = int(request.GET.get('month', date.today().month))
        if month < 1 or month > 12:
            raise ValueError
    except (TypeError, ValueError):
        year, month = date.today().year, date.today().month

    selected_id = request.GET.get('logement') or request.POST.get('logement')
    logement = logements.filter(id=selected_id).first() if selected_id else logements.first()
    action = request.POST.get('action') if request.method == 'POST' else None
    form = BlocageCalendrierForm(
        request.POST if action == 'block' else None,
        initial={'logement': logement.id if logement else None},
    )
    form.fields['logement'].queryset = logements
    tarif_form = TarifSaisonnierForm(
        request.POST if action == 'seasonal_price' else None,
        initial={'logement': logement.id if logement else None},
        logements=logements,
    )

    if request.method == 'POST':
        if action == 'block' and form.is_valid():
            blocage = form.save(commit=False)
            if logements.filter(id=blocage.logement_id).exists():
                blocage.save()
                return redirect(f'{request.path}?year={blocage.date_debut.year}&month={blocage.date_debut.month}&logement={blocage.logement_id}')
        elif action == 'seasonal_price' and tarif_form.is_valid():
            date_courante = tarif_form.cleaned_data['date_debut']
            date_fin = tarif_form.cleaned_data['date_fin']
            logement_tarif = tarif_form.cleaned_data['logement']
            with transaction.atomic():
                while date_courante <= date_fin:
                    DisponibiliteCalendrier.objects.update_or_create(
                        logement=logement_tarif,
                        date=date_courante,
                        defaults={'prix_special': tarif_form.cleaned_data['prix_special']},
                    )
                    date_courante += timedelta(days=1)
            messages.success(request, _('Le tarif saisonnier a été enregistré.'))
            return redirect(
                f'{request.path}?year={tarif_form.cleaned_data["date_debut"].year}'
                f'&month={tarif_form.cleaned_data["date_debut"].month}'
                f'&logement={logement_tarif.pk}'
            )

    days = []
    if logement:
        month_days = calendar_module.Calendar(firstweekday=0).monthdayscalendar(year, month)
        month_start = date(year, month, 1)
        month_end = date(year, month, calendar_module.monthrange(year, month)[1]) + timedelta(days=1)
        reservations = logement.reservations.filter(
            date_arrivee__lt=month_end,
            date_depart__gt=month_start,
            statut__in=['pending', 'confirmed', 'checked_in'],
        ).select_related('client_user').prefetch_related('unites').order_by('date_arrivee')
        blocks = logement.blocages.filter(
            date_debut__lt=month_end,
            date_fin__gt=month_start,
        )
        overrides = {item.date: item for item in logement.disponibilites.filter(date__year=year, date__month=month)}

        day_reservations_by_date = {}
        for reservation in reservations:
            current = reservation.date_arrivee
            while current < reservation.date_depart and current < month_end:
                if current >= month_start:
                    day_reservations_by_date.setdefault(current, []).append(reservation)
                current += timedelta(days=1)

        block_by_date = {}
        for block in blocks:
            current = block.date_debut
            while current < block.date_fin and current < month_end:
                if current >= month_start:
                    block_by_date[current] = block
                current += timedelta(days=1)

        for week in month_days:
            for day_number in week:
                if not day_number:
                    days.append(None)
                    continue
                current = date(year, month, day_number)
                block = block_by_date.get(current)
                day_reservations = day_reservations_by_date.get(current, [])
                reserved_units = sum(
                    len(item.unites.all()) or item.nombre_chambres or 1
                    for item in day_reservations
                )
                available_units = max(logement.unites_totales - reserved_units, 0)
                override = overrides.get(current)
                confirmed_reservations = [
                    item for item in day_reservations if item.statut == 'confirmed'
                ]
                checked_in_reservations = [
                    item for item in day_reservations if item.statut == 'checked_in'
                ]
                pending_reservations = [
                    item for item in day_reservations if item.statut == 'pending'
                ]
                if block or (override and override.statut == 'bloquer'):
                    status = 'blocked'
                    label = block.motif if block else 'Indisponible'
                elif checked_in_reservations:
                    status, label = 'reserved', 'En séjour'
                elif confirmed_reservations:
                    status, label = 'reserved', 'Réservé'
                elif pending_reservations:
                    status, label = 'pending', 'En attente'
                elif override and override.statut == 'occupe':
                    status, label = 'reserved', 'Occupé'
                else:
                    status, label = 'available', 'Disponible'
                days.append({
                    'number': day_number,
                    'status': status,
                    'label': label,
                    'special_price': override.prix_special if override else None,
                    'reserved_units': reserved_units,
                    'available_units': available_units,
                    'reservations': day_reservations,
                    'is_blocked': bool(block or (override and override.statut == 'bloquer')),
                })

    previous = (date(year, month, 1) - timedelta(days=1)).replace(day=1)
    next_month = (date(year, month, 28) + timedelta(days=4)).replace(day=1)
    return render(request, 'logement/calendrier_reservations.html', {
        'titre': titre,
        'logements': logements,
        'logement': logement,
        'blocage_form': form,
        'tarif_form': tarif_form,
        'days': days,
        'calendar_month': date(year, month, 1),
        'previous_month': previous,
        'next_month': next_month,
        'weekdays': ['Lun', 'Mar', 'Mer', 'Jeu', 'Ven', 'Sam', 'Dim'],
        'inventory_total': logement.unites_totales if logement else 0,
        'inventory_reserved': logement.reserved_units_for_date(date.today()) if logement else 0,
        'inventory_available': logement.available_units_for_date(date.today()) if logement else 0,
        'can_manage_calendar': 'manage_calendar' in ROLE_PERMISSIONS.get(role, set()),
    })


@login_required
def mes_paiements(request):
    establishment, role = require_establishment_permission(
        request.user,
        'view_payments',
    )
    paiements_queryset = Paiement.objects.filter(
        reservation__logement__in=accessible_professional_logements(
            request.user,
            establishment,
            role,
        ),
    )
    paiements = (
        paiements_queryset
        .select_related('reservation', 'reservation__logement', 'reservation__client_user')
        .order_by('-created_at')
    )

    total_recu = sum((p.montant for p in paiements if p.statut == 'completed'), 0)
    total_en_attente = sum((p.montant for p in paiements if p.statut == 'pending'), 0)

    return render(request, 'logement/mes_paiements.html', {
        'paiements': paiements,
        'total_recu': total_recu,
        'total_en_attente': total_en_attente,
        'nb_paiements': paiements.count(),
        'can_confirm_cash': 'confirm_cash_payment' in ROLE_PERMISSIONS.get(role, set()),
        'can_refund_payments': 'refund_payment' in ROLE_PERMISSIONS.get(role, set()),
    })


@login_required
@require_POST
def confirmer_paiement_especes(request, paiement_id):
    try:
        with transaction.atomic():
            reservation, paiement = _lock_owner_payment(
                request.user,
                paiement_id,
                'confirm_cash_payment',
            )
            if (
                paiement.methode != 'cash'
                or paiement.statut != 'pending'
                or reservation.statut == 'cancelled'
            ):
                messages.error(request, _('Ce paiement ne peut pas être confirmé comme paiement sur place.'))
            else:
                paiement.statut = 'completed'
                paiement.completed_at = timezone.now()
                paiement.save(update_fields=['statut', 'completed_at'])
                reservation.paye = True
                reservation.save(update_fields=['paye', 'updated_at'])
                messages.success(request, _('Paiement sur place enregistré.'))
    except OperationalError as exc:
        if 'locked' not in str(exc).casefold():
            raise
        logging.getLogger(__name__).warning(
            'Base de données verrouillée pendant la confirmation du paiement %s.',
            paiement_id,
            exc_info=True,
        )
        messages.error(
            request,
            _('La base de données est temporairement occupée. Réessayez dans quelques secondes.'),
        )
    return redirect('logement:mes_paiements')


def _lock_owner_payment(user, paiement_id, permission):
    establishment, role = require_establishment_permission(user, permission)
    paiement_reference = get_object_or_404(
        Paiement.objects.filter(
            reservation__logement__in=accessible_professional_logements(
                user,
                establishment,
                role,
            ),
        ),
        pk=paiement_id,
    )
    reservation = get_object_or_404(
        Reservation.objects.select_for_update(),
        pk=paiement_reference.reservation_id,
    )
    if reservation.logement_id not in accessible_professional_logements(
        user,
        establishment,
        role,
    ).values_list('id', flat=True):
        raise Http404
    paiement = get_object_or_404(
        Paiement.objects.select_for_update(),
        pk=paiement_id,
        reservation_id=reservation.pk,
    )
    return reservation, paiement


@login_required
@require_POST
def marquer_paiement_rembourse(request, paiement_id):
    with transaction.atomic():
        reservation, paiement = _lock_owner_payment(
            request.user,
            paiement_id,
            'refund_payment',
        )
        if paiement.statut != 'completed' or reservation.statut != 'cancelled':
            messages.error(
                request,
                _('Seul un paiement reçu pour une réservation annulée peut être marqué comme remboursé.'),
            )
        else:
            paiement.statut = 'refunded'
            paiement.save(update_fields=['statut'])
            reservation.paye = False
            reservation.save(update_fields=['paye', 'updated_at'])
            messages.success(
                request,
                _('Remboursement enregistré. Assurez-vous que le remboursement a bien été effectué auprès du moyen de paiement.'),
            )
    return redirect('logement:mes_paiements')


@login_required
def mes_clients(request):
    establishment, role = require_establishment_permission(
        request.user,
        'view_clients',
    )
    account_type = (
        establishment.type_etablissement
        if establishment
        else request.user.profile.account_type
    )
    titre = 'Clients — Hôtel' if account_type == 'hotel' else 'Locataires — Résidence'
    reservations = Reservation.objects.filter(
        logement__in=accessible_professional_logements(
            request.user,
            establishment,
            role,
        ),
    ).select_related('logement', 'client_user').order_by('-created_at')
    payments_by_reservation = dict(
        Paiement.objects.filter(
            reservation__in=reservations,
            statut='completed',
        ).values('reservation_id').annotate(total=Sum('montant')).values_list(
            'reservation_id',
            'total',
        )
    )

    clients = {}
    for reservation in reservations:
        key = reservation.client_user_id or reservation.client_email
        if key not in clients:
            clients[key] = {
                'client_name': reservation.client_user.get_full_name() or reservation.client_user.username if reservation.client_user else reservation.client_nom,
                'email': reservation.client_email,
                'telephone': reservation.client_telephone,
                'derniere_reservation': reservation.date_depart,
                'total_depense': 0,
                'nb_reservations': 0,
                'logements': [],
            }

        client = clients[key]
        client['total_depense'] += payments_by_reservation.get(reservation.pk, 0)
        client['nb_reservations'] += 1
        client['logements'].append(reservation.logement.titre)
        if reservation.date_depart > client['derniere_reservation']:
            client['derniere_reservation'] = reservation.date_depart

    client_list = sorted(clients.values(), key=lambda item: item['total_depense'], reverse=True)

    return render(request, 'logement/mes_clients.html', {
        'titre':   titre,
        'clients': client_list,
        'nb_clients': len(client_list),
    })


@login_required
def avis_clients(request):
    establishment, role = require_establishment_permission(
        request.user,
        'view_reviews',
    )
    avis = AvisLogement.objects.filter(
        logement__in=accessible_professional_logements(
            request.user,
            establishment,
            role,
        ),
        est_visible=True,
        parent__isnull=True,
    ).select_related('logement', 'reservation', 'auteur').order_by('-created_at')

    note_moyenne = 0
    if avis.exists():
        notes = [item.note_logement for item in avis if item.note_logement is not None]
        if notes:
            note_moyenne = round(sum(notes) / len(notes), 1)

    return render(request, 'logement/avis_clients.html', {
        'avis': avis,
        'note_moyenne': note_moyenne,
        'nb_avis': avis.count(),
    })


@login_required
def statistiques_professionnel(request):
    establishment, role = require_establishment_permission(
        request.user,
        'view_statistics',
    )
    logements = accessible_professional_logements(
        request.user,
        establishment,
        role,
    )
    reservations = Reservation.objects.filter(
        logement__in=logements,
    ).select_related('logement').prefetch_related('unites')
    paiements = list(
        Paiement.objects.filter(
            reservation__logement__in=logements,
            statut='completed',
        ).select_related('reservation', 'reservation__logement')
    )
    avis = AvisLogement.objects.filter(
        logement__in=logements,
        est_visible=True,
        parent__isnull=True,
    )
    notes = [item.note_logement for item in avis if item.note_logement is not None]

    total_logements = logements.count()
    total_reservations = reservations.count()
    revenu_total = sum((paiement.montant for paiement in paiements), 0)
    note_moyenne = round(sum(notes) / len(notes), 1) if notes else 0
    total_rooms = sum(logement.unites_totales for logement in logements)
    occupied_nights = 0

    # Build a stable twelve-month series so the dashboard remains useful even
    # when the database contains sparse or incomplete historical data.
    today = timezone.localdate()
    months = []
    for offset in range(11, -1, -1):
        month_index = today.year * 12 + today.month - 1 - offset
        month_year, month_number = divmod(month_index, 12)
        month_number += 1
        month_start = date(month_year, month_number, 1)
        if month_number == 12:
            month_end = date(month_year + 1, 1, 1)
        else:
            month_end = date(month_year, month_number + 1, 1)
        months.append((month_start, month_end))

    month_labels = [month_start.strftime('%b %Y') for month_start, _ in months]
    monthly_revenue = []
    monthly_reservations = []
    monthly_occupancy = []
    monthly_reviews = []

    for month_start, month_end in months:
        month_reservations = [
            reservation for reservation in reservations
            if month_start <= reservation.date_arrivee < month_end
        ]
        occupied_month_reservations = [
            reservation for reservation in reservations
            if reservation.date_arrivee < month_end
            and reservation.date_depart > month_start
            if reservation.statut in ['confirmed', 'checked_in', 'completed']
        ]
        month_nights = 0
        for reservation in occupied_month_reservations:
            stay_start = max(reservation.date_arrivee, month_start)
            stay_end = min(reservation.date_depart, month_end)
            nights = max((stay_end - stay_start).days, 0)
            room_count = len(reservation.unites.all()) or reservation.nombre_chambres or 1
            month_nights += nights * room_count
        days_in_month = (month_end - month_start).days
        capacity = max(total_rooms * days_in_month, 1)
        month_reviews = [
            review for review in avis
            if month_start <= review.created_at.date() < month_end
            and review.note_logement is not None
        ]

        monthly_revenue.append(float(sum(
            paiement.montant for paiement in paiements
            if month_start <= (paiement.completed_at or paiement.created_at).date() < month_end
        )))
        monthly_reservations.append(len(month_reservations))
        monthly_occupancy.append(round(min((month_nights / capacity) * 100, 100), 1))
        occupied_nights += month_nights
        monthly_reviews.append(round(
            sum(review.note_logement for review in month_reviews) / len(month_reviews), 1
        ) if month_reviews else 0)

    reservation_statuses = [
        {'label': label, 'value': reservations.filter(statut=value).count()}
        for value, label in Reservation.STATUT_CHOICES
    ]
    property_revenue = []
    for logement in logements:
        amount = sum(
            paiement.montant for paiement in paiements
            if paiement.reservation.logement_id == logement.id
        )
        property_revenue.append({'label': logement.titre, 'value': float(amount)})

    available_nights = max(total_rooms * 365, 1)
    taux_occupation = round(min((occupied_nights / available_nights) * 100, 100), 1)
    return render(request, 'logement/statistiques.html', {
        'total_logements': total_logements,
        'total_reservations': total_reservations,
        'taux_occupation': taux_occupation,
        'revenu_total': revenu_total,
        'note_moyenne': note_moyenne,
        'nb_avis': avis.count(),
        'nb_paiements': len(paiements),
        'reservations': reservations.order_by('-created_at')[:10],
        'chart_data': {
            'labels': month_labels,
            'revenus': monthly_revenue,
            'reservations': monthly_reservations,
            'occupation': monthly_occupancy,
            'avis': monthly_reviews,
            'statuts': reservation_statuses,
            'logements': property_revenue,
        },
    })