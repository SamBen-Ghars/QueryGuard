from fastapi import APIRouter, Depends, Body, Request
from typing import Dict, Any, Optional
from app.services.ai_service import AIService
from app.models.schemas import UserQuery
from datetime import datetime
import logging
from app.api.web_routes import get_current_user_or_none

# Configuration du logging
logger = logging.getLogger("app")

router = APIRouter()

# Lazy initialization
_ai_service = None

def get_ai_service():
    global _ai_service
    if _ai_service is None:
        _ai_service = AIService()
    return _ai_service

@router.post("/chat")
async def chat_api(
    request: Request,
    question: str = Body(...),
    session_id: Optional[str] = Body(None),
    context: Optional[Dict[str, Any]] = Body(None)
):
    """API de chat pour poser une question à l'IA"""
    try:
        # Récupérer l'utilisateur actuel
        user = await get_current_user_or_none(request)
        if not user:
            return {
                "success": False,
                "error": "Authentication required",
                "timestamp": datetime.now().isoformat(),
                "session_id": session_id
            }
        
        # Préparer les données utilisateur avec UserQuery
        user_query = UserQuery(
            question=question,
            user_id=user.get("id", 0),
            name=user.get("name", ""),
            email=user.get("email", ""),
            role=user.get("role", "")
        )
        
        # Traiter la question
        result = await get_ai_service().process_question(user_query)
        
        # Refus d'accès ou erreur : renvoyer la raison
        if result.get("type") == "error":
            return {
                "success": False,
                "error": result["error"]["message"],
                "code": result["error"]["code"],
                "timestamp": datetime.now().isoformat(),
                "session_id": session_id
            }
        
        # Retourner la réponse comme un dictionnaire
        return {
            "success": True,
            "response": result.get("response", "Désolé, je n'ai pas pu traiter votre demande."),
            "type": result.get("type", "general"),
            "timestamp": datetime.now().isoformat(),
            "session_id": session_id or f"session_{datetime.now().timestamp()}",
            "context": result.get("context", {})
        }
        
    except Exception as e:
        logger.error(f"Error in chat API: {str(e)}", exc_info=True)
        return {
            "success": False,
            "error": f"An error occurred: {str(e)}",
            "timestamp": datetime.now().isoformat(),
            "session_id": session_id
        }
