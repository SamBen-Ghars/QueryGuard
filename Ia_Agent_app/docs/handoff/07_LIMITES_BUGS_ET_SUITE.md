# 07 — Limites connues, dettes et suite

## Limites et risques connus (honnêtes)

1. **Simulateur officiel non branché** : `OfficialSimulatorAdapter` lève une erreur. Toute la simulation tourne
   sur le faux environnement. C'est **le plus gros risque** pour le jour J (étape 7 du plan).
2. Guide fiscal / escalades obligatoires du simulateur inconnus : `tax.vat_rates` et `must_escalate` vides dans
   `policy.yaml` pour la simulation (le faux environnement fournit un taux **fictif** 20 %).
3. Détection d'injection par **expressions régulières** : une paraphrase ou une autre langue peut passer ;
   compensé par les règles de fond (IBAN du registre, montants, visa).
4. Le chaînage par hash détecte une modification de ligne, pas la réécriture complète du fichier.
5. **CONTRÔLEUR absent du mode réel** (pas de paiement fournisseur réel).
6. Mode réel : pas de lecture des **pièces jointes** (le logo est « reçu » si le texte en parle) ; pas de suivi
   de paiement client réel (pas de banque branchée) ; pas d'acompte (30 % dans la politique, non implémenté) ;
   commande fournisseur / livraison réelles non gérées (humain).
7. Le client est reconnu par **adresse**, pas par fil de discussion (deux demandes = même dossier).
7 bis. Les dates **relatives** (« après demain », « dans 2 semaines ») ne sont pas converties : seules les dates
   écrites (28/08/2027, 15 décembre 2026) sont lues en code. Constaté en réel le 29/11.
8. Quota anti-boucle en mémoire de la base, pas d'IMAP IDLE (relève toutes les 30 s).
9. Prix NFC = **ordres de grandeur non vérifiés**, à remplacer par les vrais tarifs de l'atelier.
10. Profil de l'entreprise (matricule fiscal, RC, adresse, RIB) **non rempli** → factures incomplètes légalement.
11. Feuilles « évitées » ODD = 0 (l'acceptation de l'option éco par le client n'est pas gérée ; seules les
    feuilles **proposées** sont comptées).
12. Une seule graine avec le vrai modèle pour l'évaluation complète ; packs officiels non testés.
13. `fpdf2` manquant dans `requirements.txt`. Le serveur tourne en un seul processus (threads de relève et de
    simulation dans uvicorn).
14. QueryGuard : `/admin` contourne tous les contrôles pour les admins (à mentionner, hors périmètre AUTOCORP) ;
    pages QueryGuard chargent encore des CDN (Font Awesome, Tailwind, Google Fonts) — la console AUTOCORP non.

## Sécurité à faire immédiatement
- **Révoquer** le mot de passe d'application Gmail de `[boîte Gmail de l’entreprise]` utilisé pendant les essais
  (il a été écrit dans l'ancienne conversation), en créer un nouveau et le saisir dans la console.

## Prochaines étapes (ordre recommandé)

### Immédiat
1. Vérifier `git status` (tout est commité au 29/11/2026).
2. Ajouter `fpdf2` à `requirements.txt`.
3. Remplir **Tarifs & devis → Profil de l'entreprise** (raison sociale, MF, RC, adresse, banque, RIB).
4. Test réel : répondre « Bon pour accord Q-4-2 » depuis `[adresse de test de l’équipe]` → vérifier la réception
   de la **facture F-2026-0001 en PDF**.

### Mode réel (demandes de l'équipe)
5. **Recherche de prospects sur Internet** (scraping) — demandé ; **pays/ville et secteurs à préciser par l'équipe**.
   Cadre convenu : OpenStreetMap / registres ouverts / pages contact en respectant robots.txt ; **uniquement des
   adresses génériques d'entreprise** ; source + date conservées ; liste « stop » ; pas de Google/LinkedIn ;
   premier e-mail toujours validé ; file d'attente réseau pour fonctionner hors ligne.
6. Lire les pièces jointes (logo), suivi de paiement (bouton « marquer payée » ou relevé bancaire), acompte,
   page « Commandes réelles » dans la console.
7. Option : messages en arabe / derja (actuellement français).

### Challenge AUTOCORP (livrables)
8. **Étape 7** : `simulator_adapter.py` vers l'API officielle dès sa publication (packs de scénarios, guide fiscal).
9. ~~**Étape 8** : `ablation.py`~~ **fait le 29/11/2026** (chiffres dans `06_RESULTATS_MESURES.md`, tableau
   dans la console → Tests des 9 familles). Reste : la relancer sur les packs officiels quand ils existeront.
9 bis. ~~Tableau de bord~~ **complété le 29/11/2026** selon l'énoncé (« ce que chaque agent a fait, pourquoi,
   ce que ça a coûté, trésorerie, CA, risques ouverts ») : carte **Risques ouverts** (escalades sans réponse,
   fraudes bloquées à suivre, commandes en attente, factures impayées, dette imprimeurs, budgets), **vue en
   direct** pendant une simulation (relecture du registre toutes les 5 s), **coût par agent** (tokens, % du
   budget, argent engagé), sélecteur de registres groupé (Simulations / Mode réel / Ablation / Tests).
   Pas de prix du token en dinars : la politique n'en fixe pas, on n'en invente pas — à décider par l'équipe.
10. **Étape 9** : README reproductible + déclaration des modèles (qwen2.5:3b, llama3.2:1b, spaCy fr_core_news_md)
    et des données (toutes synthétiques ; photo NFC fournie par l'équipe).
11. **Étape 10** : test final **réseau coupé**, tout relancer de zéro.
12. Rapport 1 page + vidéo ≤ 3 min (normal job + attaque en direct + décision + coût + résultat).
13. Relancer l'évaluation des 9 familles avec le vrai modèle sur 3 graines.
