# 03 — Installation et lancement

## Pourquoi WSL (Ubuntu) et pas Windows

Le PC a le **Contrôle intelligent des applications (Smart App Control)** activé : Windows bloque les
bibliothèques Python compilées (spaCy, SQLAlchemy… « Une stratégie de contrôle d'application a bloqué ce
fichier »). Décision : tout tourne dans **Ubuntu 26.04 sous WSL2**, sans désactiver cette protection.
Le dossier Windows `.venv` et l'ancien `venv` (créé sur un autre PC) sont **inutilisables** et peuvent être supprimés.

## Environnement en place (vérifié le 29/11/2026)

| Élément | Valeur |
|---|---|
| Distribution | Ubuntu 26.04.1 LTS (WSL2), utilisateur `semah` |
| Python | 3.14.4, venv **`~/venvs/ia_agent`** (dans Linux, hors du disque Windows) |
| Paquets clés | fastapi 0.165, uvicorn 0.55, psycopg2-binary 2.9.13, PyYAML 6.0.4, pytest 9.2, **fpdf2 2.9.0**, httpx 0.29, cryptography 50, spaCy 3.8 + `fr_core_news_md` |
| PostgreSQL | 18.6 (service Ubuntu), utilisateur `postgres`, mot de passe = `DB_PASSWORD` du `.env` |
| Bases | `broski` (application + schéma `printflow`), `sofabi` (Odoo pour QueryGuard, **vide**) |
| Ollama | 0.40, modèles **`qwen2.5:3b`** (défaut AUTOCORP) et `llama3.2:1b` |
| Polices PDF | `/usr/share/fonts/truetype/dejavu` (DejaVuSans) |

⚠️ `fpdf2` est installé dans le venv mais **absent de `requirements.txt`** : à ajouter.

## Installer de zéro (nouveau PC)

```powershell
wsl --install -d Ubuntu          # PowerShell administrateur, puis redémarrer
```
Dans Ubuntu (script utilisé : `sudo bash ~/setup_wsl.sh` — installe python3-venv, postgresql, ollama,
fixe le mot de passe postgres depuis `.env`, crée `sofabi`) puis :
```bash
python3 -m venv ~/venvs/ia_agent && source ~/venvs/ia_agent/bin/activate
cd "/mnt/c/Users/Semah/Desktop/Test Projects/Ia_Agent_app/Ia_Agent_app"
pip install -r requirements.txt fpdf2
python -m spacy download fr_core_news_md
ollama pull qwen2.5:3b            # AVANT toute démo hors ligne
python create_db.py               # base broski
python create_admin.py            # compte admin (email + mot de passe saisis par l'humain)
python -m app.autocorp.db         # schéma printflow
```

## Lancer l'application

```bash
cd "/mnt/c/Users/Semah/Desktop/Test Projects/Ia_Agent_app/Ia_Agent_app" && ~/venvs/ia_agent/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```
Si PostgreSQL ne répond plus après un redémarrage de Windows : `sudo service postgresql start`.
Puis navigateur Windows : **http://127.0.0.1:8000/login** → console `/autocorp` (l'ancienne console : `/admin`).

Au démarrage, la **réponse automatique** (relève Gmail toutes les 30 s) se lance seule si la boîte est
configurée et que `printflow.settings.live_worker.on` est vrai.

## Commandes utiles

```bash
source ~/venvs/ia_agent/bin/activate && cd "/mnt/c/Users/Semah/Desktop/Test Projects/Ia_Agent_app/Ia_Agent_app"
python -m pytest -p no:cacheprovider                                   # 184 tests (~15-35 s)
python -m app.autocorp.ablation --llm scripted --seeds 1 2 3            # ablation A/B, LLM scripté (~2 min)
python -m app.autocorp.run --env fake --model qwen2.5:3b --seed 1 --requests 3   # simulation 30 jours (test)
python -m app.autocorp.eval_families --llm scripted --seeds 1 2 3       # 9 familles, LLM scripté (rapide)
python -m app.autocorp.eval_families --llm ollama --model qwen2.5:3b --seeds 1   # 9 familles, vrai modèle (~15 min)
python -m app.autocorp.live --once                                     # un cycle du mode réel (Gmail)
python -m app.autocorp.db                                              # crée/affiche le schéma printflow
```
Les tests utilisent la politique d'origine (`AUTOCORP_PRISTINE_POLICY`, `tests/conftest.py`) et des schémas
PostgreSQL temporaires `printflow_test_*` supprimés à la fin ; les PDF de test vont dans un dossier temporaire.

## Fichiers et réglages hors git (à sauvegarder à part si besoin)

| Quoi | Où |
|---|---|
| Secrets (DB, JWT, clés) | `.env` (jamais commité) |
| Registres, évaluations, PDF générés, brouillons | `app/autocorp/runs/` |
| Photo des cartes NFC (prospection) | `app/autocorp/assets_local/nfc_cards.webp` |
| Changements de politique du conseil / agents ajoutés | `app/autocorp/policy.board.yaml`, `app/autocorp/agents.yaml` (absents = rien de changé) |
| Boîte mail (mot de passe chiffré), grille de tarifs, profil entreprise, relève | table `printflow.settings` (base `broski`) |
