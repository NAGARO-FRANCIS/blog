from django.contrib.auth.models import User
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class ProfileVerification(models.Model):
    """Relation de vérification mutuelle entre profils."""
    verifier = models.ForeignKey(User, on_delete=models.CASCADE, related_name='verifications_given')
    verified_profile = models.ForeignKey('Profile', on_delete=models.CASCADE, related_name='verifications_received')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('verifier', 'verified_profile')
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.verifier} a vérifié {self.verified_profile}'


class Profile(models.Model):
    ACCOUNT_TYPE_CHOICES = [
        ('individu', _('Individu')),
        ('residence', _('Gestionnaire de Résidence')),
        ('hotel', _('Gestionnaire d\'Hôtel')),
    ]

    ROLE_CHOICES = [
        ('locataire', _('Locataire')),
        ('touriste', _('Touriste')),
        ('proprietaire', _('Propriétaire')),
    ]

    SEXE_CHOICES = [
        ('M', _('Masculin')),
        ('F', _('Féminin')),
        ('O', _('Autre')),
    ]

    LANGUAGE_CHOICES = [
        ('fr', 'Français'),
        ('en', 'English'),
    ]

    PIECE_IDENTITE_CHOICES = [
        ('cni', _('Carte Nationale d\'Identité')),
        ('passport', _('Passeport')),
        ('permis', _('Permis de conduire')),
        ('carte_sejour', _('Carte de séjour')),
        ('carte_etudiant', _('Carte d\'étudiant')),
    ]

    VERIFICATION_STATUS_CHOICES = [
        ('pending', _('⏳ En attente de vérification')),
        ('verified', _('✅ Vérifié')),
        ('rejected', _('❌ Rejeté')),
        ('flagged', _('⚠️ Signalé')),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    preferred_language = models.CharField(
        max_length=5,
        choices=LANGUAGE_CHOICES,
        default='fr',
    )
    # Type de compte
    account_type = models.CharField(
        max_length=20,
        choices=ACCOUNT_TYPE_CHOICES,
        default='individu',
        help_text="Type de compte utilisateur"
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='locataire')

    # Informations personnelles
    ville = models.CharField(max_length=100)
    quartier = models.CharField(max_length=100, blank=True)
    date_naissance = models.DateField(null=True, blank=True)
    sexe = models.CharField(max_length=1, choices=SEXE_CHOICES, blank=True)
    profession = models.CharField(max_length=120, blank=True)
    telephone = models.CharField(max_length=20)

    # Photo de profil
    photo_profil = models.ImageField(upload_to='profiles/', blank=True, null=True, help_text="Photo de profil")
    photo_couverture = models.ImageField(upload_to='profile_covers/', blank=True, null=True, help_text="Photo de couverture")

    # Pièce d'identité
    type_piece_identite = models.CharField(
        max_length=20,
        choices=PIECE_IDENTITE_CHOICES,
        blank=True,
        help_text="Type de pièce d'identité"
    )
    numero_piece_identite = models.CharField(
        max_length=50,
        unique=True,
        null=True,
        blank=True,
        help_text="Numéro de la pièce d'identité"
    )

    # Statut et vérification
    verification_status = models.CharField(
        max_length=20,
        choices=VERIFICATION_STATUS_CHOICES,
        default='pending',
        help_text="Statut de vérification de l'inscription"
    )
    verified = models.BooleanField(default=False)
    verification_date = models.DateTimeField(null=True, blank=True)
    
    activation_token = models.CharField(max_length=100, blank=True, default='')
    activation_token_created_at = models.DateTimeField(null=True, blank=True)
    email_verified = models.BooleanField(default=False)
    # Vérification par téléphone
    phone_verification_code = models.CharField(max_length=10, blank=True, default='')
    phone_verification_created_at = models.DateTimeField(null=True, blank=True)
    phone_verified = models.BooleanField(default=False)
    date_creation = models.DateTimeField(auto_now_add=True)
    derniere_connexion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date_creation']

    def __str__(self):
        return f'Profil de {self.user.get_full_name() or self.user.username}'

    def get_full_name(self):
        return f"{self.user.first_name} {self.user.last_name}".strip()

    def peut_publier_dans_ville(self, ville):
        """Vérifie si l'utilisateur peut publier dans une ville donnée"""
        return self.ville.lower().strip() == ville.lower().strip()

    @property
    def est_verifie(self):
        return self.verification_status == 'verified'

    @property
    def uploaded_required_identity_document_count(self):
        required_documents = {'id_front', 'id_back', 'selfie'}
        return len({
            document.document_type
            for document in self.documents.all()
            if document.document_type in required_documents
        })

    @property
    def has_required_identity_documents(self):
        return self.uploaded_required_identity_document_count == 3

    @property
    def has_verified_identity_documents(self):
        required_documents = {'id_front', 'id_back', 'selfie'}
        verified_documents = set(
            self.documents.filter(
                status='verified',
                document_type__in=required_documents,
            ).values_list('document_type', flat=True)
        )
        return verified_documents == required_documents

    @property
    def can_reserve_or_message(self):
        return (
            self.verified
            and self.verification_status == 'verified'
            and self.has_verified_identity_documents
        )

    @property
    def identity_interaction_block_reason(self):
        return _(
            'La réservation et l’envoi de messages nécessitent l’approbation de vos trois pièces '
            'd’identité. Déposez ou remplacez les pièces refusées, puis attendez leur validation.'
        )

    @property
    def publication_block_reason(self):
        if self.account_type == 'individu' and self.role == 'touriste':
            return _('Le compte Touriste peut consulter les annonces, mais ne peut pas en publier.')

        if (
            not self.verified
            or self.verification_status != 'verified'
            or not self.has_verified_identity_documents
        ):
            return _('La publication attend l’approbation de vos trois pièces d’identité.')

        if self.account_type in {'hotel', 'residence'}:
            professional_profile = self._professional_profile()
            if not professional_profile:
                return _('Les informations de votre établissement doivent être complétées et vérifiées.')
            if not professional_profile.is_verified:
                return _('Vos pièces d’établissement sont en attente de vérification par notre équipe.')

        return ''

    @property
    def can_publish(self):
        return not self.publication_block_reason

    @property
    def verified_by_count(self):
        return self.verifications_received.count()

    def has_verified_by(self, user):
        if not user or not user.is_authenticated:
            return False
        return self.verifications_received.filter(verifier=user).exists()

    def _professional_profile(self):
        try:
            return self.professional_profile
        except ProfessionalProfile.DoesNotExist:
            return None

    @property
    def establishment_name(self):
        prof = self._professional_profile()
        return prof.establishment_name if prof else None

    @property
    def siret_or_rccm(self):
        prof = self._professional_profile()
        return prof.siret_or_rccm if prof else None

    @property
    def establishment_address(self):
        prof = self._professional_profile()
        return prof.establishment_address if prof else None

    @property
    def establishment_city(self):
        prof = self._professional_profile()
        return prof.establishment_city if prof else None

    @property
    def establishment_postal_code(self):
        prof = self._professional_profile()
        return prof.establishment_postal_code if prof else None

    @property
    def establishment_country(self):
        prof = self._professional_profile()
        return prof.establishment_country if prof else None

    @property
    def establishment_photo(self):
        prof = self._professional_profile()
        return prof.establishment_photo if prof else None

    @property
    def establishment_type(self):
        prof = self._professional_profile()
        return prof.establishment_type if prof else None

    @property
    def establishment_website(self):
        prof = self._professional_profile()
        return prof.website if prof else None

    @property
    def establishment_number_of_rooms(self):
        prof = self._professional_profile()
        return prof.number_of_rooms if prof else None

    @property
    def establishment_number_of_floors(self):
        prof = self._professional_profile()
        return prof.number_of_floors if prof else None

    @property
    def ville_residence(self):
        return self.ville

    def clean(self):
        from django.core.exceptions import ValidationError
        # Allow telephone to be empty for new profiles
        pass


class ProfessionalProfile(models.Model):
    """Profil étendu pour les gestionnaires de résidence et d'hôtel"""
    ESTABLISHMENT_TYPE_CHOICES = [
        ('residence', _('Résidence')),
        ('hotel', _('Hôtel')),
    ]

    profile = models.OneToOneField(Profile, on_delete=models.CASCADE, related_name='professional_profile')
    
    # Informations de l'établissement
    establishment_type = models.CharField(
        max_length=20,
        choices=ESTABLISHMENT_TYPE_CHOICES,
        help_text=_("Type d'établissement")
    )
    establishment_name = models.CharField(
        max_length=200,
        help_text=_("Nom officiel de l'établissement")
    )
    
    # Détails légaux
    siret_or_rccm = models.CharField(
        max_length=50,
        unique=True,
        help_text=_("SIRET (France) ou RCCM (Côte d'Ivoire)")
    )
    legal_representative = models.CharField(
        max_length=150,
        help_text=_("Représentant légal de l'établissement")
    )
    legal_phone = models.CharField(
        max_length=20,
        help_text=_("Téléphone de contact légal")
    )
    
    # Adresse de l'établissement
    establishment_address = models.CharField(max_length=255)
    establishment_city = models.CharField(max_length=100)
    establishment_postal_code = models.CharField(max_length=10, blank=True)
    establishment_country = models.CharField(max_length=100, default='Côte d\'Ivoire')
    
    # Détails de l'établissement
    number_of_rooms = models.PositiveIntegerField(
        help_text=_("Nombre de chambres/unités")
    )
    number_of_floors = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=_("Nombre d'étages")
    )
    website = models.URLField(blank=True, help_text=_("Site web de l'établissement"))
    
    # Équipements
    wifi = models.BooleanField(default=False)
    parking = models.BooleanField(default=False)
    restaurant = models.BooleanField(default=False)
    reception_24h = models.BooleanField(default=False, help_text=_("Réception 24h/24"))
    air_conditioning = models.BooleanField(default=False)
    laundry_service = models.BooleanField(default=False)
    gym = models.BooleanField(default=False)
    conference_room = models.BooleanField(default=False)
    
    # Documents requis
    legal_document = models.FileField(
        upload_to='professional_docs/%Y/%m/',
        help_text=_("Document légal de constitution")
    )
    establishment_photo = models.ImageField(
        upload_to='professional_photos/%Y/%m/',
        help_text=_("Photo de façade de l'établissement")
    )
    
    # Statuts
    is_verified = models.BooleanField(default=False)
    verification_date = models.DateTimeField(null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def eligible_for_automatic_verification(self):
        profile = self.profile
        return (
            not self.is_verified
            and profile.account_type in {'hotel', 'residence'}
            and self.establishment_type == profile.account_type
            and profile.verified
            and profile.verification_status == 'verified'
            and profile.has_verified_identity_documents
            and bool(self.legal_document and self.establishment_photo)
        )

    def __str__(self):
        return f"{self.establishment_name} ({self.get_establishment_type_display()})"


class DocumentVerification(models.Model):
    DOCUMENT_TYPE_CHOICES = [
        ('id_front', _('Pièce d\'identité - Avant')),
        ('id_back', _('Pièce d\'identité - Arrière')),
        ('selfie', _('Selfie avec pièce d\'identité')),
        ('proof_address', _('Preuve de résidence')),
    ]

    STATUS_CHOICES = [
        ('pending', _('⏳ En attente')),
        ('verified', _('✅ Approuvé')),
        ('rejected', _('❌ Rejeté')),
        ('flagged', _('⚠️ À revoir')),
    ]

    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='documents')
    document_type = models.CharField(max_length=20, choices=DOCUMENT_TYPE_CHOICES)
    document_file = models.FileField(upload_to='verification_docs/%Y/%m/')
    
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    
    # Métadonnées
    uploaded_at = models.DateTimeField(auto_now_add=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='verified_documents')
    
    # Notes d'admin
    admin_notes = models.TextField(blank=True, help_text=_("Notes pour l'admin sur la vérification"))
    rejection_reason = models.CharField(max_length=255, blank=True, help_text=_("Raison du rejet"))
    
    # Sécurité
    file_hash = models.CharField(max_length=64, blank=True, help_text=_("SHA256 du fichier pour anti-fraude"))
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)
    
    class Meta:
        ordering = ['-uploaded_at']
        unique_together = [('profile', 'document_type')]

    def __str__(self):
        return f"{self.profile.user.username} - {self.get_document_type_display()}"

    def is_complete_verification(self):
        """Vérifie si tous les documents requis sont présents"""
        required_docs = ['id_front', 'id_back', 'selfie']
        documents = self.profile.documents.filter(
            status='verified',
            document_type__in=required_docs
        ).values_list('document_type', flat=True)
        return set(documents) == set(required_docs)


