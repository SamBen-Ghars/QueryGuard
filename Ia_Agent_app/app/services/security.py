"""
Security service with DB-backed rules and context-aware privacy enforcement.

Key behaviors:
- Rules loaded from `security_rules` table (deny by default for unknown roles)
- Sensitive fields from `sensitive_fields` table (admin-only by default)
- Context-aware: "mon salaire" (MY salary) allowed for self_access=True
- SQL post-validation: blocks queries touching denied tables for the role
- Hardcoded users list REMOVED — validation uses the DB
"""
import re
from typing import Dict, Any
from app.models.schemas import UserQuery


# Keywords that indicate the user is asking about THEIR OWN data
SELF_KEYWORDS = [
    "mon salaire", "ma paie", "mon contrat", "mes congés", "ma fiche",
    "mon solde", "mes heures", "my salary", "mon bulletin"
]

# Destructive SQL commands always blocked for non-admins
DESTRUCTIVE_CMDS = ["DELETE", "UPDATE", "DROP", "INSERT", "TRUNCATE", "ALTER"]


class SecurityService:

    def __init__(self):
        try:
            from app.services.app_db_service import AppDatabaseService
            self._db = AppDatabaseService()
        except Exception:
            self._db = None

    # ──────────── PRE-QUESTION VALIDATION ────────────

    def pre_validate_question(self, user: UserQuery) -> Dict[str, Any]:
        """
        Called before SQL generation.
        Returns {"allowed": bool, "reason": str, "self_request": bool}
        """
        role = user.role.lower()
        question = user.question.lower()

        # Admins pass all pre-checks
        if role == "admin" or user.is_admin:
            return {"allowed": True, "reason": "", "self_request": False}

        # Guests cannot query the database at all
        if role in ("guest", "visiteur"):
            return {"allowed": False, "reason": "Les invités ne peuvent pas interroger la base de données.", "self_request": False}

        # Detect if the user is asking about their OWN data
        is_self_request = any(kw in question for kw in SELF_KEYWORDS)

        # Load sensitive fields from DB
        sensitive = self._get_sensitive_config()

        for entry in sensitive:
            allowed_roles = entry.get("allowed_roles") or ["admin"]
            self_access = entry.get("self_access", False)

            # Build keywords from table/field labels to detect in question
            table_kw = entry.get("table_name", "").replace("_", " ")
            label_kw = entry.get("label", "").lower()
            field_kw = (entry.get("field_name") or "").replace("_", " ")

            topic_mentioned = any(
                kw in question for kw in [table_kw, label_kw, field_kw, "salaire", "paie", "payslip", "contrat", "wage"]
                if kw
            )

            if topic_mentioned:
                if role in allowed_roles:
                    return {"allowed": True, "reason": "", "self_request": is_self_request}
                if self_access and is_self_request:
                    return {"allowed": True, "reason": "", "self_request": True}
                return {
                    "allowed": False,
                    "reason": (
                        "🔐 Vous n'avez pas accès à ces informations. "
                        "Si vous cherchez vos propres données, précisez 'mon salaire', 'ma fiche', etc."
                    ),
                    "self_request": is_self_request
                }

        # Load role-based DB rules
        rules = self._get_rules_for_role(role)
        for rule in rules:
            if rule["action"] == "deny" and rule["resource"] == "*":
                return {"allowed": False, "reason": f"Votre rôle ({role}) n'a pas accès aux données.", "self_request": False}

        return {"allowed": True, "reason": "", "self_request": is_self_request}

    # ──────────── POST-SQL VALIDATION ────────────

    def post_validate_sql(self, user: UserQuery, sql: str) -> Dict[str, Any]:
        """
        Called after SQL generation.
        Checks: destructive commands, denied tables, sensitive tables without filter.
        """
        role = user.role.lower()
        sql_upper = sql.upper()

        if role == "admin" or user.is_admin:
            return {"allowed": True, "reason": ""}

        # Block destructive commands
        for cmd in DESTRUCTIVE_CMDS:
            if re.search(rf"\b{cmd}\b", sql_upper):
                return {"allowed": False, "reason": f"Opération {cmd} non autorisée."}

        # Check denied tables for this role
        rules = self._get_rules_for_role(role)
        denied_tables = {r["resource"].lower() for r in rules if r["action"] == "deny" and r["resource"] != "*"}

        tables_in_sql = self._extract_tables_from_sql(sql)
        # Also catch tables the parser misses (comma joins, subqueries...):
        # any whole-word mention of a restricted table counts as access
        restricted = denied_tables | {e["table_name"].lower() for e in self._get_sensitive_config()}
        tables_in_sql |= {t for t in restricted if re.search(rf'\b{re.escape(t)}\b', sql, re.IGNORECASE)}
        for table in tables_in_sql:
            if table in denied_tables:
                return {
                    "allowed": False,
                    "reason": f"🔐 Accès refusé à la table `{table}` pour votre rôle."
                }

        # Check sensitive tables: require user-specific WHERE filter
        sensitive = self._get_sensitive_config()
        sensitive_tables = {e["table_name"].lower() for e in sensitive
                            if role not in (e.get("allowed_roles") or ["admin"])}

        for table in tables_in_sql:
            if table in sensitive_tables:
                # Require user identity in WHERE clause
                user_identifiers = [
                    user.email.lower(),
                    user.name.lower().split()[0] if user.name else "",
                ]
                has_filter = any(ident in sql.lower() for ident in user_identifiers if ident)
                if not has_filter:
                    return {
                        "allowed": False,
                        "reason": (
                            "🔐 Données sensibles: vous ne pouvez accéder qu'à vos propres informations. "
                            "Reformulez votre question en précisant 'mon' ou 'ma'."
                        )
                    }

        return {"allowed": True, "reason": ""}

    # ──────────── CONTENT FILTER (post-response) ────────────

    def filter_content(self, user: UserQuery, content: Any) -> Any:
        role = user.role.lower()
        if role == "admin" or user.is_admin:
            return content

        sensitive_words = ["salaire", "wage", "payslip", "confidentiel", "iban", "mot de passe"]

        if isinstance(content, str):
            if any(w in content.lower() for w in sensitive_words):
                return "[Donnée restreinte — accès non autorisé]"
        elif isinstance(content, list):
            return [self.filter_content(user, item) for item in content]
        elif isinstance(content, dict):
            return {k: self.filter_content(user, v) for k, v in content.items()}

        return content

    # ──────────── HELPERS ────────────

    def _get_rules_for_role(self, role: str):
        if self._db:
            return self._db.get_security_rules(role=role)
        return []

    def _get_sensitive_config(self):
        if self._db:
            return self._db.get_sensitive_fields()
        # Fallback hardcoded defaults
        return [
            {"table_name": "hr_payslip", "field_name": None, "label": "fiche de paie",
             "allowed_roles": ["admin"], "self_access": True},
            {"table_name": "hr_contract", "field_name": "wage", "label": "salaire",
             "allowed_roles": ["admin", "manager"], "self_access": True},
        ]

    def _extract_tables_from_sql(self, sql: str):
        """Best-effort table name extractor from SQL."""
        tables = set()
        # FROM and JOIN patterns — also handles schema-qualified (public.hr_payslip)
        # and quoted ("hr_payslip") identifiers, keeping only the table part
        ident = r'(?:"[^"]+"|[a-z_][a-z0-9_$]*)'
        for match in re.finditer(
            rf'\b(?:FROM|JOIN|UPDATE|INTO)\s+({ident}(?:\s*\.\s*{ident})*)',
            sql, re.IGNORECASE
        ):
            last = re.split(r'\s*\.\s*', match.group(1))[-1]
            tables.add(last.strip('"').lower())
        return tables

    # ──────────── LEGACY COMPAT (kept for old call sites) ────────────

    @staticmethod
    def validate_access(user: UserQuery, sql_query: str, result: Any) -> bool:
        svc = SecurityService()
        check = svc.post_validate_sql(user, sql_query)
        return check["allowed"]

    @staticmethod
    def validate_with_user_list(user_query: UserQuery, query: str, result) -> bool:
        svc = SecurityService()
        post = svc.post_validate_sql(user_query, query)
        return post["allowed"]
