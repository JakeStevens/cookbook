import contextlib
import os
import sys
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field

import db

SortOption = Literal["relevance", "name", "total_minutes", "rating", "created"]
ListSortOption = Literal["name", "total_minutes", "rating", "created"]


class SQLQueryRequest(BaseModel):
    sql: str = Field(..., description="A single read-only SQL SELECT or WITH query.")
    max_rows: int = Field(100, ge=1, le=500, description="Maximum number of rows to return.")


def create_mcp_server(db_path: str | None = None) -> MCPServer:
    """Create the read-only Cookbook MCP server."""
    mcp = MCPServer(
        name="cookbook",
        title="Personal Cookbook",
        description="Read-only access to the personal Paprika recipe database with full-text search, filters, and SQL querying.",
        instructions=(
            "Use search_recipes or list_recipes to discover recipes (these return lightweight summaries), "
            "then call get_recipe(recipe_id) to fetch full ingredients, directions, and notes. "
            "Use list_categories to see available category names, or query_recipes_sql for custom read-only SQL queries "
            "against tables: recipes, categories, recipe_categories, recipes_fts."
        ),
    )

    @mcp.tool()
    def search_recipes(
        query: str | None = None,
        ingredient: str | None = None,
        category: str | None = None,
        max_total_minutes: int | None = None,
        min_rating: int | None = None,
        favorites_only: bool = False,
        sort_by: SortOption = "relevance",
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search and filter recipes, returning lightweight summaries.

        Args:
            query: Full-text search across title, description, ingredients, directions, notes, and categories.
            ingredient: Comma-separated required ingredients (e.g., "chicken, garlic").
            category: Exact category name (case-insensitive). Call list_categories() to see valid names.
            max_total_minutes: Maximum total cooking + prep time in minutes.
            min_rating: Minimum star rating (0-5).
            favorites_only: If true, only return favorited recipes.
            sort_by: One of relevance, name, total_minutes, rating, created.
            limit: Maximum summaries to return (1-200, default 20).
            offset: Pagination offset.
        """
        return db.search_recipes(
            db_path=db_path,
            query=query,
            ingredient=ingredient,
            category=category,
            max_total_minutes=max_total_minutes,
            min_rating=min_rating,
            favorites_only=favorites_only,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )

    @mcp.tool()
    def get_recipe(recipe_id: str) -> dict[str, Any]:
        """Fetch full details for a single recipe by its ID (ingredients, directions, notes, timings, nutrition, source)."""
        recipe = db.get_recipe(recipe_id, db_path=db_path)
        if not recipe:
            raise ValueError(f"Recipe not found: {recipe_id}")
        return recipe

    @mcp.tool()
    def list_recipes(
        category: str | None = None,
        sort_by: ListSortOption = "name",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """List lightweight recipe summaries with optional category filtering and sorting."""
        return db.search_recipes(
            db_path=db_path,
            category=category,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )

    @mcp.tool()
    def list_categories() -> list[dict[str, Any]]:
        """List all recipe categories along with the number of recipes in each category."""
        return db.list_categories(db_path=db_path)

    @mcp.tool()
    def query_recipes_sql(sql: str, max_rows: int = 100) -> dict[str, Any]:
        """Run a read-only SQL SELECT query against the normalized cookbook SQLite index.

        Available tables:
        - recipes(id, name, description, prep_time, cook_time, total_time, prep_minutes, cook_minutes, total_minutes, servings, rating, on_favorites, difficulty, categories, categories_text, ingredients, directions, notes, nutrition, source, source_url, created)
        - categories(name)
        - recipe_categories(recipe_id, category_name)
        - recipes_fts(id, name, description, ingredients, directions, notes, categories_text)
        """
        return db.execute_readonly_sql(sql, db_path=db_path, max_rows=max_rows)

    return mcp


def create_app(db_path: str | None = None) -> FastAPI:
    """Create the combined FastAPI REST API + Streamable HTTP MCP application."""
    mcp = create_mcp_server(db_path=db_path)

    # Bound on the private Tailscale interface via Nginx; allow dynamic Tailscale hosts/IPs.
    mcp_app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with mcp.session_manager.run():
            yield

    app = FastAPI(
        title="Cookbook API",
        description="Read-only REST API and MCP server for querying the personal Paprika cookbook database.",
        version="1.0.0",
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    def health():
        try:
            stats = db.get_stats(db_path=db_path)
            return {"status": "ok", **stats}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail=str(exc))

    @app.get("/api/stats")
    def stats():
        try:
            return db.get_stats(db_path=db_path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail=str(exc))

    @app.get("/api/categories")
    def categories():
        try:
            cats = db.list_categories(db_path=db_path)
            return {"count": len(cats), "categories": cats}
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail=str(exc))

    @app.get("/api/recipes")
    def recipes(
        q: str | None = Query(None, description="Full-text search query"),
        ingredient: str | None = Query(None, description="Comma-separated required ingredients"),
        category: str | None = Query(None, description="Category name (case-insensitive)"),
        max_total_minutes: int | None = Query(None, ge=1, description="Max total time in minutes"),
        min_rating: int | None = Query(None, ge=0, le=5, description="Minimum star rating"),
        favorites_only: bool = Query(False, description="Only return favorited recipes"),
        sort_by: SortOption = Query("relevance", description="Sort order"),
        limit: int = Query(20, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ):
        try:
            return db.search_recipes(
                db_path=db_path,
                query=q,
                ingredient=ingredient,
                category=category,
                max_total_minutes=max_total_minutes,
                min_rating=min_rating,
                favorites_only=favorites_only,
                sort_by=sort_by,
                limit=limit,
                offset=offset,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail=str(exc))

    @app.get("/api/recipes/{recipe_id}")
    def recipe_detail(recipe_id: str):
        try:
            recipe = db.get_recipe(recipe_id, db_path=db_path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        if not recipe:
            raise HTTPException(status_code=404, detail="Recipe not found")
        return recipe

    @app.post("/api/query")
    def query_sql(payload: SQLQueryRequest):
        try:
            return db.execute_readonly_sql(
                payload.sql,
                db_path=db_path,
                max_rows=payload.max_rows,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        except TimeoutError as exc:
            raise HTTPException(status_code=408, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # Mount MCP Streamable HTTP endpoint at /mcp (without trailing-slash 307 redirect)
    app.mount("/", mcp_app)
    return app


app = create_app()


if __name__ == "__main__":
    if "--stdio" in sys.argv:
        import anyio

        anyio.run(create_mcp_server().run_stdio_async)
    else:
        import uvicorn

        host = os.getenv("HOST", "0.0.0.0")
        port = int(os.getenv("PORT", "5000"))
        uvicorn.run("server:app", host=host, port=port)
