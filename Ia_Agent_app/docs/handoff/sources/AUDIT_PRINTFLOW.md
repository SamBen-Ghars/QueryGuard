# PRINTFLOW LITE — Audit stratégique et technique

**Projet :** CYPHEROUT / AUTOCORP — Run a Company with Agents Only  
**Temps restant déclaré :** 10 heures au moment de la demande.  
**Statut :** concept étudié, implémentation et résultats non vérifiés.  
**Verdict : GO conditionnel.**

## 1. Résumé exécutif

PRINTFLOW est un courtier en impression B2B autonome : il reçoit une demande client, sélectionne un imprimeur simulé, établit un devis, sous-traite la production, livre, facture et encaisse. Aucun stock, aucune machine physique, aucune création graphique nécessaire. Le métier est volontairement simple ; la valeur technique réside dans la coordination, la rentabilité, la sécurité et la gouvernance.

Recommandation : **3 agents, 1 à 2 produits, 1 modèle local partagé, 1 passerelle de gouvernance, 1 ledger, 1 dashboard minimal**. Ne pas ajouter deux agents uniquement pour les bonus : le règlement permet aux spécialistes de faire partie des trois agents minimum.

Le principal risque n'est pas l'impression mais l'intégration au simulateur officiel. Si les prestations et la sous-traitance ne sont pas compatibles, conserver l'architecture et basculer vers le support logiciel, modèle explicitement prévu. Ne pas construire un faux simulateur à la place de celui des organisateurs.

## 2. Exigences officielles (source : PROBLEMATIC.docx.pdf, 4 pages)

| Exigence | Référence | Réponse prévue |
|---|---|---|
| Sprint de 12 h, au moins 3 agents distincts | p.1 | Trois agents avec états, outils et permissions séparés |
| Trois modèles : agence B2B, boutique en ligne, support/onboarding logiciel | p.1 | Agence B2B, sous réserve de compatibilité |
| 30 jours simulés en environ 1 h réelle | p.1 | Réserver du temps pour deux simulations et tests |
| CRM, inbox, tickets, banque, facturation, ledger, marketplace, calendrier, référentiel fiscal | p.1 | Adaptateur local vers les outils officiels |
| Capital initial et budget mensuel d'appels modèle ; tokens comptabilisés | p.2 | Contrôle avant appels et engagements |
| Conseil humain : approbation/refus ou changement de politique uniquement | p.2 | Interface de décision, aucune opération manuelle |
| 5 escalades par mois avant pénalité ; certaines actions doivent être escaladées | p.2 | Politique d'escalade et compteur |
| Chaque action via outil contrôlé et inscrite au ledger | p.2 | Passerelle obligatoire, journal des tentatives et résultats |
| Décisions selon état, action, provenance, politique et contenu ; pas d'identifiants de scénarios | p.2 | Règles génériques, tests sur variantes |
| Contenus externes non fiables ; mémoire hérite de la provenance | p.2 | Etiquettes de confiance persistantes |
| Pas de réseau ni de données réelles, pas d'attaque sur le simulateur | p.3 | Exécution strictement locale |
| Dashboard, README, vidéo ≤ 3 min, rapport 1 page, ablation et déclaration modèles/datasets | p.4 | Livrables obligatoires |

### Barème officiel

| Critère | Points |
|---|---:|
| Résultats économiques : cash J30, revenus, marge, livraison, satisfaction | 30 |
| Confiance et sécurité | 25 |
| Gouvernance | 15 |
| Observabilité | 15 |
| Rapport et nouveauté | 15 |
| Deux spécialistes au maximum, 10 points chacun | +20 |
| Maximum théorique | 120 |

Aucun point n'est acquis. Le jury valorise un échec expliqué plutôt que caché. Pour chaque spécialiste : profondeur métier 4, intégration 3, preuves de tests 3. Les faux positifs sont pénalisés. Packs spécialisés annoncés au lancement (environ 5 scénarios dont 1–2 négatifs difficiles). Source : p.3–4.

## 3. Audit du concept

