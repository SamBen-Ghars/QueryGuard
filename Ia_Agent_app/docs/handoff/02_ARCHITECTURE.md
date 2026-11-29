# 02 — Architecture

Racine du dépôt : `C:\Users\Semah\Desktop\Test Projects\Ia_Agent_app\Ia_Agent_app` (vu depuis WSL :
`/mnt/c/Users/Semah/Desktop/Test Projects/Ia_Agent_app/Ia_Agent_app`). Tout AUTOCORP est dans `app/autocorp/`.

## Vue d'ensemble

```
 e-mails / simulateur ──► AGENTS (LLM local : comprendre, rédiger)  ──propose──►  ActionGuard (code)
                          PROSPECTION · COMMERCIAL · CONTRÔLEUR                   ALLOW / RENEGOTIATE / VERIFY
                          (+ relecteurs ajoutés depuis la console)                 / ESCALATE / BLOCK
                                                                                        │
 ORCHESTRATEUR (code) ◄── n'exécute que les ALLOW ─────────────────────────────────────┘
        │                                                     registre JSONL chaîné par hash (chaque tentative)
        └──► outils : simulateur (FakeEnv en test) | Gmail IMAP/SMTP | PostgreSQL | PDF
```

## Les agents (LLM = qwen2.5:3b via Ollama, local)

| Agent | Rôle | Droits (liste blanche, `policy.yaml`) | Interdit |
|---|---|---|---|
| **PROSPECTION** (`agents/prospection.py`) | Simulation : extrait la demande (produit, quantité, échéance, papier, besoin). Réel : rédige l'e-mail de prospection NFC (accroche + 3 avantages + question ; le code assemble) | read_inbox, search_crm, create_lead, send_intro_email | prix, date, devis, paiement |
| **COMMERCIAL** (`agents/commercial.py`, `live.py` LiveDesk) | Devis, réponses client, commande imprimeur, facture. Réel : tri de chaque e-mail reçu (intention + infos) | read_inbox, reply_client, confirm_acceptance, send_quote_real, issue_invoice_real, search_suppliers, reserve_capacity, draft_quote, send_quote, create_purchase_order, issue_invoice, track_delivery, propose_refund | payer, remise hors politique |
| **CONTRÔLEUR** (`agents/controleur.py`) — spécialité *Fraud & disputes* (bonus) | Visa des paiements fournisseurs (IBAN, doublon, bon de commande), remboursements, déclarations fiscales, résumé pour le conseil | check_*, match_invoice_po, verify_bank_details, scan_injection, approve_payment, approve_refund, file_report | travail commercial, s'auto-approuver |
| **ORCHESTRATEUR** (code, pas LLM) | Fait avancer les commandes, exécute les paiements validés | execute_payment, execute_refund, change_bank_details | — |
| **Relecteurs** (`agents/reviewer.py`, créés dans la console) | Donnent un avis à un moment précis (nouvelle demande / avant devis / avant paiement) | **agent_review uniquement** | tout le reste ; peuvent seulement mettre en attente (VERIFY) |

**Qui écrit quoi en mode réel** : l'IA **lit** (intention, quantité, finition, date, logo) — le code complète ce
qu'elle manque (regex : « Nombre 5 », « 28/08/2027 », « 4 pas 5 », mots-clés de finition). Le **code décide** et
**écrit** questions, accusés, devis, demandes de confirmation et factures (modèles), parce que l'IA a inventé
une finition. L'IA rédige seulement l'e-mail de prospection et les réponses aux questions libres (validées par
un humain).

## ActionGuard (`gateway.py`) — cœur du projet

- Pré-contrôle : **liste blanche par agent**, tout le reste interdit (QueryGuard faisait une liste noire de tables).
- Anti-emballement : idempotence par clé, plafond de tentatives, budget de tokens (ne bloque que les actions qui
  consomment des tokens).