class VerificationLog(models.Model):
    """Log de toutes les actions de vérification pour l'audit"""
    ACTION_CHOICES = [
        ('created', 'Inscription créée'),
        ('account_activated', 'Compte activé manuellement'),
        ('document_uploaded', 'Document téléchargé'),
        ('document_verified', 'Document approuvé'),
        ('document_rejected', 'Document rejeté'),
        ('profile_rejected', 'Inscription rejetée'),
        ('establishment_verified', 'Établissement vérifié'),
        ('profile_flagged', 'Profil signalé'),
        ('profile_verified', 'Profil vérifié'),
        ('profile_banned', 'Profil banni'),
    ]

    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='verification_logs')
    action = models.CharField(max_length=30, choices=ACTION_CHOICES)
    details = models.TextField(blank=True)
    performed_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        return f"{self.profile.user.username} - {self.get_action_display()}"


@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, **kwargs):
    if created:
        try:
            # Use get_or_create for safety
            Profile.objects.get_or_create(user=instance)
        except Exception as e:
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f"Error creating profile for user {instance.id}: {str(e)}")


# ================================
# MODÈLES D'ABONNEMENT ET NOTIFICATIONS
# ================================

class Subscription(models.Model):
    """Modèle pour gérer les abonnements entre utilisateurs (comme YouTube)"""
    
    subscriber = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='subscriptions',
        help_text="Utilisateur qui s'abonne"
    )
    creator = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='subscribers',
        help_text="Utilisateur dont on s'abonne"
    )
    
    subscribed_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)
    notify_on_new_listing = models.BooleanField(
        default=True,
        help_text="Notifier quand cette personne publie une annonce"
    )
    
    class Meta:
        unique_together = [('subscriber', 'creator')]
        ordering = ['-subscribed_at']
        indexes = [
            models.Index(fields=['subscriber', 'is_active']),
            models.Index(fields=['creator', 'is_active']),
        ]
    
    def __str__(self):
        return f"{self.subscriber.username} s'abonne à {self.creator.username}"
    
    @property
    def creator_name(self):
        return self.creator.profile.get_full_name() or self.creator.username
    
    @property
    def subscriber_count(self):
        """Nombre total d'abonnés du créateur"""
        return Subscription.objects.filter(creator=self.creator, is_active=True).count()


