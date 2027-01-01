# Cookbook Static Site Generator

A minimalist static site generator for creating a searchable cookbook website from a Paprika Recipe Manager SQLite database.

## Features

- **Static Generation**: Converts your SQLite recipe database into fast, lightweight HTML files.
- **Client-Side Search**: A functional search bar that filters recipes instantly using a JSON index (`search.json`).
- **Agent-Friendly Static Endpoints**: Generates a lightweight catalog (`recipes.json`), full per-recipe JSON (`recipe/<id>.json`), and an agent discovery guide (`llms.txt`).
- **Read-Only REST API & MCP Server**: Serves an FTS5-backed FastAPI REST API (`/api/`) and Streamable HTTP MCP server (`/mcp`) over a normalized SQLite index (`data/cookbook_index.db`).
- **Minimalist Design**: Clean, responsive CSS with zero heavy frameworks.
- **Integration**: Designed to work seamlessly with the `paprika-downloader` project (including synced Paprika categories).

## Prerequisites

- Python 3.10+
- A `recipes.db` file (compatible with the `paprika-downloader` schema)

## Setup

1. **Install uv**:
   Ensure `uv` is installed (e.g., `pip install uv`).

2. **Install Dependencies**:
   ```bash
   uv sync
   ```

3. **Configuration**:
   Create a `.env` file in the root directory and point it to your database:
   ```env
   DB_PATH=/path/to/your/paprika-downloader/recipes.db
   ```

## Usage

### Generate the Site
Run the build script using `uv`:
```bash
uv run build.py
```
The output will be located in the `dist/` directory.

### Preview the Site
Serve the generated site locally:
```bash
uv run python -m http.server -d dist -b 0.0.0.0 8000
```
Then navigate to `http://localhost:8000` in your browser.

## Project Structure

- `build.py`: The main generation script.
- `templates/`: Jinja2 HTML templates for the layout and recipe pages.
- `static/`: CSS and JavaScript for styling and search functionality.
- `dist/`: The generated static website (created after running `build.py`).
