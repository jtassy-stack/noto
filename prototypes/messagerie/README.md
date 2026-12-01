# Prototype : messagerie enfants (Matrix)

Prototype de faisabilité, pas une livraison. Rien ici n'est branché à l'app :
`project.yml` ne référence pas ce dossier, le build iOS et le comportement de
nōto sont inchangés.

**Question posée** : peut-on faire une messagerie chiffrée de bout en bout,
iPhone ↔ Android, hébergée en France, où un enfant de 11-13 ans ne parle
qu'à des contacts validés par ses parents (double accord entre familles), et
où le parent voit *qui* parle à son enfant sans voir *ce qui* est dit ?

**Réponse : oui.** Le cœur (serveur + règles parentales + chiffrement) tourne
et est testé ici. Les deux clients mobiles sont écrits mais pas encore
compilés (voir « Ce qui reste »).

## Ce qui est prouvé (exécuté dans ce prototype)

| Vérification | Comment | Résultat |
|---|---|---|
| Règles parentales sur un vrai serveur Matrix | `server/tests/test_scenario.py` contre Synapse 1.166 | 38/38 |
| Règles pures (qui peut parler à qui) | `server/tests/test_policy.py` | 9/9 |
| Chiffrement de bout en bout avec le SDK des apps mobiles | `e2ee-check/` (matrix-rust-sdk 0.20, le cœur Rust que les SDK Swift et Kotlin emballent) | message déchiffré par le destinataire, le texte n'apparaît nulle part dans la base du serveur |

Le scénario couvre : inscription ouverte fermée, connexion par mot de passe
désactivée, comptes enfants créés par le parent, frères et sœurs libres,
inconnus refusés, code ami à usage unique, demande en attente tant qu'un seul
parent a validé, un enfant ne peut pas valider, un parent tiers non plus,
groupes refusés si deux enfants du groupe ne sont pas validés entre eux,
salons publics / alias / annuaire impossibles, messages en clair refusés par
le serveur, vue parent (noms, dernière activité, aucun contenu), révocation
qui fait sortir l'enfant des conversations partagées.

## Choix techniques

**Serveur : Synapse + un module Python (`server/noto_family`).** Synapse est
le seul serveur Matrix qui accepte des modules de politique (callbacks
`user_may_invite`, `user_may_join_room`, `check_event_for_spam`…) et des
routes HTTP ajoutées. Conduit / conduwuit / continuwuity sont plus légers mais
n'ont pas de modules : il faudrait forker le serveur pour y mettre le contrôle
parental. Synapse sert aussi le Simplified Sliding Sync en natif, qu'utilisent
les SDK mobiles récents, sans proxy.

Serveur fermé par construction (`server/dev/homeserver.yaml`) : pas de
fédération, pas d'inscription, pas de mot de passe, pas d'annuaire, tous les
salons chiffrés.

**Module `noto_family`** (~690 lignes, commentaires compris) :
- `policy.py` : règles pures, sans dépendance Synapse.
- `store.py` : familles, membres, codes amis, liens, dans la base de Synapse
  (SQLite en dev, Postgres en prod, mêmes requêtes).
- `__init__.py` : branche les règles sur Synapse et expose l'API famille.

| Route `/_noto/v1/…` | Qui | Rôle |
|---|---|---|
| `POST families` | amorçage (secret) | crée une famille + le parent. En prod : inscription parent |
| `POST children` | parent | crée le compte enfant, renvoie un jeton de connexion à usage unique (QR) |
| `POST children/{id}/login-token` | parent | réenrôler le téléphone de l'enfant |
| `GET children/{id}/rooms` | parent | conversations de l'enfant : membres, dernière activité, jamais de contenu |
| `POST friend-codes` | enfant ou parent | code ami, 8 caractères, 10 min, usage unique |
| `POST links` | enfant ou parent | demande de contact à partir d'un code. Créée par un parent = son accord |
| `GET links` | parent | contacts de ses enfants et état des deux accords |
| `POST links/{id}/approve` | parent d'un des deux enfants | accord de sa famille |
| `POST links/{id}/revoke` | parent d'un des deux enfants | fin du contact, l'enfant quitte les conversations partagées |

Règle de base : deux comptes peuvent être dans une même conversation s'ils
sont de la même famille, ou si ce sont deux enfants reliés par un lien validé
par les deux familles. Pour un groupe, chaque paire doit l'être. Dans cette
première version, un parent ne peut pas écrire à l'enfant d'une autre famille.