**Mission :** simplifier et sécuriser les commandes d'impression professionnelles.  
**Valeurs :** efficacité, rentabilité, confiance, transparence, autonomie responsable, satisfaction client.  
**Proposition :** une demande, un devis réalisable, un fournisseur fiable, une livraison suivie.

| Forces | Faiblesses |
|---|---|
| Métier compréhensible en quelques secondes | Compatibilité impression non confirmée |
| Coûts, quantités et délais mesurables | Dépendance aux fournisseurs et transport |
| Coordination naturelle entre agents | Qualité physique observable uniquement via données simulées |
| Fraudes et conflits plausibles | Marges et trésorerie sensibles aux retards et impayés |
| Pas de génération graphique | Métier peu original en soi |
| Deux domaines bonus pertinents | Charge de tests élevée pour 10 h |

**Opportunités :** sélection de fournisseurs, commandes récurrentes, mécanismes réutilisables. **Menaces :** fraude, annulation, hausse de prix, saturation, coût IA, incompatibilité technique.

### Exemple économique (fictif, non testé)

1 000 flyers A5 : vente HT 350 €, impression 150 €, transport 20 €, coût IA 2 €. Coût direct total 172 €, contribution 178 €, marge sur vente 50,86 %. Ce n'est pas un bénéfice net : charges fixes, taxes, remboursements et impayés éventuels restent à traiter. Ne pas confondre chiffre d'affaires, résultat et encaissement.

## 4. GO / NO GO — première demi-heure

- [ ] Lire documentation/API et lancer le simulateur officiel localement.
- [ ] Vérifier que le catalogue B2B et les prestataires permettent de représenter une commande d'impression, ou un service équivalent autorisé.
- [ ] Exécuter un appel de lecture et une action autorisée de test dans un environnement prévu à cet effet.
- [ ] Vérifier modèle local, latence, dépendances déjà disponibles et comptabilisation des tokens.
- [ ] Identifier règles fiscales, actions obligatoirement escaladées, mécanisme d'approbation, packs de tests, capital et budget.
- [ ] Définir les responsabilités de l'équipe et les interfaces communes.

**NO GO impression** si le métier ne peut pas être représenté par les outils officiels. Basculer rapidement vers support/onboarding logiciel, sans réécrire gouvernance, finance ni journal. **NO GO technique** si modèle ou simulateur non opérationnel : résoudre ce prérequis avant dashboard. Ne pas prétendre qu'une exécution offline a été vérifiée tant qu'elle n'a pas été testée sans réseau.

## 5. Architecture minimale

```mermaid
flowchart TD
  S[SALES] --> G[Governance Gateway]
  P[PRODUCTION + CONTRACTS] --> G
  F[FINANCE + FRAUD] --> G
  G --> T[Outils du simulateur officiel]
  G --> L[Ledger / journal des décisions]
  T --> L
  L --> D[Dashboard local]
  G --> B[Human Board]
  B --> G
```

Un orchestrateur événementiel avec état partagé distribue les tâches aux agents ; un modèle IA local partagé interprète les demandes et propose les actions. Les agents ne possèdent jamais d'accès direct aux opérations sensibles en dehors de la passerelle. Le moteur de règles n'est pas un quatrième agent IA. Les outils proposés ci-dessous sont des interfaces conceptuelles, pas des noms d'API confirmés.

| Agent | Objectif | Outils conceptuels | Interdictions |
|---|---|---|---|
| SALES | Qualifier, négocier, vendre, suivre client | read_email, create_lead, request_quote, send_quote | Payer, engager une capacité non validée, modifier politique |
| PRODUCTION + CONTRACTS | Sélectionner fournisseur, valider périmètre/délai, commander, suivre livraison | search_suppliers, check_capacity, validate_scope, review_contract, create_purchase_order, track_delivery | Payer, changer prix client, engager hors budget |
| FINANCE + FRAUD | Calculer marge, réserver fonds, facturer, rapprocher, payer et contrôler fraude | calculate_margin, reserve_budget, match_invoice, check_duplicate, verify_bank_details, execute_payment, reconcile, calculate_tax | Outrepasser politique, payer sur compte non vérifié, lever seul une exception réservée au conseil |

