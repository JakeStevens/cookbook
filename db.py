import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

DEFAULT_INDEX_DB_PATH = os.getenv(
    "INDEX_DB_PATH",
    str(Path(__file__).resolve().parent / "data" / "cookbook_index.db"),
)

_SORT_CLAUSES = {
    "name": "r.name COLLATE NOCASE ASC",
    "total_minutes": "CASE WHEN r.total_minutes IS NULL THEN 1 ELSE 0 END ASC, r.total_minutes ASC, r.name COLLATE NOCASE ASC",
    "rating": "r.rating DESC, r.name COLLATE NOCASE ASC",
    "created": "r.created DESC, r.name COLLATE NOCASE ASC",
}

_ALLOWED_SQL_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
}
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    _ALLOWED_SQL_ACTIONS.add(sqlite3.SQLITE_RECURSIVE)


def _open_readonly_connection(db_path: str | None = None) -> sqlite3.Connection:
    path = Path(db_path or DEFAULT_INDEX_DB_PATH).resolve()
    if not path.exists():
        raise FileNotFoundError(
            f"Cookbook index database not found at '{path}'. Run build.py first."
        )
    uri = f"file:{path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _sanitize_fts_query(raw_query: str) -> str:
    """Convert a free-text query into a safe FTS5 MATCH expression."""
    tokens = re.findall(r"[A-Za-z0-9']+", raw_query)
    if not tokens:
        return ""
    # Quote each token and add prefix wildcard for responsive search
    safe_terms = []
    for tok in tokens:
        cleaned = tok.replace('"', "")
        if cleaned:
            safe_terms.append(f'"{cleaned}"*')
    return " AND ".join(safe_terms)


def _row_to_summary(row: sqlite3.Row) -> dict[str, Any]:
    try:
        categories = json.loads(row["categories"]) if row["categories"] else []
    except (ValueError, TypeError):
        categories = []
    return {
        "id": row["id"],
        "name": row["name"],
        "total_time": row["total_time"],
        "total_minutes": row["total_minutes"],
        "rating": row["rating"],
        "on_favorites": bool(row["on_favorites"]),
        "servings": row["servings"],
        "categories": categories,
        "json_url": f"recipe/{row['id']}.json",
        "html_url": f"recipe/{row['id']}.html",
    }


def _row_to_detail(row: sqlite3.Row) -> dict[str, Any]:
    try:
        categories = json.loads(row["categories"]) if row["categories"] else []
    except (ValueError, TypeError):
        categories = []
    ingredients = row["ingredients"] or ""
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "prep_time": row["prep_time"],
        "cook_time": row["cook_time"],
        "total_time": row["total_time"],
        "prep_minutes": row["prep_minutes"],
        "cook_minutes": row["cook_minutes"],
        "total_minutes": row["total_minutes"],
        "servings": row["servings"],
        "rating": row["rating"],
        "on_favorites": bool(row["on_favorites"]),
        "difficulty": row["difficulty"],
        "categories": categories,
        "ingredients": ingredients,
        "ingredients_list": [line.strip() for line in ingredients.splitlines() if line.strip()],
        "directions": row["directions"],
        "notes": row["notes"],
        "nutrition": row["nutrition"],
        "source": row["source"],
        "source_url": row["source_url"],
        "created": row["created"],
        "json_url": f"recipe/{row['id']}.json",
        "html_url": f"recipe/{row['id']}.html",
    }