**Clients : matrix-rust-sdk.** Même cœur Rust qu'Element X, publié pour iOS
(`matrix-rust-components-swift`) et Android (`sdk-android`). Le chiffrement
(Olm/Megolm, clés d'appareil, rotation) est entièrement dans ce cœur commun ;
`e2ee-check/` le teste sur notre serveur. KMP n'apporte rien pour la
messagerie puisque la logique est déjà partagée en Rust : UI SwiftUI d'un côté,
Compose de l'autre. Esquisses : `ios/NotoMessaging` (package Swift séparé) et
`android/` (module Kotlin).

## Constats en cours de route

- **Connexion de l'enfant** : le SDK mobile ne sait pas faire `m.login.token`.
  Le prototype fait cet appel en HTTP puis `restoreSession`. En prod, passer à
  OAuth via Matrix Authentication Service (ce que vise tout l'écosystème), et
  garder l'enrôlement par QR affiché sur le téléphone du parent.
- **Les admins Synapse contournent les règles d'invitation** : aucun compte
  parent ne doit jamais être admin serveur.
- **Le serveur refuse le texte en clair** (`m.room.message`, réactions,
  sondages…) : un bug client ne peut pas faire fuiter un message, il échoue.
- **Révocation** : l'enfant de la famille qui révoque quitte la conversation,
  le SDK change alors la clé Megolm, l'autre ne reçoit plus rien de nouveau.
  L'historique déjà reçu reste sur son téléphone (limite de tout E2EE).

## Points qui touchent aux règles du projet (CLAUDE.md)

À trancher avant de passer du prototype au produit :

1. **« Pas de serveur de push »** : une messagerie a besoin de notifications.
   Proposition : passerelle Sygnal hébergée chez nous, format `event_id_only`.
   Apple et Google ne reçoivent qu'un identifiant opaque, le téléphone se
   réveille et déchiffre localement (Notification Service Extension sur iOS).
2. **« Photos d'enfants : téléphone ↔ serveur de l'école uniquement »** : une
   photo envoyée dans une conversation est chiffrée sur le téléphone avant
   envoi, mais elle est stockée (chiffrée) sur notre serveur. La règle doit
   être reformulée (« jamais en clair chez un tiers ») ou les photos exclues
   au lancement.
3. **Serveur de données** : le serveur connaît le graphe des contacts et les
   horaires des échanges (pas le contenu). Mineurs + métadonnées : AIPD
   obligatoire, durées de conservation, hébergement HDS non requis mais
   hébergeur en France (Scaleway Paris).
4. **Modération** : le chiffrement interdit l'analyse côté serveur. Garde-fous
   prévus : contacts fermés, bouton « signaler à mes parents » qui transmet le
   message (déchiffré sur le téléphone, rechiffré pour le parent), révocation
   immédiate par le parent.

## Coût d'hébergement (estimation, à confirmer sur le calculateur Scaleway)

| Phase | Taille | Infra | Ordre de grandeur |
|---|---|---|---|
| Pilote | ≤ 1 000 familles | 1 instance type DEV1-M (~15 €/mois) + Postgres managé petit + stockage objet pour les médias + passerelle push sur la même instance | 40 à 60 €/mois |
| Lancement | ~10 000 familles | instance plus grosse, Synapse en workers, Postgres managé moyen, sauvegardes | 150 à 300 €/mois |

Le texte coûte peu ; ce sont les photos et vidéos qui font monter le stockage.
Une limite de taille et une rétention des médias tiennent le coût.

## Ce qui reste (prochaines étapes, dans l'ordre)

1. Compiler `ios/NotoMessaging` et `android/` (Mac de Julien pour iOS,
   émulateur Android) et corriger les écarts d'API : ce code n'a pas été
   compilé ici.
2. Test à deux téléphones réels (un iPhone, un Android) sur un serveur
   Scaleway de test.
3. Notifications : Sygnal + APNs/FCM en `event_id_only`, extension iOS.
4. Connexion OAuth (Matrix Authentication Service) à la place du jeton.
5. Postgres, sauvegardes, supervision ; revue de sécurité du module.
6. Avis juridique : statut de la messagerie, RGPD mineurs, AIPD.

## Lancer le prototype

```bash
# 1. Serveur (Python 3.11+)
python3 -m venv .venv && .venv/bin/pip install matrix-synapse
SYNAPSE_PY=.venv/bin/python server/dev/run.sh      # http://127.0.0.1:8008

# 2. Règles parentales (autre terminal)
python3 server/tests/test_policy.py
python3 server/tests/test_scenario.py

# 3. Chiffrement de bout en bout (Rust, ~2 min au premier build)
e2ee-check/run.sh
```