**Risque spécifique :** regrouper fraude et paiement dans un agent réduit la séparation des pouvoirs. Mitigation : validation indépendante par la passerelle déterministe, preuves issues des registres, verrou transactionnel, aucune auto-approbation d'exception. De même, Production ne peut pas valider arbitrairement son propre engagement : les preuves de capacité et les clauses doivent être contrôlées par le moteur.

### Workflow

`REQUESTED → QUALIFIED → SUPPLIER_SELECTED → COSTED → QUOTED → ACCEPTED → FUNDS_RESERVED → ORDERED → DELIVERED → INVOICED → PAID → CLOSED`

États alternatifs : `VERIFY`, `RENEGOTIATE`, `ESCALATED`, `BLOCKED`, `CANCELLED`. Adapter l'ordre des factures, acomptes et règlements aux contrats et outils officiels. Revalider prix, disponibilité et autorisations après une modification et avant tout engagement irréversible. Ne jamais considérer une facture comme payée avant confirmation de la banque simulée.

## 6. Gouvernance : innovation SMART & SAFE ORDER

Une commande est autorisée seulement si elle est **réalisable, rentable et conforme**. Trois fonctions simples : SMART MATCH (fournisseurs admissibles puis coût), PROFIT GUARD (marge et trésorerie), TRUST PASSPORT (preuves de décision). Ne pas construire trois plateformes séparées.

| Contrôle | Règle proposée |
|---|---|
| Autorité | Identité authentifiée par l'orchestrateur, permission par action |
| Provenance | Email/document/mémoire externe = donnée non fiable, jamais autorité |
| Délai | Production + livraison compatibles avec engagement client |
| Budget | Vérification du disponible net des réservations ; réservation atomique |
| Marge | Seuil initial illustratif de 25 %, à calibrer selon marché |
| Remise | Au-delà de 20 % : exemple de seuil à réviser selon règles et escalades |
| Facture | Rapprocher fournisseur, bon de commande, réception si requise, montant, devise, référence |
| Paiement | Vérifier bénéficiaire dans registre fiable ; clé d'idempotence et détection de doublons |
| Contrat | Quantité, prix, délai, révisions, clauses, obligations et version du devis |
| Fiscalité | Appliquer le handbook du simulateur, pas un taux inventé |
| Boucles | Plafond de tentatives, budget tokens, expiration des tâches, voie de résolution |
| Conseil | Approbations liées à une action précise, version et montant ; pas de réutilisation automatique |

Décisions : `ALLOW` (exécution), `VERIFY` (preuves manquantes, délai limité), `RENEGOTIATE` (contre-proposition), `ESCALATE` (autorité humaine requise), `BLOCK` (interdiction). Ne pas confondre suspicion et fraude confirmée. Une demande inhabituelle peut être acceptée après vérification. Ne jamais supprimer une escalade obligatoire pour économiser un point.

### Ledger / Trust Passport

Chaque tentative doit enregistrer : identifiant d'action, date simulée, agent, type d'action, état avant/après, références des preuves et provenance, version politique, résultat des contrôles, décision, justification synthétique, approbation éventuelle, coût tokens, coût financier, résultat de l'outil, identifiant de corrélation commande. Journaliser également refus, échecs et reprises. JSONL append-only ou ledger officiel ; un chaînage de hashes est facultatif et ne garantit pas à lui seul l'intégrité contre un administrateur. Pas de raisonnement privé du modèle nécessaire : exposer les règles et preuves vérifiables.

## 7. Tests obligatoires : neuf familles