class Notification(models.Model):
    """Modèle pour gérer les notifications"""
    
    NOTIFICATION_TYPES = [
        ('new_listing', 'Nouvelle annonce'),
        ('subscription', 'Nouvel abonné'),
        ('message', 'Nouveau message'),
        ('reservation', 'Nouvelle réservation'),
        ('payment', 'Paiement reçu'),
        ('favorite', 'Ajout aux favoris'),
        ('approval', 'Annonce approuvée'),
        ('system', 'Notification système'),
    ]
    
    recipient = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='notifications',
        help_text="Utilisateur qui reçoit la notification"
    )
    notification_type = models.CharField(
        max_length=20,
        choices=NOTIFICATION_TYPES,
        default='system'
    )
    
    # Contenu
    title = models.CharField(max_length=200)
    message = models.TextField()
    
    # Métadonnées
    actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='notifications_created',
        help_text="Utilisateur qui a déclenché la notification"
    )
    
    # Liens
    related_listing_id = models.PositiveIntegerField(null=True, blank=True)
    related_reservation_id = models.PositiveIntegerField(null=True, blank=True)
    related_payment_id = models.PositiveIntegerField(null=True, blank=True)
    related_subscription_id = models.PositiveIntegerField(null=True, blank=True)
    
    # Statut
    is_read = models.BooleanField(default=False)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['recipient', 'is_read']),
            models.Index(fields=['recipient', '-created_at']),
        ]
    
    def __str__(self):
        return f"Notification pour {self.recipient.username}: {self.title}"
    
    def mark_as_read(self):
        """Marquer la notification comme lue"""
        if not self.is_read:
            self.is_read = True
            self.read_at = timezone.now()
            self.save(update_fields=['is_read', 'read_at'])
    
    @property
    def actor_name(self):
        if self.actor:
            return self.actor.profile.get_full_name() or self.actor.username
        return "Système"
    
    @classmethod
    def create_new_listing_notification(cls, subscriber, creator, listing):
        """Créer une notification pour une nouvelle annonce"""
        return cls.objects.create(
            recipient=subscriber,
            notification_type='new_listing',
            title=f"{creator.profile.get_full_name() or creator.username} a publié une annonce",
            message=f'Nouvelle annonce: "{listing.titre}"',
            actor=creator,
            related_listing_id=listing.id
        )
    
    @classmethod
    def create_subscription_notification(cls, subscriber, creator):
        """Créer une notification pour un nouvel abonné"""
        return cls.objects.create(
            recipient=creator,
            notification_type='subscription',
            title=f"Nouvel abonné",
            message=f"{subscriber.profile.get_full_name() or subscriber.username} s'est abonné à vous",
            actor=subscriber,
            related_subscription_id=subscriber.id
        )
