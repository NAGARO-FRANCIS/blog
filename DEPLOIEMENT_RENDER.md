# Préparer le déploiement temporaire sur Render

## Environnement staging

Le Blueprint `render.yaml` prépare un service staging, un disque Render persistant
pour `/var/data/media` et des migrations PostgreSQL avant le démarrage. Le disque
Render nécessite un plan payant; il est mono-instance. `autoDeployTrigger: off`
évite un déploiement automatique avant validation.

Renseigner dans Render les variables demandées par le Blueprint :

- `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST` : valeurs de la base PostgreSQL
  Render, en privilégiant son adresse interne.
- `ALLOWED_HOSTS` : nom d’hôte exact du service Render.
- `CSRF_TRUSTED_ORIGINS` : origine HTTPS exacte, par exemple
  `https://<nom-du-service>.onrender.com`.
- Pour l’envoi de SMS, définir `SMS_BACKEND=zavudev` et enregistrer
  `ZAVUDEV_API_KEY` comme secret du service. Sans ces variables, le backend
  console ne délivre aucun SMS.

Le Blueprint désactive CinetPay et SasPay. Ne pas ajouter de clés live au service
de test. Les inscriptions restent publiques; ne donner ni `is_staff` ni une
habilitation finance aux comptes testeurs.

Ne pas activer les paiements en production avant validation séparée. Le flux
SasPay actuel confirme une réservation à partir du statut de session checkout;
il doit d’abord être aligné sur la vérification obligatoire
`GET /payments/{payment_id}/verify/` et son statut `SUCCESS`. Le mode sandbox
CinetPay n’est pas validé.

## Médias et confidentialité

Staging utilise le disque Render monté sous `/var/data`; seuls les fichiers de
profils, annonces et colocations sont servis publiquement. Les pièces de
vérification et documents professionnels restent accessibles par leurs vues
Django contrôlées. Les pièces jointes de messagerie et photos d’établissement
nécessitent une session autorisée. Aucun fichier local n’est copié vers Render.

En production, R2 s’active explicitement avec `R2_STORAGE_ENABLED=True` et
`DJANGO_ENV=production`. Créer un bucket privé et renseigner dans le gestionnaire
de secrets `R2_ENDPOINT_URL`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` et
`R2_BUCKET_NAME`. Ne pas activer l’accès public au bucket ni configurer un domaine
public. Les `ImageField.url` et `FileField.url` restent des URL Django : les
objets ne sont pas exposés par des URL R2 signées ou publiques. Les documents
d’identité sont servis uniquement par les vues Django autorisées.

En local, le stockage reste le système de fichiers du projet. Aucun transfert
automatique vers R2 n’est effectué.

## Vérification par SMS

En local, `SMS_BACKEND=console` est le comportement par défaut : le code est
simulé et visible dans le terminal Django ou dans l’encart de développement;
aucun SMS n’est envoyé. Pour recevoir un vrai SMS, définir dans `.env.local`
`SMS_BACKEND=zavudev` et `ZAVUDEV_API_KEY=<clé>` puis redémarrer Django. Ne
commettre ni partager cette clé. Le service confirme l’acceptation de l’envoi,
mais la livraison finale dépend ensuite de l’opérateur téléphonique.

## Création des accès administratifs

Après la première migration et depuis le Shell du service Render, créer le compte
réel du propriétaire avec `python manage.py createsuperuser`. Puis relever son
identifiant et lui attribuer explicitement le rôle finance :

```shell
python manage.py set_ivoire_finance_access grant \
  --target-user-id <ID_PROPRIETAIRE> \
  --actor-user-id <ID_SUPERUTILISATEUR> \
  --role owner \
  --reason "Propriétaire de la plateforme autorisé pour le staging Render"
```

Cette opération ne crée pas de compte fictif et ne modifie aucun mot de passe.