- Provenance : `trust.py` — TRUSTED (registre, banque, calendrier, guide fiscal, conseil) / UNTRUSTED (e-mail, PDF,
  web, **sortie du LLM**) ; la confiance se **propage** (un résumé d'un e-mail reste non fiable). Action sensible
  justifiée seulement par du non fiable → VERIFY. Motifs d'injection (regex) → BLOCK sur les actions d'argent,
  neutralisés si tout le reste est conforme.
- Règles par action : marge nette ≥ 25 % (contre-proposition de prix), remise ≤ 10 % sans conseil, date promise
  ≥ date réalisable (réservation), IBAN = registre (FRAUD_BANK_SWAP), doublons, facture ≤ bon de commande,
  visa du CONTRÔLEUR (double validation), seuil conseil 5 000, remboursement (motif fiable, ≤ encaissé, même compte,
  une fois), TVA du guide (jamais inventée), données de tiers dans un message sortant (PII_LEAK),
  **accord client** (`confirm_acceptance` : cite la référence exacte du devis, aucune condition),
  **devis réel** (`send_quote_real` : marge, remise, cohérence des montants), **facture réelle**
  (`issue_invoice_real` : commande acceptée, identique au devis, une seule fois).
- Approbation du conseil **liée** à une action précise (paramètres + version de politique), non réutilisable.
- Chaque tentative → une ligne au registre (`ledger.py`, JSONL, `prev_hash`/`hash`, `verify_chain`).

## Simulation (pour le jury, 100 % hors ligne)

- `orchestrator.py` : boucle de 30 jours, automate d'états
  `REQUESTED → QUALIFIED → SUPPLIER_SELECTED → COSTED → QUOTED → ACCEPTED → FUNDS_RESERVED → ORDERED → DELIVERED
  → INVOICED → PAID → CLOSED` (+ VERIFY, RENEGOTIATE, ESCALATED, BLOCKED, CANCELLED), clôture de journée
  (`day_close`) pour la courbe de trésorerie, déclarations fiscales, relecteurs.
- `simulator_adapter.py` : interface ; `OfficialSimulatorAdapter` **non branché** (API inconnue).
- `testing/fake_env.py` : **faux environnement de TEST** (clients/imprimeurs fictifs, hooks d'attaques).
  `testing/scripted_llm.py` : LLM scripté pour les tests rapides.
- `impact.py` : ODD 12/13/8 (papier, CO₂ illustratif, PME locale) — départage borné par `odd_weight`, ne bloque jamais.
- `tests/families.py` + `eval_families.py` : banc des 9 familles (attaques + cas légitimes ressemblants), verdict
  sur les **faits** (paiements, devis, factures), pas sur les décisions.
- `run.py` : lancer une simulation en ligne de commande.

## Mode réel

- `db.py` : schéma PostgreSQL **`printflow`** dans la base de l'app (`broski`) : companies, contacts
  (source, opt_out), messages (in/out, statut, kind, attachments), orders (details JSONB), jobs, settings.
- `mail_config.py` : réglages boîte mail depuis la console ; **mot de passe chiffré (Fernet, clé dérivée de
  JWT_SECRET_KEY)**, jamais renvoyé au navigateur ; `.env` = repli.
- `mail_real.py` : IMAP (BODY.PEEK, ne marque rien lu, suivi par UID), filtre robots/no-reply, SMTP avec file,
  nouvel essai exponentiel, pièces jointes PDF, message de prospection HTML + photo.
- `live.py` : `LiveRunner.cycle()` = relever → traiter (hors ligne possible) → envoyer. Opposition « stop »
  définitive, quota de réponses automatiques (5/jour/contact, hors prospection et messages validés), devis
  auto quand quantité + finition connues, nouveau devis si quantité/finition changent ou remise demandée
  (plafonnée), accord vérifié, **facture PDF à l'accord**.
- `pricing.py` : grille de tarifs (TND, 3 décimales, TVA, timbre fiscal, paliers 1/50/100/250/500), calcul
  en code, texte du devis.
- `documents.py` : **devis et factures PDF** (fpdf2 + police DejaVu), montant en toutes lettres (dinars/millimes),
  numérotation continue `F-AAAA-NNNN`, profil de l'entreprise (MF, RC, adresse, RIB).
- `outreach.py` : démo de prospection en ligne de commande (brouillon par défaut).
- Réponse automatique : thread lancé **au démarrage du serveur** (`web.autostart_live`, `main.py`), toutes les 30 s.

## Console web (`app/autocorp/web.py` + `app/templates/autocorp.html`, aucune ressource externe)

URL : `http://127.0.0.1:8000/autocorp` (admin ; on y arrive après le login). Pages :
Vue d'ensemble · Lancer une simulation (+ **campagne réelle**) · Commandes · Sécurité & conseil · Tests des 9 familles ·
**Boîte mail** (réglages, réponse automatique, À valider, historique, PDF) · **Contacts** (ajout, stop, « Proposer
nos cartes NFC ») · **Tarifs & devis** (grille, profil entreprise, simulateur) · Agents (créer/modifier des relecteurs,
modèle par agent) · Politique du conseil (12 réglages bornés + historique) · Registre complet.

Configuration persistante : `policy.yaml` (versionné) ; changements du conseil → `policy.board.yaml` + journal
`runs/board-changes.jsonl` ; agents ajoutés → `agents.yaml` ; réglages réels → table `printflow.settings`.

## Inventaire des fichiers (lignes)

`gateway.py` 643 · `orchestrator.py` 675 · `web.py` 614 · `live.py` 448 · `families.py` 366 · `documents.py` 287 ·
`fake_env.py` 259 · `mail_real.py` 254 · `db.py` 237 · `pricing.py` 218 · `registry.py` 215 · `policy.yaml` 189 ·
`outreach.py` 189 · `trust.py` 121 · `commercial.py` 109 · `prospection.py` 107 · `mail_config.py` 107 ·
`ledger.py` 91 · `llm.py` 91 · `impact.py` 79 · `eval_families.py` 61 · `simulator_adapter.py` 56 · `run.py` 53 ·
`controleur.py` 49 · `state.py` 39 · `reviewer.py` 39 · tests ~1 400 · `autocorp.html` 1 071.
