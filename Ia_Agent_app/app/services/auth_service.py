from passlib.context import CryptContext
from jose import JWTError, jwt
from datetime import datetime, timedelta
from typing import Optional, Dict, Any
from app.services.app_db_service import AppDatabaseService
import os
import bcrypt as _bcrypt_lib
from dotenv import load_dotenv

load_dotenv()

# Password hashing — contourne le bug passlib/bcrypt>=4.0 en utilisant bcrypt directement
def _hash_password(password: str) -> str:
    return _bcrypt_lib.hashpw(password[:72].encode(), _bcrypt_lib.gensalt()).decode()

def _verify_password(plain: str, hashed: str) -> bool:
    try:
        return _bcrypt_lib.checkpw(plain[:72].encode(), hashed.encode())
    except Exception:
        return False

# Garde pwd_context pour la compatibilité avec les anciens hashs déjà en base
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# JWT settings
SECRET_KEY = os.getenv("JWT_SECRET_KEY")
if not SECRET_KEY:
    raise RuntimeError(
        "JWT_SECRET_KEY n'est pas défini. Ajoutez-le dans .env "
        "(python -c \"import secrets; print(secrets.token_hex(32))\")"
    )
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30

class AuthService:
    def __init__(self):
        self.db = AppDatabaseService()
    

    
    def verify_password(self, plain_password: str, hashed_password: str) -> bool:
        return _verify_password(plain_password, hashed_password)

    def get_password_hash(self, password: str) -> str:
        return _hash_password(password)
    
    def authenticate_user(self, email: str, password: str) -> Optional[Dict[str, Any]]:
        """Authenticate user by email and password"""
        user = self.db.get_user_by_email(email)
        if not user:
            print(f"User with email {email} not found")
            return None
        
        if user.get("is_active") is False:
            print(f"User {email} is deactivated")
            return None
        
        if not user.get("password_hash") or not self.verify_password(password, user["password_hash"]):
            print(f"Password verification failed for {email}")
            return None
        
        print(f"User {email} authenticated successfully")
        return user
    
    def create_access_token(self, data: Dict[str, Any], expires_delta: Optional[timedelta] = None) -> str:
        """Create JWT access token"""
        to_encode = data.copy()
        if expires_delta:
            expire = datetime.utcnow() + expires_delta
        else:
            expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
        to_encode.update({"exp": expire})
        encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
        return encoded_jwt
    
    def decode_token(self, token: str) -> Optional[Dict[str, Any]]:
        """Decode JWT token"""
        try:
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            return payload
        except JWTError:
            return None
    
    def create_user(self, name: str, email: str, role: str, password: str, is_admin: bool = False) -> bool:
        """Create a new user"""
        password_hash = self.get_password_hash(password)
        return self.db.create_user(name, email, role, password_hash, is_admin)
    
    def verify_token(self, token: str) -> Optional[Dict[str, Any]]:
        """Vérifie et décode un token JWT"""
        try:
            # Décoder le token
            payload = self.decode_token(token)
            if not payload:
                print(f"Token invalide ou expiré: {token[:10]}...")
                return None
            
            # Extraire l'email (sub)
            email = payload.get("sub")
            if not email:
                print("Token sans 'sub' (email)")
                return None
            
            # Récupérer l'utilisateur
            user = self.db.get_user_by_email(email)
            if not user:
                print(f"Utilisateur avec email {email} non trouvé")
                return None
            
            # Le rôle et les droits viennent de la base (pas du token) :
            # un changement de rôle ou une désactivation s'applique immédiatement
            if user.get("is_active") is False:
                print(f"Utilisateur {email} désactivé")
                return None
            
            print(f"Utilisateur {email} authentifié avec succès via token")
            return user
        except Exception as e:
            print(f"Erreur lors de la vérification du token: {str(e)}")
            return None
