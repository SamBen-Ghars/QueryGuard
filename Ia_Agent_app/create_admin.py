"""Cree le compte admin initial pour QueryGuard.

Les identifiants sont lus depuis les variables d'environnement
ADMIN_NAME / ADMIN_EMAIL / ADMIN_PASSWORD, ou demandes en interactif.
"""
import sys, os, getpass
sys.path.insert(0, os.path.dirname(__file__))

from dotenv import load_dotenv
load_dotenv()

from app.services.app_db_service import AppDatabaseService
from app.services.auth_service import AuthService

ADMIN_NAME     = os.getenv("ADMIN_NAME") or "Admin"
ADMIN_EMAIL    = os.getenv("ADMIN_EMAIL") or input("Email admin : ").strip()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD") or getpass.getpass("Mot de passe admin : ")
ADMIN_ROLE     = "admin"

if len(ADMIN_PASSWORD) < 8:
    print("[ERR] Le mot de passe doit contenir au moins 8 caracteres")
    sys.exit(1)

db = AppDatabaseService()
auth = AuthService()

existing = db.get_user_by_email(ADMIN_EMAIL)
if existing:
    print(f"[INFO] Admin '{ADMIN_EMAIL}' existe deja (id={existing['id']})")
else:
    ok = auth.create_user(
        name=ADMIN_NAME,
        email=ADMIN_EMAIL,
        role=ADMIN_ROLE,
        password=ADMIN_PASSWORD,
        is_admin=True
    )
    if ok:
        print(f"[OK] Compte admin cree : {ADMIN_EMAIL}")
        print(f"     URL : http://127.0.0.1:8000/login")
    else:
        print("[ERR] Echec creation admin")
        sys.exit(1)