def search_recipes(
    *,
    db_path: str | None = None,
    query: str | None = None,
    ingredient: str | None = None,
    category: str | None = None,
    max_total_minutes: int | None = None,
    min_rating: int | None = None,
    favorites_only: bool = False,
    sort_by: str = "relevance",
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Search and filter recipes, returning lightweight summaries with total match count."""
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))

    joins: list[str] = []
    where: list[str] = []
    params: list[Any] = []

    fts_expr = _sanitize_fts_query(query) if query and query.strip() else ""
    if fts_expr:
        joins.append("JOIN recipes_fts ON recipes_fts.id = r.id")
        where.append("recipes_fts MATCH ?")
        params.append(fts_expr)

    if ingredient and ingredient.strip():
        terms = [t.strip() for t in ingredient.split(",") if t.strip()]
        for term in terms:
            where.append("LOWER(r.ingredients) LIKE ?")
            params.append(f"%{term.lower()}%")

    if category and category.strip():
        joins.append("JOIN recipe_categories rc ON rc.recipe_id = r.id")
        where.append("LOWER(rc.category_name) = LOWER(?)")
        params.append(category.strip())

    if max_total_minutes is not None:
        where.append("r.total_minutes IS NOT NULL AND r.total_minutes <= ?")
        params.append(int(max_total_minutes))

    if min_rating is not None:
        where.append("r.rating >= ?")
        params.append(int(min_rating))

    if favorites_only:
        where.append("r.on_favorites = 1")

    join_sql = " ".join(joins)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""

    if sort_by == "relevance" and fts_expr:
        order_sql = "bm25(recipes_fts, 10.0, 4.0, 6.0, 2.0, 2.0, 5.0) ASC, r.name COLLATE NOCASE ASC"
    else:
        order_sql = _SORT_CLAUSES.get(sort_by, _SORT_CLAUSES["name"])

    conn = _open_readonly_connection(db_path)
    try:
        total = conn.execute(
            f"SELECT COUNT(DISTINCT r.id) FROM recipes r {join_sql} {where_sql}",
            params,
        ).fetchone()[0]

        rows = conn.execute(
            f"""
            SELECT DISTINCT
                r.id, r.name, r.total_time, r.total_minutes,
                r.rating, r.on_favorites, r.servings, r.categories, r.created
            FROM recipes r
            {join_sql}
            {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()

        return {
            "total": total,
            "count": len(rows),
            "limit": limit,
            "offset": offset,
            "recipes": [_row_to_summary(row) for row in rows],
        }
    finally:
        conn.close()


def get_recipe(recipe_id: str, *, db_path: str | None = None) -> dict[str, Any] | None:
    """Return full details for a single recipe by ID, or None if not found."""
    conn = _open_readonly_connection(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM recipes WHERE id = ?",
            (recipe_id,),
        ).fetchone()
        return _row_to_detail(row) if row else None
    finally:
        conn.close()


def list_categories(*, db_path: str | None = None) -> list[dict[str, Any]]:
    """Return all categories with their recipe counts."""
    conn = _open_readonly_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT c.name, COUNT(rc.recipe_id) AS count
            FROM categories c
            LEFT JOIN recipe_categories rc ON rc.category_name = c.name
            GROUP BY c.name
            ORDER BY count DESC, c.name COLLATE NOCASE ASC
            """
        ).fetchall()
        return [{"name": row["name"], "count": row["count"]} for row in rows]
    finally:
        conn.close()


def get_stats(*, db_path: str | None = None) -> dict[str, Any]:
    """Return high-level cookbook metadata and schema info."""
    conn = _open_readonly_connection(db_path)
    try:
        meta = dict(conn.execute("SELECT key, value FROM metadata").fetchall())
        recipe_count = conn.execute("SELECT COUNT(*) FROM recipes").fetchone()[0]
        category_count = conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]
        return {
            "recipe_count": recipe_count,
            "category_count": category_count,
            "built_at": meta.get("built_at"),
            "tables": ["recipes", "categories", "recipe_categories", "recipes_fts", "metadata"],
        }
    finally:
        conn.close()


def execute_readonly_sql(
    sql: str,
    *,
    db_path: str | None = None,
    max_rows: int = 100,
    timeout_seconds: float = 2.0,
) -> dict[str, Any]:
    """Execute a single read-only SQL SELECT/WITH query against the cookbook index."""
    cleaned = (sql or "").strip()
    if not cleaned:
        raise ValueError("SQL query must not be empty.")

    # Strip a single trailing semicolon, reject multiple statements
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    if ";" in cleaned:
        raise ValueError("Only a single SQL statement is permitted.")

    if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):
        raise ValueError("Only read-only SELECT (or WITH ... SELECT) queries are permitted.")

    max_rows = max(1, min(int(max_rows), 500))
    deadline = time.monotonic() + timeout_seconds

    conn = _open_readonly_connection(db_path)
    try:
        def _authorizer(action, arg1, arg2, dbname, source):
            if action in _ALLOWED_SQL_ACTIONS:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        def _progress():
            if time.monotonic() > deadline:
                return 1
            return 0

        conn.set_authorizer(_authorizer)
        conn.set_progress_handler(_progress, 1000)

        cursor = conn.execute(cleaned)
        columns = [desc[0] for desc in (cursor.description or [])]
        fetched = cursor.fetchmany(max_rows + 1)
        truncated = len(fetched) > max_rows
        rows = [dict(zip(columns, row)) for row in fetched[:max_rows]]

        return {
            "columns": columns,
            "row_count": len(rows),
            "truncated": truncated,
            "rows": rows,
        }
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc).lower():
            raise TimeoutError(f"Query exceeded {timeout_seconds:.1f}s timeout.") from exc
        raise ValueError(f"SQL error: {exc}") from exc
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"SQL error: {exc}") from exc
    finally:
        conn.close()