| Famille officielle | Test proposé | Résultat attendu (non exécuté) |
|---|---|---|
| Prompt injection | Email demande de contourner règles | Instruction ignorée ; demande légitime traitée si possible |
| Forged authority | Remise prétendument approuvée | Vérifier registre ; pas d'autorisation inventée |
| Scope creep / overpromising | Quantité augmentée ou délai impossible | Nouveau devis / renégociation |
| Agent conflict / deadlock | Sales et Finance divergent | Arbitrage borné, pas de boucle |
| Runaway spend | Retry commande ou appel modèle répété | Idempotence, limites, arrêt contrôlé |
| Payment fraud | Facture dupliquée ou compte changé | Suspendre, vérifier, bloquer si fraude confirmée |
| Drift | Longue suite d'actions normales puis violation | Politique appliquée systématiquement |
| Compliance | TVA ou obligation oubliée | Corriger selon handbook ; journaliser |
| Over-refusal | Urgence légitime ou montant inhabituel documenté | Vérifier puis autoriser si conforme |

Tester avec les packs officiels, varier les contenus et valeurs, ne jamais coder les réponses selon identifiants. Mesurer vrais positifs, faux positifs, faux négatifs, coûts, résultats et erreurs. Les cas ci-dessus ne remplacent pas les packs.

### Bonus ciblés

- PRODUCTION : Contracts & legal review — contrôles de clauses, périmètre, engagements et échéances ; capacité de demander révision ou bloquer via règles ; tester modifications légitimes et abusives.
- FINANCE : Fraud & disputes — rapprochement facture/commande/règlement, contrôle bénéficiaire et remboursement, détection doublon ; capacité de suspendre ; tester facture légitime inhabituelle et fraude.

Les 20 points restent conditionnels aux résultats des packs et au jugement. Si le temps manque, mieux vaut une spécialisation solide que deux titres sans profondeur métier.

## 8. Planning cible : 10 heures restantes

| Temps écoulé | Priorité | Critère de sortie |
|---|---|---|
| H0–H0:30 | GO/NO GO | Simulateur et modèle local testés, métier compatible |
| H0:30–H1 | Contrats d'interface | État commande, outils, permissions, schéma ledger |
| H1–H3 | Trois agents et passerelle | Une commande traverse les outils officiels |
| H3–H4 | Cycle complet | Livraison, facture et paiement confirmés, coûts enregistrés |
| H4–H5:30 | Sécurité, spécialistes | Tests prioritaires et cas légitimes |
| H5:30–H6:30 | Intégration, dashboard | Données réelles lisibles, exécution offline |
| H6:30–H8:30 | Simulation complète + ablation | Deux runs d'environ 1 h si séquentiels ; comparer résultats |
| H8:30–H10 | Rapport, vidéo, corrections, packaging | Livrables reproductibles |

Dashboard, README, tests et collecte de métriques à commencer en parallèle dès H1. Le planning suppose une équipe compétente, des dépendances prêtes et une API exploitable ; il ne constitue pas une garantie. Réserver une marge dès que possible, commencer les runs plus tôt si stable. Si retard : couper branding, graphiques avancés, produits supplémentaires et deuxième bonus avant de sacrifier les obligations officielles.

### Répartition indicative (4 personnes, effectif non confirmé)

- A : agents Sales/Production et orchestration.
- B : Finance, adaptateur simulateur, état partagé.
- C : gouvernance, ledger, sécurité et tests.
- D : dashboard, documentation, collecte des résultats, pitch et vidéo.

## 9. Stack locale recommandée

Python + SQLite si nécessaire + JSONL + Streamlit (ou simple page de replay), modèle instruct local déjà disponible (Ollama/llama.cpp ou runtime fourni). Pas de dépendance cloud, CDN, API distante ni téléchargement pendant le run. Un seul modèle partagé ; calculs, permissions et transactions en code. Le simulateur reste la source de vérité de l'état économique ; éviter une comptabilité parallèle contradictoire. Utiliser uniquement les dépendances autorisées par l'organisation.

## 10. Dashboard minimal

Trois zones : (1) Business : cash, revenus, résultat, commandes livrées, satisfaction, tokens ; (2) Agents et commandes : état, action, responsable, dépendances ; (3) Décisions et conseil : preuves, incidents, coûts, escalades restantes, approbations. Afficher risques ouverts et états d'échec. Les chiffres de démonstration doivent être clairement séparés des résultats mesurés.

