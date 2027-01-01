import json
import sqlite3
import pytest
from fastapi.testclient import TestClient

import build
import db
from server import create_app


@pytest.fixture
def sample_built_site(tmp_path, monkeypatch):
    source_db = tmp_path / "recipes.db"
    conn = sqlite3.connect(source_db)
    conn.execute("CREATE TABLE recipes (name TEXT, uid TEXT, data TEXT)")
    conn.execute("CREATE TABLE categories (uid TEXT PRIMARY KEY, name TEXT, parent_uid TEXT, order_flag INTEGER)")

    conn.executemany(
        "INSERT INTO categories (uid, name, parent_uid, order_flag) VALUES (?, ?, ?, ?)",
        [
            ("01A2C4EF-0001-0001-0001-000000000001", "Weeknight", None, 1),
            ("01A2C4EF-0001-0001-0001-000000000002", "Chicken", None, 2),
            ("01A2C4EF-0001-0001-0001-000000000003", "Vegetarian ", None, 3),
            ("01A2C4EF-0001-0001-0001-000000000004", "Vegetarian", None, 4),
        ],
    )

    recipes = [
        (
            "Garlic Lemon Chicken",
            "rec-chicken",
            {
                "description": "Fast skillet chicken with bright lemon.",
                "prep_time": "10 min",
                "cook_time": "20 minutes",
                "total_time": "30 min",
                "total_minutes": 30,
                "servings": "4",
                "rating": 5,
                "on_favorites": True,
                "difficulty": "Easy",
                "categories": [
                    "01A2C4EF-0001-0001-0001-000000000001",
                    "01A2C4EF-0001-0001-0001-000000000002",
                ],
                "ingredients": "2 lbs chicken thighs\n4 cloves garlic\n1 lemon",
                "directions": "Sear chicken until golden.\nAdd garlic and lemon juice.",
                "notes": "Great with rice.",
                "nutritional_info": "Calories: 420",
                "source": "Test Kitchen",
                "source_url": "https://example.com/chicken",
                "created": "2026-01-10 12:00:00",
            },
        ),
        (
            "Slow Roasted Chickpea Stew",
            "rec-stew",
            {
                "description": "Hearty vegetarian stew.",
                "prep_time": "15m",
                "cook_time": "1 hour 30 minutes",
                "total_time": "",
                "servings": "6",
                "rating": 4,
                "on_favorites": False,
                "categories": [
                    "01A2C4EF-0001-0001-0001-000000000003",
                    "01A2C4EF-0001-0001-0001-000000000004",
                ],
                "ingredients": "2 cans chickpeas\n1 onion\n3 cloves garlic\n2 cups tomatoes",
                "directions": "Simmer everything slowly.",
                "notes": "",
                "created": "2026-02-01 18:00:00",
            },
        ),
        (
            "Trashed Recipe",
            "rec-trash",
            {
                "in_trash": True,
                "ingredients": "nothing",
                "directions": "skip me",
            },
        ),
    ]

    for name, uid, payload in recipes:
        conn.execute(
            "INSERT INTO recipes (name, uid, data) VALUES (?, ?, ?)",
            (name, uid, json.dumps(payload)),
        )
    conn.commit()
    conn.close()

    output_dir = tmp_path / "dist"
    index_db_path = tmp_path / "data" / "cookbook_index.db"

    monkeypatch.setattr(build, "DB_PATH", str(source_db))
    monkeypatch.setattr(build, "OUTPUT_DIR", str(output_dir))
    monkeypatch.setattr(build, "INDEX_DB_PATH", None)
    build.build(index_db_path=str(index_db_path))

    return {
        "output_dir": output_dir,
        "index_db_path": str(index_db_path),
    }


def test_parse_duration_minutes():
    assert build.parse_duration_minutes("30m") == 30
    assert build.parse_duration_minutes("1 hr") == 60
    assert build.parse_duration_minutes("1 hour 35 minutes") == 95
    assert build.parse_duration_minutes("1.5 hours") == 90
    assert build.parse_duration_minutes("25-30 mins") == 30
    assert build.parse_duration_minutes("") is None
    assert build.parse_duration_minutes(None) is None


