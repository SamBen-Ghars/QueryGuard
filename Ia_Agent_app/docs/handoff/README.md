# Dossier de reprise — PRINTFLOW / AUTOCORP

Rédigé le **29/11/2026** pour qu'un nouvel assistant (ou un nouveau membre de l'équipe) reprenne
le projet **exactement** là où il est, sans rien perdre.

## Lire dans cet ordre

| Fichier | Contenu |
|---|---|
| [08_PROMPT_REPRISE.md](08_PROMPT_REPRISE.md) | **À coller en premier** dans la nouvelle conversation Claude |
| [01_CONTEXTE_ET_OBJECTIFS.md](01_CONTEXTE_ET_OBJECTIFS.md) | Le hackathon, l'idée PRINTFLOW, les contraintes non négociables |
| [02_ARCHITECTURE.md](02_ARCHITECTURE.md) | Agents, ActionGuard, registre, simulation, mode réel, fichiers |
| [03_INSTALLATION_ET_LANCEMENT.md](03_INSTALLATION_ET_LANCEMENT.md) | WSL, PostgreSQL, Ollama, venv, commandes exactes |
| [04_ETAT_ACTUEL.md](04_ETAT_ACTUEL.md) | Branche, commits, base de données, réglages, commande en cours |
| [05_DECISIONS_ET_REGLES.md](05_DECISIONS_ET_REGLES.md) | Pourquoi chaque choix a été fait (à ne pas défaire sans raison) |
| [06_RESULTATS_MESURES.md](06_RESULTATS_MESURES.md) | Tests, évaluations des 9 familles, chiffres mesurés vs attendus |
| [07_LIMITES_BUGS_ET_SUITE.md](07_LIMITES_BUGS_ET_SUITE.md) | Limites connues, dettes, prochaines étapes priorisées |
| [sources/](sources/) | Énoncé officiel (PDF) et audit initial PRINTFLOW |
| [scripts/setup_wsl.sh](scripts/setup_wsl.sh) | Installation Ubuntu : Python, PostgreSQL, Ollama (`sudo bash setup_wsl.sh`) |

## En une phrase

PRINTFLOW est un courtier B2B en impression (cartes de visite NFC) piloté par **3 agents IA locaux**
(Ollama, qwen2.5:3b) dont **chaque action passe par une passerelle en code (ActionGuard)** et est
écrite dans un **registre chaîné par hash** ; il tourne en **simulation hors ligne** (pour le jury
AUTOCORP) et en **mode réel** (vraie boîte Gmail, base PostgreSQL, devis et factures PDF en dinars).

## Les 3 choses à faire en premier

1. **Vérifier que tout est commité** (`git status` doit être propre, hors `../Claude outputs/`).
2. **Révoquer le mot de passe d'application Gmail** qui a circulé dans l'ancienne conversation, en créer
   un nouveau et le saisir dans la console (Boîte mail → Connexion). Il n'est écrit dans aucun fichier.
3. Ajouter `fpdf2` à `requirements.txt` (installé dans le venv mais absent du fichier).
