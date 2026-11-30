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


def test_replace_string_function_allowed():
    validate_sql_safety("SELECT REPLACE(name, 'a', 'b') FROM products;")
    validate_sql_safety("SELECT REPLACE(REPLACE(name, 'x', 'y'), 'z', '') FROM products;")


def test_replace_mutating_statements_blocked():
    for stmt in [
        "REPLACE INTO customers (id, name) VALUES (1, 'x');",
        "INSERT OR REPLACE INTO customers (id, name) VALUES (1, 'x');",
        "WITH cte AS (SELECT 1) REPLACE INTO customers SELECT * FROM cte;",
    ]:
        with pytest.raises(ValueError, match="Security error"):
            validate_sql_safety(stmt)


def test_intersect_and_except_allowed():
    validate_sql_safety("SELECT country FROM singer WHERE age > 40 INTERSECT SELECT country FROM singer WHERE age < 30;")
    validate_sql_safety("SELECT name FROM stadium EXCEPT SELECT name FROM concert;")


def test_intersect_except_with_hidden_writes_blocked():
    for stmt in [
        "SELECT country FROM singer INTERSECT SELECT country FROM singer; DROP TABLE singer;",
        "SELECT name FROM stadium EXCEPT DELETE FROM stadium;",
        "WITH cte AS (DELETE FROM orders) SELECT * FROM cte INTERSECT SELECT 1;",
        "WITH cte AS (INSERT INTO orders VALUES (1)) SELECT 1 EXCEPT SELECT * FROM cte;",
    ]:
        with pytest.raises(ValueError, match="Security error"):
            validate_sql_safety(stmt)