def test_static_agent_artifacts(sample_built_site):
    out = sample_built_site["output_dir"]

    # Lightweight recipes.json
    catalog = json.loads((out / "recipes.json").read_text())
    assert catalog["count"] == 2
    assert catalog["categories"] == ["Chicken", "Vegetarian", "Weeknight"]

    by_id = {r["id"]: r for r in catalog["recipes"]}
    assert set(by_id.keys()) == {"rec-chicken", "rec-stew"}

    chicken = by_id["rec-chicken"]
    assert chicken["name"] == "Garlic Lemon Chicken"
    assert chicken["total_minutes"] == 30
    assert chicken["rating"] == 5
    assert chicken["on_favorites"] is True
    assert chicken["categories"] == ["Weeknight", "Chicken"]
    assert chicken["json_url"] == "recipe/rec-chicken.json"
    # Keep recipes.json lightweight: no bulky fields
    assert "ingredients" not in chicken
    assert "directions" not in chicken
    assert "description" not in chicken
    assert "notes" not in chicken

    # Derived total_minutes (15m + 90m = 105m) & deduplicated category
    stew = by_id["rec-stew"]
    assert stew["total_minutes"] == 105
    assert stew["categories"] == ["Vegetarian"]

    # Full per-recipe JSON
    detail = json.loads((out / "recipe" / "rec-chicken.json").read_text())
    assert detail["ingredients_list"] == ["2 lbs chicken thighs", "4 cloves garlic", "1 lemon"]
    assert detail["directions"].startswith("Sear chicken")
    assert detail["nutrition"] == "Calories: 420"
    assert detail["source_url"] == "https://example.com/chicken"

    # llms.txt discovery file
    llms = (out / "llms.txt").read_text()
    assert "/recipes.json" in llms
    assert "/mcp" in llms
    assert "/api/recipes" in llms
    assert "Weeknight" in llms


def test_rest_api_endpoints(sample_built_site):
    app = create_app(db_path=sample_built_site["index_db_path"])
    with TestClient(app) as client:
        # Health & stats
        r = client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["recipe_count"] == 2

        # Categories
        r = client.get("/api/categories")
        assert r.status_code == 200
        cat_names = {c["name"] for c in r.json()["categories"]}
        assert cat_names == {"Weeknight", "Chicken", "Vegetarian"}

        # FTS search (porter stemming: "tomato" matches "tomatoes")
        r = client.get("/api/recipes", params={"q": "tomato"})
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 1
        assert body["recipes"][0]["id"] == "rec-stew"

        # Multi-ingredient + max_total_minutes + favorites filter
        r = client.get(
            "/api/recipes",
            params={
                "ingredient": "chicken, garlic",
                "max_total_minutes": 45,
                "favorites_only": "true",
            },
        )
        assert r.status_code == 200
        assert [rec["id"] for rec in r.json()["recipes"]] == ["rec-chicken"]

        # Category filter (case-insensitive)
        r = client.get("/api/recipes", params={"category": "vegetarian"})
        assert r.status_code == 200
        assert [rec["id"] for rec in r.json()["recipes"]] == ["rec-stew"]

        # Single recipe detail & 404
        r = client.get("/api/recipes/rec-chicken")
        assert r.status_code == 200
        assert len(r.json()["ingredients_list"]) == 3

        assert client.get("/api/recipes/does-not-exist").status_code == 404

        # Read-only SQL query
        r = client.post(
            "/api/query",
            json={"sql": "SELECT id, total_minutes FROM recipes ORDER BY total_minutes ASC"},
        )
        assert r.status_code == 200
        assert r.json()["rows"] == [
            {"id": "rec-chicken", "total_minutes": 30},
            {"id": "rec-stew", "total_minutes": 105},
        ]

        # SQL safety rejections
        for bad_sql in [
            "DELETE FROM recipes",
            "DROP TABLE recipes",
            "INSERT INTO categories VALUES ('Hack')",
            "PRAGMA table_info(recipes)",
            "SELECT * FROM recipes; DROP TABLE recipes",
            "ATTACH DATABASE ':memory:' AS m",
        ]:
            resp = client.post("/api/query", json={"sql": bad_sql})
            assert resp.status_code == 400, f"Expected 400 for {bad_sql}, got {resp.status_code}"


def test_mcp_streamable_http(sample_built_site):
    app = create_app(db_path=sample_built_site["index_db_path"])
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    with TestClient(app) as client:
        # 1. Initialize handshake directly on /mcp (no 307 redirect)
        init_resp = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
            follow_redirects=False,
        )
        assert init_resp.status_code == 200
        init_data = init_resp.json()
        assert init_data["result"]["serverInfo"]["name"] == "cookbook"

        # 2. List tools
        list_resp = client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert list_resp.status_code == 200
        tool_names = {t["name"] for t in list_resp.json()["result"]["tools"]}
        assert tool_names == {
            "search_recipes",
            "get_recipe",
            "list_recipes",
            "list_categories",
            "query_recipes_sql",
        }

        # 3. Call search_recipes tool
        call_resp = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "search_recipes",
                    "arguments": {"query": "chicken", "max_total_minutes": 45},
                },
            },
        )
        assert call_resp.status_code == 200
        result = call_resp.json()["result"]
        assert not result.get("isError", False)
        text_payload = json.loads(result["content"][0]["text"])
        assert text_payload["total"] == 1
        assert text_payload["recipes"][0]["id"] == "rec-chicken"

        # 4. Call get_recipe tool
        get_resp = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "get_recipe",
                    "arguments": {"recipe_id": "rec-chicken"},
                },
            },
        )
        assert get_resp.status_code == 200
        detail = json.loads(get_resp.json()["result"]["content"][0]["text"])
        assert detail["name"] == "Garlic Lemon Chicken"
        assert "2 lbs chicken thighs" in detail["ingredients_list"]
