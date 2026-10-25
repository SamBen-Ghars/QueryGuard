import psycopg2
import contextlib
from psycopg2 import OperationalError
from typing import Dict, Any, List, Optional
from datetime import datetime
import os
import json
from dotenv import load_dotenv

load_dotenv()


class AppDatabaseError(Exception):
    pass


class AppDatabaseService:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init_db()
        return cls._instance

    def _init_db(self):
        self.config = {
            "host": os.getenv("DB_HOST", "localhost"),
            "port": int(os.getenv("DB_PORT", "5432")),
            "database": os.getenv("DB_NAME", "queryguard"),
            "user": os.getenv("DB_USER", "postgres"),
            "password": os.getenv("DB_PASSWORD", ""),
            "connect_timeout": 5,
            "client_encoding": 'UTF8'  # Fix UTF-8 encoding issue
        }
        try:
            with self._get_connection() as conn:
                print("[OK] App DB connection successful!")
        except Exception as e:
            print(f"[WARN] App DB connection failed: {str(e)}")

        self._ensure_tables_exist()

    @contextlib.contextmanager
    def _get_connection(self):
        conn = None
        try:
            conn = psycopg2.connect(**self.config)
            conn.autocommit = False
            yield conn
        except OperationalError as e:
            raise AppDatabaseError(f"Connection failed: {str(e)}")
        finally:
            if conn:
                conn.close()

    def _ensure_tables_exist(self):
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                    CREATE TABLE IF NOT EXISTS users (
                        id SERIAL PRIMARY KEY,
                        name VARCHAR(255),
                        email VARCHAR(255) UNIQUE,
                        role VARCHAR(100),
                        password_hash VARCHAR(255),
                        is_admin BOOLEAN DEFAULT FALSE,
                        is_active BOOLEAN DEFAULT TRUE,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                    """)

                    cur.execute("""
                    CREATE TABLE IF NOT EXISTS interactions (
                        id SERIAL PRIMARY KEY,
                        user_id INTEGER REFERENCES users(id),
                        question TEXT,
                        response TEXT,
                        query_type VARCHAR(50),
                        sql_query TEXT,
                        error_message TEXT,
                        error_code VARCHAR(100),
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                    """)

                    # Table for AI provider configuration
                    cur.execute("""
                    CREATE TABLE IF NOT EXISTS ai_providers (
                        id SERIAL PRIMARY KEY,
                        name VARCHAR(100) NOT NULL,
                        provider VARCHAR(50) NOT NULL,
                        api_key TEXT,
                        model_name VARCHAR(100),
                        base_url TEXT,
                        is_active BOOLEAN DEFAULT FALSE,
                        extra_params JSONB DEFAULT '{}',
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                    """)

                    # Table for role-based security rules
                    cur.execute("""
                    CREATE TABLE IF NOT EXISTS security_rules (
                        id SERIAL PRIMARY KEY,
                        role VARCHAR(100) NOT NULL,
                        resource VARCHAR(200) NOT NULL,
                        action VARCHAR(20) NOT NULL DEFAULT 'deny',
                        description TEXT,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                    """)

                    # Table for sensitive fields/tables registry
                    cur.execute("""
                    CREATE TABLE IF NOT EXISTS sensitive_fields (
                        id SERIAL PRIMARY KEY,
                        table_name VARCHAR(100) NOT NULL,
                        field_name VARCHAR(100),
                        label VARCHAR(200),
                        allowed_roles TEXT[] DEFAULT ARRAY['admin'],
                        self_access BOOLEAN DEFAULT FALSE,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                    """)

                    # Insert default security rules if empty
                    cur.execute("SELECT COUNT(*) FROM security_rules")
                    if cur.fetchone()[0] == 0:
                        self._insert_default_security_rules(cur)

                    # Insert default sensitive fields if empty
                    cur.execute("SELECT COUNT(*) FROM sensitive_fields")
                    if cur.fetchone()[0] == 0:
                        self._insert_default_sensitive_fields(cur)

                conn.commit()
        except Exception as e:
            print(f"Error creating tables: {str(e)}")

    def _insert_default_security_rules(self, cur):
        defaults = [
            ("worker", "hr_payslip", "deny", "Workers cannot access payslips"),
            ("worker", "hr_contract", "deny", "Workers cannot access contracts"),
            ("worker", "res_users", "deny", "Workers cannot access user accounts"),
            ("worker", "account_move", "deny", "Workers cannot access accounting"),
            ("manager", "res_users", "deny", "Managers cannot access user passwords"),
            ("guest", "*", "deny", "Guests cannot query the database"),
        ]
        for role, resource, action, desc in defaults:
            cur.execute(
                "INSERT INTO security_rules (role, resource, action, description) VALUES (%s,%s,%s,%s)",
                (role, resource, action, desc)
            )

    def _insert_default_sensitive_fields(self, cur):
        defaults = [
            ("hr_payslip", "wage", "Salaire", ["admin", "manager"], True),
            ("hr_payslip", None, "Fiche de paie complète", ["admin"], True),
            ("hr_contract", "wage", "Salaire contractuel", ["admin", "manager"], True),
            ("hr_employee", "bank_account_id", "IBAN employé", ["admin"], True),
            ("hr_employee", "private_email", "Email privé", ["admin"], True),
            ("res_users", "password", "Mot de passe", ["admin"], False),
            ("account_move", None, "Comptabilité", ["admin", "manager"], False),
        ]
        for table, field, label, roles, self_ok in defaults:
            cur.execute(
                """INSERT INTO sensitive_fields (table_name, field_name, label, allowed_roles, self_access)
                   VALUES (%s,%s,%s,%s,%s)""",
                (table, field, label, roles, self_ok)
            )

    # ──────────── AI PROVIDERS ────────────

    def get_active_ai_provider(self) -> Optional[Dict[str, Any]]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id,name,provider,api_key,model_name,base_url,extra_params FROM ai_providers WHERE is_active=TRUE LIMIT 1"
                    )
                    row = cur.fetchone()
                    if not row:
                        return None
                    return {
                        "id": row[0], "name": row[1], "provider": row[2],
                        "api_key": row[3], "model_name": row[4],
                        "base_url": row[5], "extra_params": row[6] or {}
                    }
        except Exception as e:
            print(f"Error getting active AI provider: {e}")
            return None

    def get_all_ai_providers(self) -> List[Dict[str, Any]]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id,name,provider,model_name,base_url,is_active,extra_params,created_at FROM ai_providers ORDER BY id"
                    )
                    return [
                        {"id": r[0], "name": r[1], "provider": r[2], "model_name": r[3],
                         "base_url": r[4], "is_active": r[5], "extra_params": r[6] or {},
                         "created_at": r[7].isoformat() if r[7] else None}
                        for r in cur.fetchall()
                    ]
        except Exception as e:
            print(f"Error listing AI providers: {e}")
            return []

    def create_ai_provider(self, name: str, provider: str, api_key: str,
                           model_name: str, base_url: str = None,
                           is_active: bool = False, extra_params: dict = None) -> Optional[int]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    if is_active:
                        cur.execute("UPDATE ai_providers SET is_active=FALSE")
                    cur.execute(
                        """INSERT INTO ai_providers (name,provider,api_key,model_name,base_url,is_active,extra_params)
                           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                        (name, provider, api_key, model_name, base_url, is_active,
                         json.dumps(extra_params or {}))
                    )
                    pid = cur.fetchone()[0]
                    conn.commit()
                    return pid
        except Exception as e:
            print(f"Error creating AI provider: {e}")
            return None

    def update_ai_provider(self, provider_id: int, **kwargs) -> bool:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    if kwargs.get("is_active"):
                        cur.execute("UPDATE ai_providers SET is_active=FALSE")
                    fields = []
                    values = []
                    for k, v in kwargs.items():
                        if k == "extra_params":
                            v = json.dumps(v)
                        fields.append(f"{k}=%s")
                        values.append(v)
                    fields.append("updated_at=NOW()")
                    values.append(provider_id)
                    cur.execute(
                        f"UPDATE ai_providers SET {', '.join(fields)} WHERE id=%s",
                        values
                    )
                    conn.commit()
                    return True
        except Exception as e:
            print(f"Error updating AI provider: {e}")
            return False

    def delete_ai_provider(self, provider_id: int) -> bool:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM ai_providers WHERE id=%s", (provider_id,))
                    conn.commit()
                    return True
        except Exception as e:
            print(f"Error deleting AI provider: {e}")
            return False

    def set_active_provider(self, provider_id: int) -> bool:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("UPDATE ai_providers SET is_active=FALSE")
                    cur.execute("UPDATE ai_providers SET is_active=TRUE WHERE id=%s", (provider_id,))
                    conn.commit()
                    return True
        except Exception as e:
            print(f"Error setting active provider: {e}")
            return False

    # ──────────── SECURITY RULES ────────────

    def get_security_rules(self, role: str = None) -> List[Dict[str, Any]]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    if role:
                        cur.execute(
                            "SELECT id,role,resource,action,description FROM security_rules WHERE role=%s ORDER BY role,resource",
                            (role,)
                        )
                    else:
                        cur.execute(
                            "SELECT id,role,resource,action,description FROM security_rules ORDER BY role,resource"
                        )
                    return [
                        {"id": r[0], "role": r[1], "resource": r[2], "action": r[3], "description": r[4]}
                        for r in cur.fetchall()
                    ]
        except Exception as e:
            print(f"Error getting security rules: {e}")
            return []

    def create_security_rule(self, role: str, resource: str, action: str, description: str = "") -> Optional[int]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO security_rules (role,resource,action,description) VALUES (%s,%s,%s,%s) RETURNING id",
                        (role, resource, action, description)
                    )
                    rid = cur.fetchone()[0]
                    conn.commit()
                    return rid
        except Exception as e:
            print(f"Error creating security rule: {e}")
            return None

    def delete_security_rule(self, rule_id: int) -> bool:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM security_rules WHERE id=%s", (rule_id,))
                    conn.commit()
                    return True
        except Exception as e:
            print(f"Error deleting security rule: {e}")
            return False

    def get_sensitive_fields(self) -> List[Dict[str, Any]]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id,table_name,field_name,label,allowed_roles,self_access FROM sensitive_fields ORDER BY table_name"
                    )
                    return [
                        {"id": r[0], "table_name": r[1], "field_name": r[2],
                         "label": r[3], "allowed_roles": r[4] or [], "self_access": r[5]}
                        for r in cur.fetchall()
                    ]
        except Exception as e:
            print(f"Error getting sensitive fields: {e}")
            return []

    def create_sensitive_field(self, table_name: str, field_name: str, label: str,
                               allowed_roles: List[str], self_access: bool = False) -> Optional[int]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sensitive_fields (table_name,field_name,label,allowed_roles,self_access) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                        (table_name, field_name, label, allowed_roles, self_access)
                    )
                    fid = cur.fetchone()[0]
                    conn.commit()
                    return fid
        except Exception as e:
            print(f"Error creating sensitive field: {e}")
            return None

    def delete_sensitive_field(self, field_id: int) -> bool:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM sensitive_fields WHERE id=%s", (field_id,))
                    conn.commit()
                    return True
        except Exception as e:
            print(f"Error deleting sensitive field: {e}")
            return False

    # ──────────── USERS ────────────

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id,name,email,role,password_hash,is_admin,is_active FROM users WHERE email=%s",
                        (email,)
                    )
                    row = cur.fetchone()
                    if not row:
                        return None
                    return {"id": row[0], "name": row[1], "email": row[2], "role": row[3],
                            "password_hash": row[4], "is_admin": row[5], "is_active": row[6]}
        except Exception as e:
            print(f"Error getting user: {e}")
            return None

    def get_user_by_id(self, user_id: int) -> Optional[Dict[str, Any]]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id,name,email,role,password_hash,is_admin,is_active FROM users WHERE id=%s",
                        (user_id,)
                    )
                    row = cur.fetchone()
                    if not row:
                        return None
                    return {"id": row[0], "name": row[1], "email": row[2], "role": row[3],
                            "password_hash": row[4], "is_admin": row[5], "is_active": row[6]}
        except Exception as e:
            print(f"Error getting user by id: {e}")
            return None

    def get_all_users(self) -> List[Dict[str, Any]]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id,name,email,role,is_admin,is_active,created_at FROM users ORDER BY id DESC"
                    )
                    return [
                        {"id": r[0], "name": r[1], "email": r[2], "role": r[3],
                         "is_admin": r[4], "is_active": r[5],
                         "created_at": r[6].isoformat() if r[6] else None}
                        for r in cur.fetchall()
                    ]
        except Exception as e:
            print(f"Error getting all users: {e}")
            return []

    def create_user(self, name: str, email: str, role: str, password_hash: str,
                    is_admin: bool = False) -> bool:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO users (name,email,role,password_hash,is_admin) VALUES (%s,%s,%s,%s,%s)",
                        (name, email, role, password_hash, is_admin)
                    )
                    conn.commit()
                    return True
        except Exception as e:
            print(f"Error creating user: {e}")
            return False

    def update_user(self, user_id: int, **kwargs) -> bool:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    fields = [f"{k}=%s" for k in kwargs]
                    values = list(kwargs.values()) + [user_id]
                    cur.execute(
                        f"UPDATE users SET {', '.join(fields)} WHERE id=%s",
                        values
                    )
                    conn.commit()
                    return True
        except Exception as e:
            print(f"Error updating user: {e}")
            return False

    def delete_user(self, user_id: int) -> bool:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM interactions WHERE user_id=%s", (user_id,))
                    cur.execute("DELETE FROM users WHERE id=%s", (user_id,))
                    conn.commit()
                    return True
        except Exception as e:
            print(f"Error deleting user: {e}")
            return False

    def _ensure_user_exists(self, cursor, user_data: Dict[str, Any]) -> int:
        cursor.execute("SELECT id FROM users WHERE email=%s", (user_data.get("email"),))
        row = cursor.fetchone()
        if row:
            return row[0]
        cursor.execute(
            "INSERT INTO users (name,email,role) VALUES (%s,%s,%s) RETURNING id",
            (user_data.get("name"), user_data.get("email"), user_data.get("role"))
        )
        return cursor.fetchone()[0]

    # ──────────── INTERACTIONS / LOGS ────────────

    def log_interaction(self, user_data: Dict[str, Any], question: str,
                        response: Dict[str, Any]) -> int:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    user_id = self._ensure_user_exists(cur, user_data)
                    query_type = response.get("type", "unknown")
                    error_message = None
                    error_code = None
                    sql_query = None
                    response_text = None

                    if "error" in response:
                        error_message = response["error"].get("message", "Unknown error")
                        error_code = response["error"].get("code", "unknown_error")
                    else:
                        response_text = response.get("response", "")
                        sql_query = response.get("metadata", {}).get("sql_query", "")

                    cur.execute(
                        """INSERT INTO interactions
                           (user_id,question,response,query_type,sql_query,error_message,error_code)
                           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                        (user_id, question, response_text, query_type, sql_query,
                         error_message, error_code)
                    )
                    iid = cur.fetchone()[0]
                    conn.commit()
                    return iid
        except Exception as e:
            print(f"Error logging interaction: {e}")
            return -1

    def get_interactions(self, user_id: int = None, limit: int = 100,
                         query_type: str = None) -> List[Dict[str, Any]]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    conditions = []
                    params = []
                    if user_id:
                        conditions.append("i.user_id=%s")
                        params.append(user_id)
                    if query_type:
                        conditions.append("i.query_type=%s")
                        params.append(query_type)
                    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
                    params.append(limit)
                    cur.execute(
                        f"""SELECT i.id, u.name, u.email, i.question, i.response,
                                   i.query_type, i.error_message, i.created_at
                            FROM interactions i
                            LEFT JOIN users u ON u.id=i.user_id
                            {where}
                            ORDER BY i.created_at DESC LIMIT %s""",
                        params
                    )
                    return [
                        {"id": r[0], "user_name": r[1], "user_email": r[2],
                         "question": r[3], "response": r[4], "query_type": r[5],
                         "error_message": r[6],
                         "created_at": r[7].isoformat() if r[7] else None}
                        for r in cur.fetchall()
                    ]
        except Exception as e:
            print(f"Error getting interactions: {e}")
            return []

    def get_stats(self) -> Dict[str, Any]:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM users")
                    total_users = cur.fetchone()[0]

                    cur.execute("SELECT COUNT(*) FROM interactions WHERE created_at::date=CURRENT_DATE")
                    questions_today = cur.fetchone()[0]

                    cur.execute("SELECT COUNT(*) FROM interactions")
                    total_interactions = cur.fetchone()[0]

                    cur.execute("SELECT COUNT(*) FROM interactions WHERE error_message IS NOT NULL")
                    total_errors = cur.fetchone()[0]

                    cur.execute("""
                        SELECT TO_CHAR(created_at,'YYYY-MM-DD'), COUNT(*)
                        FROM interactions
                        WHERE created_at >= NOW() - INTERVAL '30 days'
                        GROUP BY 1 ORDER BY 1
                    """)
                    daily = cur.fetchall()

                    cur.execute("""
                        SELECT query_type, COUNT(*) FROM interactions GROUP BY query_type
                    """)
                    by_type = dict(cur.fetchall())

                    return {
                        "total_users": total_users,
                        "questions_today": questions_today,
                        "total_interactions": total_interactions,
                        "total_errors": total_errors,
                        "error_rate": round(total_errors / max(total_interactions, 1) * 100, 1),
                        "daily_activity": [{"date": d[0], "count": d[1]} for d in daily],
                        "by_type": by_type
                    }
        except Exception as e:
            print(f"Error getting stats: {e}")
            return {}

    def get_user_interactions(self, user_id=None, limit=100):
        return self.get_interactions(user_id=user_id, limit=limit)
