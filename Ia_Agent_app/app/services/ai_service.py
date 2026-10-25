import re
from datetime import datetime
from typing import List, Dict, Optional, Any

from app.services.ai_provider_service import AIProviderService, AIProviderError
from app.services.security import SecurityService
from app.services.db_service import DatabaseService, DatabaseError
from app.models.schemas import UserQuery


class AIService:
    def __init__(self):
        self._provider = AIProviderService()
        try:
            from app.services.app_db_service import AppDatabaseService
            self.app_db = AppDatabaseService()
        except ImportError:
            self.app_db = None

    async def process_question(self, user_query) -> Dict[str, Any]:
        try:
            if isinstance(user_query, UserQuery):
                user_obj = user_query
            else:
                user_obj = UserQuery(**user_query)

            question_type = self._detect_question_type(user_obj.question)

            if question_type == "sql":
                result = await self._handle_sql_query(user_obj)
            else:
                result = await self._handle_general_query(user_obj)

            if self.app_db:
                data = user_query if not isinstance(user_query, UserQuery) else user_query.dict()
                self.app_db.log_interaction(user_data=data, question=user_obj.question, response=result)

            return result

        except Exception as e:
            error_result = self._format_error(f"Erreur traitement: {str(e)}", "processing_error")
            if self.app_db:
                data = user_query if not isinstance(user_query, UserQuery) else user_query.dict()
                q = user_obj.question if 'user_obj' in locals() else "?"
                self.app_db.log_interaction(user_data=data, question=q, response=error_result)
            return error_result

    async def _handle_sql_query(self, user_query: UserQuery) -> Dict[str, Any]:
        try:
            # Security pre-check before generating SQL
            security = SecurityService()
            pre_check = security.pre_validate_question(user_query)
            if not pre_check["allowed"]:
                return self._format_error(pre_check["reason"], "access_denied")

            gen_result = await self._generate_sql_response(user_query)
            if "error" in gen_result:
                return gen_result

            # Post-SQL security check
            post_check = security.post_validate_sql(user_query, gen_result["query"])
            if not post_check["allowed"]:
                return self._format_error(post_check["reason"], "access_denied")

            reformulated = await self._reformulate_response(
                question=user_query.question,
                sql_query=gen_result["query"],
                db_result=gen_result["result"],
                user_role=user_query.role
            )

            return {
                "type": "sql",
                "response": reformulated,
                "metadata": {
                    "generated_at": datetime.now().isoformat(),
                    "query_type": "sql"
                }
            }

        except Exception as e:
            return self._format_error(f"Erreur traitement SQL: {e}", "sql_processing")

    async def _generate_sql_response(self, user_query: UserQuery) -> Dict[str, Any]:
        try:
            schema = DatabaseService().get_filtered_schema(user_query.question)
            if not schema:
                return self._format_error("Aucun schéma pertinent trouvé", "schema_error")

            # Inject user identity so the AI can restrict personal-data queries
            user_context = (
                f"L'utilisateur connecté est: {user_query.name} (email: {user_query.email}, "
                f"rôle: {user_query.role}). "
                "Si la question concerne ses propres données (salaire, contrat, etc.), "
                "filtre IMPÉRATIVEMENT par son email ou son nom dans la clause WHERE. "
                "Ne retourne jamais les données d'autres employés sans autorisation explicite de son rôle."
            )

            messages = [
                {
                    "role": "system",
                    "content": (
                        "Tu es un expert SQL sur Odoo 18. Voici le schéma de la base `public`:\n\n"
                        "```\n" + self._format_schema(schema) + "\n```\n\n"
                        + user_context + "\n\n"
                        "Réponds UNIQUEMENT par une requête SQL valide encadrée ainsi:\n"
                        "```sql\nSELECT ...\n```\n"
                        "Aucune explication. La requête doit être en lecture seule (SELECT uniquement)."
                    )
                },
                {"role": "user", "content": user_query.question}
            ]

            response = await self._provider.call(messages, temperature=0.1, max_tokens=300)
            sql = self._extract_sql(response)

            if not sql:
                return self._format_error("Requête SQL invalide générée", "sql_generation")

            result = DatabaseService().execute_sql(sql)
            return {"query": sql, "result": result}

        except DatabaseError as e:
            return self._format_error(str(e), "database_error")
        except AIProviderError as e:
            return self._format_error(str(e), "ai_provider_error")
        except Exception as e:
            return self._format_error(f"Erreur génération SQL: {str(e)}", "sql_generation")

    async def _handle_general_query(self, user_query: UserQuery) -> Dict[str, Any]:
        try:
            messages = [
                {
                    "role": "system",
                    "content": (
                        "Tu es un assistant intelligent pour les employés de l'entreprise. "
                        "Formate tes réponses avec du markdown: titres, listes à puces, paragraphes courts. "
                        f"Utilisateur: {user_query.name} (rôle: {user_query.role})."
                    )
                },
                {"role": "user", "content": user_query.question}
            ]
            ai_response = await self._provider.call(messages, temperature=0.7, max_tokens=600)
            return {
                "type": "general",
                "response": ai_response,
                "metadata": {"generated_at": datetime.now().isoformat(), "query_type": "general"}
            }
        except Exception as e:
            return self._format_error(f"Erreur traitement: {str(e)}", "general_processing")

    async def _reformulate_response(self, question: str, sql_query: str,
                                    db_result: Any, user_role: str) -> str:
        try:
            messages = [
                {
                    "role": "system",
                    "content": (
                        f"Tu es un assistant expert Odoo. Tu reçois une question, une requête SQL "
                        f"et un résultat de base de données. Reformule la réponse de façon naturelle "
                        f"et professionnelle adaptée au rôle '{user_role}'. "
                        "Ne montre jamais la requête SQL brute. "
                        "Utilise du markdown: titres, listes, emojis si pertinent."
                    )
                },
                {
                    "role": "user",
                    "content": (
                        f"Question: {question}\n"
                        f"Résultat DB: {db_result}"
                    )
                }
            ]
            return await self._provider.call(messages, temperature=0.5, max_tokens=400)
        except Exception:
            return f"Résultat: {db_result}"

    def _detect_question_type(self, question: str) -> str:
        sql_triggers = [
            "combien", "liste", "affiche", "montre", "sélectionne", "select",
            "count", "où", "quand", "quel est", "quels sont", "donne-moi",
            "donne moi", "recherche", "trouve", "total", "nombre"
        ]
        q = question.lower()
        return "sql" if any(t in q for t in sql_triggers) else "general"

    def _format_schema(self, schema: Dict[str, List[str]]) -> str:
        return "\n".join(f"{table}({', '.join(cols)})" for table, cols in schema.items())

    def _extract_sql(self, text: str) -> Optional[str]:
        match = re.search(r"```sql\n(.*?)\n```", text, re.DOTALL)
        if match:
            sql = match.group(1).strip().rstrip(";").strip()
            # Une seule instruction, en lecture seule
            if sql.upper().startswith("SELECT") and ";" not in sql:
                return sql
        return None

    def _format_error(self, message: str, code: str) -> Dict[str, Any]:
        return {
            "type": "error",
            "error": {
                "message": message,
                "code": code,
                "timestamp": datetime.now().isoformat()
            }
        }


class AIServiceError(Exception):
    pass
