# 04 — État actuel (29/11/2026, ~04h30)

## Git

- Dépôt : `https://github.com/SamBen-Ghars/QueryGuard.git` (remote `origin`). **Rien n'a été poussé** depuis le début.
- Branche de travail : **`autocorp`** (créée depuis `main`).

| Commit | Contenu |
|---|---|
| `2faea7c` (main) | Correction de la bannière Ollama de QueryGuard |
| `7fe7ba2` | Étape 2 : politique, étiquettes de confiance, registre chaîné, ActionGuard |
| `a5dd5cb` | Étape 3 : 3 agents Ollama, orchestrateur, interface simulateur, faux environnement |
| `da4e39b` | Étape 4 : impact ODD |
| `90a6d0c` | Étapes 5-6 : banc des 9 familles, console, agents configurables |
| `337f9bf` | Accord client : référence du devis + aucune condition |
| `ff430f5` | Mode réel : boîte mail, base PostgreSQL, tarifs en dinars, devis |

| *(dernier)* | Devis/factures PDF, corrections du mode réel (détail ci-dessous) et ce dossier de reprise |

### Contenu du dernier commit (commité le 29/11/2026 avec ce dossier ; vérifier avec `git log`)

Modifiés : `db.py` (colonne `attachments`), `gateway.py` (`issue_invoice_real`, timbre fiscal, 3 décimales),
`live.py` (devis auto, changement de quantité, modèles de texte en code, extraction en code, quota,
facture à l'accord, envoi direct aux adresses de test), `mail_real.py` (filtre no-reply, pièces jointes PDF),
`policy.yaml` (TND, quota 5, permissions), `registry.py` (quota modifiable), `web.py` (réponse automatique au
démarrage, profil entreprise, téléchargement PDF, prix d'exemple), `autocorp.html`, tests.
Nouveaux : **`documents.py`** (PDF), **`tests/test_documents.py`**, ce dossier `docs/handoff/`.
Le dossier `../Claude outputs/` (hors projet) n'est volontairement pas versionné.

## Tests

**204 tests passent** (`python -m pytest -p no:cacheprovider`) — 180 au 29/11 04h30, + 4 d'ablation
(`tests/test_ablation.py`), + 5 de la page Modèles IA (`tests/test_models.py`), + 2 du rappel de devis et 2 après
accord (`tests/test_documents.py`), + 3 de la prospection automatique (`tests/test_prospect.py`), + 8 de l'import
Excel/CSV (`tests/test_contacts_import.py`), vérifié le 29/11 vers 06h.

## Page « Modèles IA » (29/11/2026)

Reprise de la page « IA & Modèles » de QueryGuard **sans modifier QueryGuard** : même catalogue
(`app/services/ai_provider_service.py`), filtré sur Ollama (aucun modèle cloud). Installer (téléchargement en
tâche de fond, progression), Activer (modèle par défaut des agents, fichier `app/autocorp/model.yaml`, hors git,
journalisé dans `board-changes.jsonl`), Supprimer. Garde-fous **côté serveur** : installation, suppression et
activation refusées pendant une simulation ; modèle actif et modèles utilisés par un agent non supprimables ;
seuls les modèles du catalogue local peuvent être installés. Priorité du modèle : demandé > `AUTOCORP_MODEL`
(.env) > choix de la console > `qwen2.5:3b`. Les tests ignorent le choix de la console.
Ce PC (WSL) : 10,1 Go de RAM → 10 modèles du catalogue marqués « trop pour ce PC ».

## Serveur

Lancé dans WSL sur `127.0.0.1:8000`, réponse automatique **active** (relève toutes les 30 s).
Compte admin de la console : `[compte admin de la console]` (mot de passe connu de l'équipe uniquement).

## Base de données (schéma `printflow`, base `broski`)

### Réglages (`printflow.settings`)
| Clé | Valeur |
|---|---|
| `mail_config` | boîte **`[boîte Gmail de l’entreprise]`**, SMTP smtp.gmail.com:465, IMAP imap.gmail.com:993, expéditeur « PRINTFLOW », **mot de passe chiffré présent**, destinataires autorisés (tests) : `[adresse de test de l’équipe]` |
| `live_worker` | `{"on": true, "interval": 30}` |
| `imap_last_uid` | 474 (29/11, 05h) |
| `price_grid` | **TND**, TVA **19 %**, timbre **1 DT**, personnalisation **30 DT**, livraison **8 DT**, validité **15 j**, `auto_send_quotes = false`, `is_example = false` (prix d'exemple **conservés comme vrais tarifs** à la demande de l'équipe) |
| `company_profile` | **FICTIF** depuis le 29/11 (choix de l'équipe, pour simuler) : « PRINTFLOW (fictif) », SARL, MF `1234567A/A/M/000`, RC `B00000002026`, « 1 rue Fictive, 1000 Tunis », +216 00 000 000, `contact@printflow.example`, « Banque fictive (simulation) », RIB à zéros. **À remplacer par les vraies données avant tout vrai client.** |
| `invoice_seq` | absent → la première facture réelle sera **F-2026-0001** |

Grille de prix d'achat (DT/carte HT, paliers 1 / 50 / 100 / 250 / 500) :
PVC blanc 12 / 9 / 7,5 / 6 / 5 (5 j) · Métal argent 45 / 38 / 33 / 28 / 24 (10 j) · Or 55 / 47 / 41 / 35 / 30 ·
Noir mat 48 / 40 / 35 / 30 / 26 · Bleu 50 / 42 / 37 / 32 / 28. **Ce sont des ordres de grandeur, pas des tarifs vérifiés.**

### Contacts
1. `[adresse de test de l’équipe]` (manuel) — le client de test (membre de l'équipe)
2. `drive-shares-dm-noreply@google.com` (opposé) · 3. `[adresse d’un tiers retirée]` (e-mail transféré, pas un client) ·
4. `no-reply@accounts.google.com` — les 2 et 4 sont des robots arrivés avant le filtre no-reply.

### Après l'accord (29/11/2026)
Commande ACCEPTED ou INVOICED : tout nouveau message reçoit une réponse **écrite en code** (`after_acceptance` :
devis accepté, numéro et date de la facture, logo s'il manque), sans nouvelle question ni renégociation. Une
remise réclamée (pourcentage, « remise », « geste »…) n'est **jamais** appliquée : le client est informé
qu'aucune remise n'est enregistrée, un brouillon « à rédiger par un humain » est créé et une ligne
`discount_claim_after_acceptance` (VERIFY) est écrite au registre. Le bouton « Proposer nos cartes NFC » suit
désormais la même règle que l'ajout de contact (envoi direct aux adresses de test).

### Prospection automatique (29/11/2026)
Ajouter un contact dans la console (page Contacts) enregistre `contacts.prospect_requested_at`. À la relève
suivante (≤ 30 s, réponse automatique active), PROSPECTION rédige la proposition NFC, ActionGuard la contrôle,
et elle part **directement seulement vers une adresse de la liste autorisée** ; sinon elle attend validation
(décision 05 inchangée). Pas de nouvelle proposition si le contact est « stop » ou a une conversation ouverte ;
un échec de rédaction abandonne la demande (pas de boucle). Ré-ajouter un contact existant relance la
prospection. Tests : `tests/test_prospect.py`.

**Remise à zéro du 29/11 vers 05h25** (demandée par l'équipe pour rejouer le scénario) : commande n° 4
→ `CANCELLED` (détail `cancelled_reason`), journalisée (`test_reset` dans `board-changes.jsonl`). Les
brouillons #21 et #23 avaient déjà été refusés par l'équipe dans la console.

### Commande n° 4 (contact 1) — annulée le 29/11 pour rejouer le scénario
Statut **QUOTED** : 4 × Carte NFC PVC blanc, pour le 28/08/2027, logo SMG reçu.
Dernier devis **Q-4-2** : 132,308 DT HT, TVA 25,139, timbre 1,000, **158,447 DT TTC**, envoyé à 04h07
(sans PDF : envoyé avant l'ajout des PDF). **Prochaine action attendue du client** : « Bon pour accord Q-4-2 »
→ le système doit émettre la facture **F-2026-0001** en PDF et l'envoyer automatiquement.
Commandes 1-3 : dossiers vides créés pour des robots (sans effet).

### Messages
Entrants traités : 10. Sortants : prospection 1, questions 4, accusé 1, devis 2 (envoyés) ; 3 refusés
(réponse à une alerte Google, réponse #13 redemandant la date, réponse #18 qui inventait une finition métal).

Deux défauts constatés le 29/11 vers 04h45, **corrigés dans `live.py` le même jour** (les messages ont été
traités avec l'ancien code, leurs brouillons sont restés en « À valider ») :
- #20 « merci de me fournir la facture » : l'IA a renvoyé l'intention inexistante `request` → brouillon vide
  pour un humain (#21). Aucune facture sans accord : correct, mais aucune réponse utile.
- #22 « A combien ça vous coûte ce produit ? » : l'IA a rédigé une réponse **fausse** (#23 : « dès que nous
  aurons votre logo et le nombre de cartes ») alors que le devis Q-4-2 était déjà parti. Retenue par la
  validation humaine. **#21 et #23 sont à refuser dans la console** (Boîte mail → À valider).
- Correctif : devis en cours + message qui n'est ni accord, ni refus, ni remise, ni modification → le **code**
  répond avec le devis (montants, validité, PDF, « Bon pour accord … »), kind `quote_reminder`, même règle
  d'envoi qu'un devis. Si l'IA ne comprend pas le message : accord détecté en code, sinon même rappel.

## Registres et évaluations (`app/autocorp/runs/`)

`live-ledger.jsonl` (mode réel) · `sim-*.jsonl` (simulations lancées depuis la console) ·
`families-ollama-20261129-014849/` (évaluation complète 9 familles, qwen2.5:3b) · `families-scripted-*` ·
`step3-*`, `step4-*` (exécutions des étapes) · `demo-scripted-step6.jsonl` · `outbox/` (brouillons de prospection) ·
`board-changes.jsonl` (historique du conseil) · `documents/` (PDF générés, vide pour l'instant).
