import pytest
from app.db.target import validate_sql_safety, execute_query

def test_safe_queries():
    # Should not raise exception
    validate_sql_safety("SELECT * FROM customers;")
    validate_sql_safety("SELECT id, name FROM products WHERE price > 10.0;")
    validate_sql_safety("WITH cte AS (SELECT 1 AS x) SELECT * FROM cte;")
    validate_sql_safety("SELECT * FROM products WHERE name = 'drop table update';")
    validate_sql_safety("/* read-only */ SELECT COUNT(*) FROM orders;")

def test_blocked_mutating_queries():
    blocked_statements = [
        "",
        "   ",
        "DROP TABLE customers;",
        "DELETE FROM orders WHERE id = 1;",
        "UPDATE products SET price = 0;",
        "ALTER TABLE users ADD COLUMN is_admin BOOLEAN;",
        "INSERT INTO customers (id) VALUES (1);",
        "TRUNCATE TABLE logs;",
        "GRANT ALL PRIVILEGES ON DATABASE target TO user;",
        "PRAGMA table_info(customers);",
        "ATTACH DATABASE 'other.db' AS other;",
        "CREATE TABLE hacked (id INTEGER);",
        "/* stealth */ DELETE FROM orders;",
    ]
    for stmt in blocked_statements:
        with pytest.raises(ValueError, match="Security error"):
            validate_sql_safety(stmt)

def test_stacked_injection():
    with pytest.raises(ValueError, match="Security error"):
        validate_sql_safety("SELECT * FROM customers; DROP TABLE orders;")
    with pytest.raises(ValueError, match="Security error"):
        validate_sql_safety("SELECT * FROM customers;DROP TABLE orders;")

