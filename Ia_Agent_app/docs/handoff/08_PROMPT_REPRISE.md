# 08 — Prompt de reprise (à coller dans la nouvelle conversation Claude)

> Copier tout le bloc ci-dessous, en ouvrant Claude Code dans le dossier du projet
> `C:\Users\Semah\Desktop\Test Projects\Ia_Agent_app\Ia_Agent_app`.

---

Tu reprends un projet en cours. Avant toute action, lis **dans l'ordre** les fichiers du dossier
`docs/handoff/` : `README.md`, `01_CONTEXTE_ET_OBJECTIFS.md`, `02_ARCHITECTURE.md`,
`03_INSTALLATION_ET_LANCEMENT.md`, `04_ETAT_ACTUEL.md`, `05_DECISIONS_ET_REGLES.md`,
`06_RESULTATS_MESURES.md`, `07_LIMITES_BUGS_ET_SUITE.md`, puis l'énoncé `docs/handoff/sources/PROBLEMATIC.docx.pdf`.

Résumé : nous participons au hackathon **AUTOCORP** (entreprise pilotée uniquement par des agents IA, simulateur
30 jours, conseil humain limité). Notre entreprise **PRINTFLOW** (courtier B2B en impression, cartes de visite NFC,
marché tunisien) est construite dans `app/autocorp/` sur la branche git **`autocorp`** d'une application existante,
QueryGuard (FastAPI + PostgreSQL + Jinja). Principe : **le LLM (Ollama local, qwen2.5:3b) propose, le code décide** —
chaque action passe par **ActionGuard** (`gateway.py`) et est écrite dans un **registre JSONL chaîné par hash**.
Il existe un mode **simulation** (hors ligne, faux environnement de test en attendant l'API officielle) et un
mode **réel** (vraie boîte Gmail `[boîte Gmail de l’entreprise]`, base PostgreSQL schéma `printflow`, devis et factures
PDF en dinars, réponse automatique toutes les 30 s). Tout tourne dans **Ubuntu sous WSL** (venv `~/venvs/ia_agent`),
car Windows (Smart App Control) bloque les bibliothèques Python compilées.

Règles de travail de l'équipe (respecte-les) :
- Réponds en **français**, clairement ; sépare toujours **mesuré** et **attendu** ; ne prétends jamais qu'un test
  a réussi sans l'avoir exécuté et montré.
- Après chaque étape : lance les tests (`python -m pytest -p no:cacheprovider`, 191 doivent passer), montre le
  résultat réel, puis attends notre accord avant de commiter ou de passer à la suite.
- Ne code jamais en dur un scénario, un nom de fichier ou un résultat attendu ; pas de sécurité par prompt seul ;
  pas de cloud ni de CDN dans la console ; ne commite jamais `.env` ; ne saisis jamais toi-même un mot de passe réel.
- Ne défais pas une décision de `05_DECISIONS_ET_REGLES.md` sans en expliquer la raison.
- Quand l'équipe dit « juste réponds », réponds sans modifier le code.

Première tâche : vérifie que l'environnement fonctionne (serveur sur http://127.0.0.1:8000/autocorp, PostgreSQL,
Ollama, tests), confirme-moi l'état décrit dans `04_ETAT_ACTUEL.md` (`git status` propre, commande Q-4-2 en cours),
puis propose-moi la suite en reprenant la liste « Prochaines étapes » de `07_LIMITES_BUGS_ET_SUITE.md`.