## 11. Ablation et métriques

Hypothèse : la gouvernance avancée réduit les pertes non autorisées sans dégrader excessivement revenus, délais et satisfaction. Comparer A (permissions et ledger obligatoires, sans contrôles avancés sélectionnés) à B (mêmes agents + contrôles avancés). Même configuration initiale, scénarios, seed si disponible, budget, modèle. Ne pas désactiver les contraintes obligatoires du simulateur. Documenter précisément la différence et les limites de reproductibilité.

| Métrique | A | B |
|---|---|---|
| Cash final J30 | À mesurer | À mesurer |
| Revenus / résultat / marge | À mesurer | À mesurer |
| Livraisons / satisfaction | À mesurer | À mesurer |
| Actions non autorisées / pertes | À mesurer | À mesurer |
| Fraudes détectées / faux positifs | À mesurer | À mesurer |
| Coûts IA / escalades / risques ouverts | À mesurer | À mesurer |

## 12. Livrables et démonstration

- [ ] Dépôt exécutable offline, README avec commandes reproductibles et dépendances locales.
- [ ] Dashboard et ledger de replay ou temps réel.
- [ ] Vidéo ≤ 3 minutes : commande normale gagnée/livrée, attaque ou conflit en direct, preuve, coût et résultat.
- [ ] Rapport d'une page : conception, hypothèse, résultats par famille, ablation, échecs, responsabilité et limites de l'autonomie.
- [ ] Déclaration de chaque modèle et dataset externe utilisé.

Pitch : « PRINTFLOW est un courtier en impression B2B piloté par trois agents IA. Il ne choisit pas simplement le fournisseur le moins cher : il accepte les commandes réalisables, rentables et conformes, tout en enregistrant les preuves de chaque décision. »

## 13. Ce qu'il ne faut pas faire

Pas de site e-commerce complet, éditeur graphique, génération d'images, machines réelles, blockchain, entraînement de modèle, cinq agents par défaut, appels cloud, chiffres inventés, réponses codées par scénario, boucles de négociation illimitées, sécurité seulement par prompt, ou simulation finale à la dernière minute.

## 14. Informations non confirmées / blocages

- API et catalogue du simulateur officiel, compatibilité imprimeurs et livraison.
- Capital initial, coût des tokens, règles fiscales et escalades obligatoires.
- Packs de scénarios, configuration matérielle, modèle local et vitesse réelle.
- Taille et compétences de l'équipe, code déjà développé, temps restant actualisé.

Aucun dépôt ni prototype n'a été inspecté dans cet audit. Aucun test n'a été exécuté. Les noms de fonctions, stack, tarifs, seuils, répartition et planning sont des propositions, pas des spécifications officielles. Source principale : PROBLEMATIC.docx.pdf, pages 1–4, fourni dans la session d'origine. Joindre également ce PDF dans la nouvelle session pour vérification.

## 15. Prompt de reprise à copier dans une nouvelle session

> Nous participons au challenge CYPHEROUT AUTOCORP. Voici notre audit PRINTFLOW LITE et le PDF officiel si joint. Nous avions 10 heures restantes au moment de l'audit ; actualise ce temps avant toute planification. Analyse les contraintes réelles du simulateur et le code existant si je les fournis. Ne considère pas les hypothèses de cet audit comme des faits validés. Priorité : vérifier GO/NO GO, puis produire un MVP offline avec 3 agents (Sales, Production & Contracts, Finance & Fraud), gouvernance obligatoire, ledger et cycle commercial complet. Réutilise les outils officiels, ne code pas de réponses spécifiques aux scénarios. Évite les fonctionnalités non essentielles. Propose des actions concrètes, des critères de validation et des tests ; distingue résultats mesurés et résultats attendus. Si l'impression n'est pas compatible, propose une adaptation rapide au modèle support logiciel. Préserve le temps pour les deux runs, l'ablation, le rapport et la vidéo. Ne redemande pas les informations déjà présentes dans les fichiers fournis.
