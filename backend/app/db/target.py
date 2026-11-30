import re
from typing import Any
from sqlalchemy import create_engine, text, inspect
from app.core.config import settings

def get_engine():
    db_url = settings.TARGET_DB_URL
    if db_url.startswith("sqlite:///"):
        db_path = db_url.replace("sqlite:///", "", 1)
        if "mode=" not in db_path:
            sep = "&" if "?" in db_path else "?"
            db_path = f"{db_path}{sep}mode=ro"
        return create_engine(f"sqlite:///{db_path}", connect_args={"uri": True})
    return create_engine(db_url)

def get_dialect_name() -> str:
    db_url = settings.TARGET_DB_URL.lower()
    if db_url.startswith("postgres"):
        return "PostgreSQL"
    elif db_url.startswith("mysql"):
        return "MySQL"
    return "SQLite"

def _strip_comments_and_literals(sql: str) -> str:
    """Remove SQL comments and quoted string literals for safe lexical scanning."""
    no_block_comments = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    no_line_comments = re.sub(r"--[^\n]*", " ", no_block_comments)
    no_single_quotes = re.sub(r"'(?:''|[^'])*'", "''", no_line_comments)
    return no_single_quotes


def validate_sql_safety(query: str) -> None:
    """
    Validates SQL safety using lexical analysis and sqlglot AST parsing when available.
    Ensures only single read-only SELECT / CTE queries are permitted.
    """
    cleaned = query.strip()
    if not cleaned:
        raise ValueError("Security error: Empty query provided.")

    # 1. Strip comments and string literals for defense-in-depth lexical verification
    scrubbed = _strip_comments_and_literals(cleaned).strip()
    scrubbed_no_trailing = scrubbed.rstrip(";").strip()
    if not scrubbed_no_trailing:
        raise ValueError("Security error: Empty query provided.")

    if ";" in scrubbed_no_trailing:
        raise ValueError("Security error: Multiple SQL statements are not allowed against the target database.")

    scrubbed_lower = scrubbed_no_trailing.lower()
    if not re.match(r"^(select|with)\b", scrubbed_lower):
        raise ValueError("Security error: Only read-only SELECT queries are allowed against the target database.")

    forbidden_pattern = re.compile(
        r"\b(drop|delete|insert|update|alter|truncate|grant|revoke|attach|detach|pragma|create|replace\s+into|vacuum|reindex|load_extension)\b",
        re.IGNORECASE,
    )
    match = forbidden_pattern.search(scrubbed_lower)
    if match:
        raise ValueError(
            f"Security error: Forbidden keyword '{match.group(1).upper()}' is not allowed in read-only queries."
        )

    # 2. AST-based syntax tree verification via sqlglot
    try:
        import sqlglot
        from sqlglot import exp

        parsed = [s for s in sqlglot.parse(cleaned, read="sqlite") if s is not None]
        if len(parsed) != 1:
            raise ValueError("Security error: Only a single SQL statement is allowed.")

        statement = parsed[0]
        if not isinstance(statement, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
            raise ValueError(f"Security error: Non-SELECT statement type '{type(statement).__name__}' is forbidden.")

        forbidden_names = (
            "Drop", "Delete", "Insert", "Update", "Alter", "Create",
            "Command", "Pragma", "Attach", "Detach", "Grant", "Commit", "Rollback"
        )
        forbidden_nodes = tuple(
            cls for name in forbidden_names if (cls := getattr(exp, name, None)) is not None
        )
        for node in statement.walk():
            if isinstance(node, forbidden_nodes):
                raise ValueError(f"Security error: Forbidden operation '{type(node).__name__}' detected in query AST.")
    except ImportError:
        pass  # Rely on hardened lexical checks if sqlglot is not installed
    except ValueError:
        raise
    except Exception:
        # Non-standard dialect parsing anomalies still passed hardened lexical + prefix checks above
        pass

def execute_query(query: str) -> list[dict[str, Any]]:
    """Execute read-only SQL query on target DB."""
    validate_sql_safety(query)
        
    engine = get_engine()
    try:
        with engine.connect() as conn:
            result = conn.execute(text(query))
            if result.returns_rows:
                return [dict(row._mapping) for row in result.fetchall()]
            return []
    except Exception as e:
        raise ValueError(f"Database error: {str(e)}")

def get_schema() -> str:
    """Extract table and column definitions for PostgreSQL, MySQL, or SQLite."""
    engine = get_engine()
    try:
        inspector = inspect(engine)
        schema_definitions = []
        for table_name in inspector.get_table_names():
            columns = inspector.get_columns(table_name)
            col_defs = []
            for col in columns:
                col_name = col.get("name")
                col_type = str(col.get("type"))
                nullable = "" if col.get("nullable", True) else " NOT NULL"
                col_defs.append(f"  {col_name} {col_type}{nullable}")
                
            pk_constraint = inspector.get_pk_constraint(table_name)
            pk_cols = pk_constraint.get("constrained_columns", [])
            if pk_cols:
                col_defs.append(f"  PRIMARY KEY ({', '.join(pk_cols)})")
                
            fks = inspector.get_foreign_keys(table_name)
            for fk in fks:
                referred_table = fk.get("referred_table")
                constrained = fk.get("constrained_columns", [])
                referred = fk.get("referred_columns", [])
                if constrained and referred:
                    col_defs.append(f"  FOREIGN KEY ({', '.join(constrained)}) REFERENCES {referred_table}({', '.join(referred)})")
                    
            table_sql = f"CREATE TABLE {table_name} (\n" + ",\n".join(col_defs) + "\n);"
            schema_definitions.append(table_sql)
            
        return "\n\n".join(schema_definitions)
    except Exception as e:
        raise ValueError(f"Schema extraction error: {str(e)}")

def get_db_info() -> dict:
    """Return database dialect and list of tables for frontend status display."""
    try:
        engine = get_engine()
        inspector = inspect(engine)
        return {
            "dialect": get_dialect_name(),
            "tables": inspector.get_table_names(),
            "status": "connected"
        }
    except Exception as e:
        return {
            "dialect": get_dialect_name(),
            "tables": [],
            "status": f"error: {str(e)}"
        }
