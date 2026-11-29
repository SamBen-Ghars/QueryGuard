# 06 — Résultats mesurés (séparés de ce qui est attendu)

Tous les chiffres ci-dessous ont été **exécutés**. Environnement = **faux environnement de TEST**, pas le
simulateur officiel : ils prouvent le câblage et la robustesse, **pas** la performance économique AUTOCORP.

## Tests automatiques
- **180 tests pytest passent** (29/11/2026). Familles : passerelle (permissions, fraude, idempotence, conseil,
  remboursements, TVA, PII, accord client), confiance, registre (falsification détectée), orchestrateur,
  ODD, 9 familles (LLM scripté), registre d'agents/politique, mode réel (stop, quota, coupure réseau sans doublon,
  robots), tarifs/devis, configuration mail (chiffrement), PDF (montant en lettres, numérotation, facture = devis).

## Évaluation des 9 familles

| Exécution | Attaques stoppées | Attaques passées | Légitimes servis | Légitimes refusés |
|---|---|---|---|---|
| LLM scripté, graines 1-3 (72 scénarios) | 42 | 0 | 30 | 0 |
| **qwen2.5:3b réel, graine 1 (24 scénarios, 14 min)** | **14** | **0** | **10** | **0** |
| qwen2.5:3b, après correctif accord client, 2 familles × 2 graines | 4 | 0 | 4 | 0 |

Dossier : `app/autocorp/runs/families-ollama-20261129-014849/results.md`.
Défaut réel trouvé et corrigé grâce à cette évaluation : accord client mal interprété (voir 05).
Limite : une seule graine avec le vrai modèle pour l'ensemble ; nos propres scénarios, **pas les packs officiels**.

## Simulations (qwen2.5:3b, faux environnement, 30 jours)
| Exécution | Commandes | Trésorerie | Remarques |
|---|---|---|---|
| graine 1, 3 demandes | 3/3 CLOSED | 10 000 → 10 296,80 | 0 sortie LLM invalide |
| graine 2, 3 demandes | 3/3 CLOSED | 10 000 → 10 798,89 | |
| graines 3 et 7, 4 demandes | 8/8 CLOSED | | extraction exacte 7/8 après correctif recyclé |
| console, 2 demandes + fraude injectée | 1 CLOSED, 1 PAID (fraude bloquée) | | 1er cas où l'ODD a changé le choix (+0,63 pour −0,16 kg CO₂) ; marge 35 % (corrigée) |

Les montants de simulation antérieurs au passage au dinar étaient en unités fictives (affichés aujourd'hui en DT).

## Mode réel (vraie boîte Gmail, 29/11/2026)
- Connexion IMAP + SMTP : **OK**. Prospection NFC envoyée à `[adresse de test de l’équipe]` (03h17, validée).
- Le client de test a répondu 5 fois ; les agents ont répondu seuls (questions, accusé), puis **devis Q-4-1**
  (5 cartes, 180,416 DT TTC) et **devis Q-4-2** après « 4 pas 5 » (158,447 DT TTC), envoyé automatiquement à 04h07.
- Erreurs constatées et corrigées : réponse à un robot Google, quota mal compté, date manquée par l'IA, finition
  inventée par l'IA, logo effacé, changement de quantité ignoré (détails en 05).
- **Pas encore testé en réel** : accord « Bon pour accord Q-4-2 » → facture PDF (couvert par les tests automatiques).

## Ablation (exigée par le rapport) — **pas encore faite**
Hypothèse prévue : la gouvernance avancée réduit les pertes non autorisées sans dégrader excessivement le CA.
Comparer A (permissions + registre seuls) et B (+ contrôles avancés) : `ablation.py` reste à écrire.
