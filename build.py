import sqlite3
import os
import re
import json
import shutil
import concurrent.futures
from datetime import datetime, timezone
from jinja2 import Environment, FileSystemLoader
from dotenv import load_dotenv

load_dotenv()

# Configuration
DB_PATH = os.getenv('DB_PATH', 'paprika.sqlite')
OUTPUT_DIR = 'dist'
INDEX_DB_PATH = os.getenv('INDEX_DB_PATH')
TEMPLATE_DIR = 'templates'
STATIC_DIR = 'static'

_UUID_RE = re.compile(
    r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
)


def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def get_default_index_db_path(output_dir):
    if INDEX_DB_PATH:
        return INDEX_DB_PATH
    parent = os.path.dirname(os.path.abspath(output_dir))
    return os.path.join(parent, 'data', 'cookbook_index.db')


def parse_duration_minutes(value):
    """Parse a human-readable duration string like '1 hour 35 minutes' into integer minutes."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minutes = int(round(value))
        return minutes if minutes > 0 else None
    text = str(value).strip().lower()
    if not text:
        return None

    # Handle bare integer string (assumed minutes)
    if re.fullmatch(r'\d+', text):
        minutes = int(text)
        return minutes if minutes > 0 else None

    total = 0.0
    matched = False

    for match in re.finditer(r'(\d+(?:\.\d+)?)\s*(?:-\s*(\d+(?:\.\d+)?)\s*)?(hours?|hrs?|h)\b', text):
        val = float(match.group(2) or match.group(1))
        total += val * 60
        matched = True

    for match in re.finditer(r'(\d+(?:\.\d+)?)\s*(?:-\s*(\d+(?:\.\d+)?)\s*)?(minutes?|mins?|m)\b', text):
        val = float(match.group(2) or match.group(1))
        total += val
        matched = True

    if matched and total > 0:
        return int(round(total))
    return None


def _coerce_positive_int(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = int(value)
        return num if num > 0 else None
    except (ValueError, TypeError):
        return None


def _resolve_categories(raw_categories, category_map):
    if not isinstance(raw_categories, list):
        return []
    resolved = []
    seen = set()
    for item in raw_categories:
        if not item:
            continue
        key = str(item).strip()
        if not key:
            continue
        if category_map and key in category_map:
            name = category_map[key].strip()
        elif not _UUID_RE.match(key):
            name = key
        else:
            continue
        if name and name.lower() not in seen:
            seen.add(name.lower())
            resolved.append(name)
    return resolved


_template_recipe = None


def init_worker(template_dir):
    global _template_recipe
    env = Environment(loader=FileSystemLoader(template_dir), autoescape=True)
    _template_recipe = env.get_template('recipe.html')


def recipe_to_detail_json(recipe):
    return {
        'id': recipe['id'],
        'name': recipe['name'],
        'description': recipe['description'],
        'prep_time': recipe['prep_time'],
        'cook_time': recipe['cook_time'],
        'total_time': recipe['total_time'],
        'prep_minutes': recipe['prep_minutes'],
        'cook_minutes': recipe['cook_minutes'],
        'total_minutes': recipe['total_minutes'],
        'servings': recipe['servings'],
        'rating': recipe['rating'],
        'on_favorites': recipe['on_favorites'],
        'difficulty': recipe['difficulty'],
        'categories': recipe['categories'],
        'ingredients': recipe['ingredients'],
        'ingredients_list': recipe['ingredients_list'],
        'directions': recipe['directions'],
        'notes': recipe['notes'],
        'nutrition': recipe['nutrition'],
        'source': recipe['source'],
        'source_url': recipe['source_url'],
        'created': recipe['created'],
        'html_url': f"recipe/{recipe['id']}.html",
    }


def recipe_to_summary_json(recipe):
    return {
        'id': recipe['id'],
        'name': recipe['name'],
        'total_time': recipe['total_time'],
        'total_minutes': recipe['total_minutes'],
        'rating': recipe['rating'],
        'on_favorites': recipe['on_favorites'],
        'servings': recipe['servings'],
        'categories': recipe['categories'],
        'json_url': f"recipe/{recipe['id']}.json",
    }


def process_recipe_task(recipe, output_dir):
    html_path = os.path.join(output_dir, 'recipe', f"{recipe['id']}.html")
    with open(html_path, 'w', encoding='utf-8') as f:
        f.write(_template_recipe.render(recipe=recipe, root_path='../'))

    json_path = os.path.join(output_dir, 'recipe', f"{recipe['id']}.json")
    with open(json_path, 'w', encoding='utf-8') as f:
        json.dump(recipe_to_detail_json(recipe), f, ensure_ascii=False)


def process_batch_task(recipes_batch, output_dir):
    for recipe in recipes_batch:
        process_recipe_task(recipe, output_dir)


def transform_recipe(row, category_map=None):
    try:
        data = json.loads(row['data'])
        if not isinstance(data, dict):
            data = {}
    except (ValueError, TypeError):
        data = {}

    prep_time = data.get('prep_time') or ''
    cook_time = data.get('cook_time') or ''
    total_time = data.get('total_time') or ''

    prep_minutes = _coerce_positive_int(data.get('prep_minutes')) or parse_duration_minutes(prep_time)
    cook_minutes = _coerce_positive_int(data.get('cook_minutes')) or parse_duration_minutes(cook_time)
    total_minutes = _coerce_positive_int(data.get('total_minutes')) or parse_duration_minutes(total_time)
    if total_minutes is None and (prep_minutes is not None or cook_minutes is not None):
        total_minutes = (prep_minutes or 0) + (cook_minutes or 0)

    ingredients = data.get('ingredients') or ''
    ingredients_list = [line.strip() for line in ingredients.splitlines() if line.strip()]

    try:
        rating = int(data.get('rating') or 0)
    except (ValueError, TypeError):
        rating = 0

    categories = _resolve_categories(data.get('categories'), category_map)

    return {
        'id': row['uid'],
        'name': row['name'] or 'Untitled Recipe',
        'description': data.get('description') or '',
        'prep_time': prep_time,
        'cook_time': cook_time,
        'total_time': total_time,
        'prep_minutes': prep_minutes,
        'cook_minutes': cook_minutes,
        'total_minutes': total_minutes,
        'servings': data.get('servings') or '',
        'rating': rating,
        'on_favorites': bool(data.get('on_favorites', False)),
        'difficulty': data.get('difficulty') or '',
        'categories': categories,
        'ingredients': ingredients,
        'ingredients_list': ingredients_list,
        'directions': data.get('directions') or '',
        'notes': data.get('notes') or '',
        'nutrition': data.get('nutritional_info') or data.get('nutrition') or '',
        'source': data.get('source') or '',
        'source_url': data.get('source_url') or '',
        'created': data.get('created') or '',
    }


def load_category_map(conn):
    """Load Paprika category UID -> name mapping if the categories table exists."""
    try:
        rows = conn.execute('SELECT uid, name FROM categories').fetchall()
        return {row['uid']: (row['name'] or '').strip() for row in rows if row['uid'] and row['name']}
    except sqlite3.OperationalError:
        return {}


def build_index_db(recipes, index_db_path, built_at):
    """Build a normalized, FTS5-indexed read-only SQLite database atomically."""
    parent_dir = os.path.dirname(os.path.abspath(index_db_path))
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path = f"{index_db_path}.tmp"
    if os.path.exists(tmp_path):
        os.unlink(tmp_path)

    conn = sqlite3.connect(tmp_path)
    try:
        conn.execute('PRAGMA journal_mode=DELETE')
        conn.execute('PRAGMA foreign_keys=ON')
        conn.executescript("""
            CREATE TABLE metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE recipes (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                prep_time TEXT NOT NULL DEFAULT '',
                cook_time TEXT NOT NULL DEFAULT '',
                total_time TEXT NOT NULL DEFAULT '',
                prep_minutes INTEGER,
                cook_minutes INTEGER,
                total_minutes INTEGER,
                servings TEXT NOT NULL DEFAULT '',
                rating INTEGER NOT NULL DEFAULT 0,
                on_favorites INTEGER NOT NULL DEFAULT 0,
                difficulty TEXT NOT NULL DEFAULT '',
                categories TEXT NOT NULL DEFAULT '[]',
                categories_text TEXT NOT NULL DEFAULT '',
                ingredients TEXT NOT NULL DEFAULT '',
                directions TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                nutrition TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL DEFAULT '',
                created TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE categories (
                name TEXT PRIMARY KEY
            );

            CREATE TABLE recipe_categories (
                recipe_id TEXT NOT NULL,
                category_name TEXT NOT NULL,
                PRIMARY KEY (recipe_id, category_name),
                FOREIGN KEY (recipe_id) REFERENCES recipes(id),
                FOREIGN KEY (category_name) REFERENCES categories(name)
            );

            CREATE VIRTUAL TABLE recipes_fts USING fts5(
                id UNINDEXED,
                name,
                description,
                ingredients,
                directions,
                notes,
                categories_text,
                tokenize='porter unicode61'
            );

            CREATE INDEX idx_recipes_total_minutes ON recipes(total_minutes);
            CREATE INDEX idx_recipes_rating ON recipes(rating);
            CREATE INDEX idx_recipes_on_favorites ON recipes(on_favorites);
            CREATE INDEX idx_recipe_categories_category ON recipe_categories(category_name);
        """)

        conn.executemany(
            'INSERT INTO metadata (key, value) VALUES (?, ?)',
            [
                ('built_at', built_at),
                ('recipe_count', str(len(recipes))),
            ],
        )

        all_categories = sorted({cat for r in recipes for cat in r['categories']})
        conn.executemany(
            'INSERT OR IGNORE INTO categories (name) VALUES (?)',
            [(cat,) for cat in all_categories],
        )

        for r in recipes:
            cats_json = json.dumps(r['categories'], ensure_ascii=False)
            cats_text = ', '.join(r['categories'])
            conn.execute(
                """
                INSERT INTO recipes (
                    id, name, description, prep_time, cook_time, total_time,
                    prep_minutes, cook_minutes, total_minutes, servings, rating,
                    on_favorites, difficulty, categories, categories_text,
                    ingredients, directions, notes, nutrition, source, source_url, created
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r['id'], r['name'], r['description'], r['prep_time'], r['cook_time'],
                    r['total_time'], r['prep_minutes'], r['cook_minutes'], r['total_minutes'],
                    r['servings'], r['rating'], int(r['on_favorites']), r['difficulty'],
                    cats_json, cats_text, r['ingredients'], r['directions'], r['notes'],
                    r['nutrition'], r['source'], r['source_url'], r['created'],
                ),
            )
            conn.execute(
                """
                INSERT INTO recipes_fts (
                    id, name, description, ingredients, directions, notes, categories_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r['id'], r['name'], r['description'], r['ingredients'],
                    r['directions'], r['notes'], cats_text,
                ),
            )
            if r['categories']:
                conn.executemany(
                    'INSERT OR IGNORE INTO recipe_categories (recipe_id, category_name) VALUES (?, ?)',
                    [(r['id'], cat) for cat in r['categories']],
                )

        conn.commit()
    finally:
        conn.close()

    os.replace(tmp_path, index_db_path)


def generate_llms_txt(recipes, categories, built_at):
    cat_list = ', '.join(categories) if categories else 'None'
    return f"""# Cookbook

> Personal recipe database synced from Paprika ({len(recipes)} active recipes, updated {built_at}).
> Available as a static website, static JSON files, a read-only REST API, and an MCP server.

## MCP Server (Recommended for AI Agents)

- Endpoint: `/mcp` (Streamable HTTP)
- Tools:
  - `search_recipes(query, ingredient, category, max_total_minutes, min_rating, favorites_only, limit)` — Full-text + structured search across recipes.
  - `get_recipe(recipe_id)` — Fetch full recipe details (ingredients, directions, notes, timings, nutrition, source URL).
  - `list_recipes(category, sort_by, limit, offset)` — List lightweight recipe summaries sorted by `name`, `total_minutes`, `rating`, or `created`.
  - `list_categories()` — List all recipe categories with recipe counts.
  - `query_recipes_sql(sql)` — Execute a read-only SQL `SELECT` query against the normalized SQLite index (`recipes`, `categories`, `recipe_categories`, `recipes_fts`).

## REST API (Read-Only)

- `GET /api/recipes` — Search and filter lightweight recipe summaries. Query params: `q`, `ingredient`, `category`, `max_total_minutes`, `min_rating`, `favorites_only`, `sort_by`, `limit`, `offset`.
- `GET /api/recipes/{{id}}` — Full structured recipe JSON.
- `GET /api/categories` — All categories with counts.
- `GET /api/stats` — Cookbook statistics (recipe count, category count, build timestamp).
- `POST /api/query` — Execute a read-only SQL `SELECT` query (`{{"sql": "SELECT ..."}}`).
- `GET /api/docs` / `GET /api/openapi.json` — Interactive OpenAPI documentation and schema.

## Static Endpoints (No Backend Required)

- `GET /recipes.json` — Lightweight catalog of all recipes (`id`, `name`, `total_time`, `total_minutes`, `rating`, `on_favorites`, `servings`, `categories`, `json_url`).
- `GET /recipe/{{id}}.json` — Full structured recipe JSON including `ingredients`, `ingredients_list`, `directions`, `notes`, `nutrition`, `source_url`.
- `GET /recipe/{{id}}.html` — Visual HTML recipe page.

## Categories

{cat_list}
"""


def build(index_db_path=None):
    built_at = datetime.now(timezone.utc).isoformat()

    # 1. Setup Output Directory
    if not os.path.exists(OUTPUT_DIR):
        os.makedirs(os.path.join(OUTPUT_DIR, 'recipe'))
    else:
        # Clear directory contents instead of deleting the directory itself
        # to preserve volume mounts.
        for item in os.listdir(OUTPUT_DIR):
            item_path = os.path.join(OUTPUT_DIR, item)
            if os.path.isfile(item_path) or os.path.islink(item_path):
                os.unlink(item_path)
            elif os.path.isdir(item_path):
                shutil.rmtree(item_path)
        os.makedirs(os.path.join(OUTPUT_DIR, 'recipe'))

    # 2. Copy Static Assets
    shutil.copytree(STATIC_DIR, os.path.join(OUTPUT_DIR, 'static'))

    # 3. Setup Jinja2
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=True)

    # 4. Fetch Data
    conn = get_db_connection()
    category_map = load_category_map(conn)
    # Using the schema from paprika-downloader/recipes.db
    recipes_query = conn.execute('SELECT name, uid, data FROM recipes').fetchall()
    conn.close()

    # Transform data for templates, excluding trashed recipes
    recipes = []
    for row in recipes_query:
        try:
            data = json.loads(row['data'])
            if not isinstance(data, dict):
                data = {}
        except (ValueError, TypeError):
            data = {}
        if data.get('in_trash'):
            continue
        recipes.append(transform_recipe(row, category_map=category_map))

    # 5. Render Index
    template_index = env.get_template('index.html')
    with open(os.path.join(OUTPUT_DIR, 'index.html'), 'w', encoding='utf-8') as f:
        f.write(template_index.render(recipes=recipes, root_path=''))

    # 6. Render Individual Recipes (HTML + per-recipe JSON)
    # Use ProcessPoolExecutor for CPU-bound rendering (Jinja2)
    # ThreadPoolExecutor was tested and found slower due to GIL contention.
    batch_size = 100
    with concurrent.futures.ProcessPoolExecutor(initializer=init_worker, initargs=(TEMPLATE_DIR,)) as executor:
        futures = [
            executor.submit(process_batch_task, recipes[i:i + batch_size], OUTPUT_DIR)
            for i in range(0, len(recipes), batch_size)
        ]
        for future in concurrent.futures.as_completed(futures):
            future.result()

    # 7. Generate Search Index (used by static/search.js)
    search_index = [
        {'id': r['id'], 'title': r['name'], 'total_time': r['total_time']}
        for r in recipes
    ]
    with open(os.path.join(OUTPUT_DIR, 'search.json'), 'w', encoding='utf-8') as f:
        json.dump(search_index, f, ensure_ascii=False)

    # 8. Generate Lightweight Agent Catalog (recipes.json) & Discovery File (llms.txt)
    categories = sorted({cat for r in recipes for cat in r['categories']})
    catalog = {
        'count': len(recipes),
        'generated_at': built_at,
        'categories': categories,
        'recipes': [recipe_to_summary_json(r) for r in recipes],
    }
    with open(os.path.join(OUTPUT_DIR, 'recipes.json'), 'w', encoding='utf-8') as f:
        json.dump(catalog, f, ensure_ascii=False)

    with open(os.path.join(OUTPUT_DIR, 'llms.txt'), 'w', encoding='utf-8') as f:
        f.write(generate_llms_txt(recipes, categories, built_at))

    # 9. Build Normalized FTS5 SQLite Index for API & MCP Server
    target_index_db = index_db_path or get_default_index_db_path(OUTPUT_DIR)
    build_index_db(recipes, target_index_db, built_at)

    print(
        f"Successfully generated site in '{OUTPUT_DIR}' and index DB at '{target_index_db}' "
        f"with {len(recipes)} recipes."
    )


if __name__ == "__main__":
    if not os.path.exists(DB_PATH):
        print(f"Error: Database '{DB_PATH}' not found. Run seed_db.py first.")
    else:
        build()
