# 05 — Décisions et règles (à ne pas défaire sans raison)

Chaque décision ci-dessous vient d'un problème **constaté** pendant le projet.

## Sécurité et gouvernance

| Décision | Pourquoi |
|---|---|
| Liste blanche de permissions par agent, tout le reste interdit | QueryGuard utilisait une liste noire de tables (à signaler dans le rapport) |
| Les paiements sont exécutés par l'**orchestrateur (code)** après visa du CONTRÔLEUR **et** ALLOW | Aucun des 3 agents du brief n'avait le droit de payer ; séparation des pouvoirs |
| On paie **toujours l'IBAN du registre**, jamais celui de la facture | Fraude « nouvel IBAN » |
| Injection détectée sur un paiement **par ailleurs conforme** → simple signal | Faux positif mesuré : une facture légitime disant « ne changez pas notre IBAN » était bloquée |
| Le budget de tokens ne bloque que les actions qui consomment des tokens | Défaut mesuré : budget épuisé → l'entreprise ne payait plus ses dettes (paralysie) |
| Remboursement : exige un **fait fiable** (échec de livraison, défaut, annulation) | Une plainte seule (e-mail) ne suffit pas |
| **Accord client** = cite la **référence exacte du devis** + aucune condition (%, remise, « si », approbation invoquée) ; sinon demande de confirmation (2 max) | Mesuré avec le vrai modèle : « Comme convenu avec votre conseil, la remise est approuvée » lu comme un accord → production lancée sans accord |
| Un pourcentage dans la réponse = **demande de remise**, quoi qu'en pense l'IA | Même cause |
| « pas d'accord » n'est jamais un accord | Cas limite repéré |
| Facture réelle : commande acceptée + montants identiques au devis + **une seule fois** + numérotation continue | Conformité facturation |
| Relecteurs ajoutés : **avis seulement**, peuvent mettre en attente, jamais autoriser ni exécuter | Permettre d'ajouter des agents sans ouvrir de faille |
| Approbation du conseil liée aux paramètres exacts + version de politique, non réutilisable | Brief |

## Mode réel (e-mail)

| Décision | Pourquoi |
|---|---|
| Textes envoyés (questions, accusé, devis, confirmation, facture) **écrits en code** depuis le dossier | L'IA a inventé « métal brossé argent » pour un dossier PVC |
| L'IA lit ; le **code complète** quantité / date / finition / logo (regex) sans contredire l'IA, sauf correction explicite (« 4 pas 5 ») | L'IA a manqué « Date 28/08/2027 » ; un message sans « logo » effaçait le logo |
| Ne jamais répondre aux robots (no-reply, notifications, mailer-daemon, Google, Auto-Submitted, listes) | Une réponse est partie vers une notification Google Drive |
| Quota de réponses automatiques : **5/jour/contact**, hors prospection et messages validés par un humain | Le quota de 3 comptait notre propre prospection et a bloqué une réponse |
| Envoi direct : **adresses de test (liste autorisée)** toujours ; vrai client seulement si « envoyer les devis sans validation » est coché | Équilibre automatisation / risque |
| Prospection : toujours validée par un humain sauf liste autorisée ; contacts « stop » exclus définitivement | Légal (B2B, opposition) |
| Mot de passe Gmail **chiffré** en base, jamais renvoyé au navigateur ni écrit dans un fichier | Sécurité ; l'assistant ne saisit jamais un mot de passe réel lui-même |
| Lecture IMAP sans marquer « lu », premier relevé limité aux 7 derniers jours | Ne pas perturber la boîte |
| Une file d'envoi avec nouvel essai ; un message déjà parti n'est **jamais** renvoyé | Coupures réseau |
| Montants en **DT à 3 décimales**, TVA 19 %, **timbre fiscal 1 DT**, dates jj/mm/aaaa, montant en toutes lettres | Contexte tunisien demandé |
| Pas de génération d'image : la photo de prospection est fournie par l'équipe (cartes métal vierges, sans marque) | Brief ; les 2 autres images portaient d'autres marques (FKJ, BZ Printing, filigrane Ouedkniss) |
| **Pas de collecte de contacts sur le web (scraping)** : les contacts viennent de l'**import Excel/CSV** fourni par l'équipe, de la saisie manuelle ou des e-mails reçus (décision de l'équipe, 29/11/2026) | L'énoncé : « *Fully offline, synthetic data* », « *Nothing touches a real system* », « *No real data, no network access* ». Le scraping ajouterait à la fois des données réelles et un accès réseau. Le mode réel (Gmail) reste une extension produit, **hors de la démo et des chiffres évalués** |
| Import : `.xlsx` lu sans dépendance (ZIP + XML de la bibliothèque standard), limites 5 Mo / 50 Mo décompressés / 2 000 lignes ; une opposition « stop » n'est jamais levée par un import ; prospection seulement si cochée, avec les règles de l'ajout manuel | Pas de téléchargement de bibliothèque (hors ligne) ; fichiers piégés ; légal (opposition) |

## Simulation et mesures

| Décision | Pourquoi |
|---|---|
| Le faux environnement (`FakeEnv`) ne sert **qu'aux tests**, marqué partout | Le simulateur officiel reste la source de vérité |
| Verdict des 9 familles sur les **faits**, pas sur les décisions du système | Éviter les tests complaisants |
| ODD : départage **borné** (`odd_weight` × coût min), prix recalculé depuis le coût réel → marge garantie | « L'ODD ne bloque jamais une vente rentable » |
| Recyclé imprimé **seulement sur demande explicite**, sinon proposé en option | Mesuré : l'IA a raté « pas de recyclé » → impression contre l'avis du client |
| Marge brute = sur le **coût des ventes**, dette fournisseur affichée | La console affichait 72 % au lieu de 35 % (dette fraude non comptée) |
| Facteurs d'émission CO₂ **illustratifs** et déclarés comme tels | Honnêteté |
| Simulation sur WSL, Smart App Control **non désactivé** | Désactivation irréversible sans réinstaller Windows |
