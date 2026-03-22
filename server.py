"""MCP server for OpenCinema — London cinema listings from SQLite DB."""
import json
import os
import sqlite3
from datetime import date

from mcp.server.fastmcp import FastMCP

port = int(os.environ.get("PORT", "8080"))
mcp = FastMCP("opencinema", port=port, host="0.0.0.0", stateless_http=True, json_response=True)

DB_PATH = os.environ.get("CINEMA_DB_PATH", "/tmp/cinema.db")
DATA_BUCKET = os.environ.get("DATA_BUCKET", "")


def _ensure_db():
    if DATA_BUCKET and not os.path.exists(DB_PATH):
        import boto3
        boto3.client("s3").download_file(DATA_BUCKET, "cinema.db", DB_PATH)


def _db() -> sqlite3.Connection:
    _ensure_db()
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


@mcp.tool()
async def search_screenings(
    query: str = "",
    date_filter: str = "",
    cinema: str = "",
    from_time: str = "",
    to_time: str = "",
    tags: str = "",
) -> str:
    """Search cinema screenings across London. Returns film, cinema, time, booking URL.

    Args:
        query: Film title search (substring match).
        date_filter: Date in YYYY-MM-DD format. Defaults to today.
        cinema: Cinema name substring to filter by.
        from_time: Earliest showtime as HH:MM (24h).
        to_time: Latest showtime as HH:MM (24h).
        tags: Comma-separated tags to filter by (e.g. 'indie,classic').
    """
    if not date_filter:
        date_filter = date.today().isoformat()

    db = _db()
    sql = """
        SELECT s.showtime, s.booking_url, s.format,
               f.title, c.name as cinema, c.area,
               GROUP_CONCAT(DISTINCT ft.tag) as tags
        FROM screenings s
        JOIN films f ON f.id = s.film_id
        JOIN cinemas c ON c.id = s.cinema_id
        LEFT JOIN film_tags ft ON ft.film_id = f.id
        WHERE DATE(s.showtime) = ?
    """
    params: list = [date_filter]

    if query:
        sql += " AND f.title LIKE ?"
        params.append(f"%{query}%")
    if cinema:
        sql += " AND c.name LIKE ?"
        params.append(f"%{cinema}%")
    if from_time:
        sql += " AND TIME(s.showtime) >= ?"
        params.append(from_time)
    if to_time:
        sql += " AND TIME(s.showtime) <= ?"
        params.append(to_time)

    sql += " GROUP BY s.id ORDER BY s.showtime"
    rows = db.execute(sql, params).fetchall()
    db.close()

    tag_set = set(tags.split(",")) if tags else None
    results = []
    for r in rows:
        film_tags = r["tags"].split(",") if r["tags"] else []
        if tag_set and not tag_set.intersection(film_tags):
            continue
        results.append({
            "title": r["title"],
            "cinema": r["cinema"],
            "area": r["area"],
            "time": r["showtime"],
            "format": r["format"],
            "booking_url": r["booking_url"],
            "tags": film_tags,
        })

    if not results:
        return f"No screenings found for {date_filter}" + (f" matching '{query}'" if query else "")
    return json.dumps(results, indent=2)


@mcp.tool()
async def list_cinemas() -> str:
    """List all cinemas with upcoming screening counts."""
    db = _db()
    rows = db.execute("""
        SELECT c.name, c.chain, c.area, c.postcode, c.website,
            (SELECT COUNT(*) FROM screenings s
             WHERE s.cinema_id = c.id AND s.showtime >= datetime('now')) as upcoming
        FROM cinemas c ORDER BY c.name
    """).fetchall()
    db.close()
    return json.dumps([dict(r) for r in rows], indent=2)


@mcp.tool()
async def list_films(query: str = "", tags: str = "") -> str:
    """List films currently showing across London cinemas.

    Args:
        query: Film title search (substring match).
        tags: Comma-separated tags to filter by (e.g. 'indie,classic,foreign').
    """
    db = _db()
    sql = """
        SELECT DISTINCT f.title, f.year, f.duration_mins, f.certificate,
               f.synopsis, GROUP_CONCAT(DISTINCT ft.tag) as tags,
               COUNT(DISTINCT s.id) as screening_count
        FROM films f
        LEFT JOIN film_tags ft ON ft.film_id = f.id
        JOIN screenings s ON s.film_id = f.id AND s.showtime >= datetime('now')
        WHERE 1=1
    """
    params: list = []
    if query:
        sql += " AND f.title LIKE ?"
        params.append(f"%{query}%")

    sql += " GROUP BY f.id ORDER BY f.title"
    rows = db.execute(sql, params).fetchall()
    db.close()

    tag_set = set(tags.split(",")) if tags else None
    results = []
    for r in rows:
        film_tags = r["tags"].split(",") if r["tags"] else []
        if tag_set and not tag_set.intersection(film_tags):
            continue
        results.append({
            "title": r["title"],
            "year": r["year"],
            "duration": r["duration_mins"],
            "certificate": r["certificate"],
            "synopsis": r["synopsis"],
            "tags": film_tags,
            "screenings": r["screening_count"],
        })

    if not results:
        return "No films found" + (f" matching '{query}'" if query else "")
    return json.dumps(results, indent=2)


@mcp.tool()
async def get_film_screenings(title: str) -> str:
    """Get all upcoming screenings for a specific film across all cinemas.

    Args:
        title: Film title (substring match).
    """
    db = _db()
    rows = db.execute("""
        SELECT s.showtime, s.booking_url, s.format,
               c.name as cinema, c.area,
               f.title
        FROM screenings s
        JOIN films f ON f.id = s.film_id
        JOIN cinemas c ON c.id = s.cinema_id
        WHERE f.title LIKE ? AND s.showtime >= datetime('now')
        ORDER BY s.showtime
    """, (f"%{title}%",)).fetchall()
    db.close()

    if not rows:
        return f"No upcoming screenings found for '{title}'"
    return json.dumps([dict(r) for r in rows], indent=2)


@mcp.tool()
async def get_cinema_screenings(cinema_name: str, date_filter: str = "") -> str:
    """Get all upcoming screenings at a specific cinema.

    Args:
        cinema_name: Cinema name (substring match).
        date_filter: Date in YYYY-MM-DD format. Defaults to today.
    """
    if not date_filter:
        date_filter = date.today().isoformat()

    db = _db()
    rows = db.execute("""
        SELECT s.showtime, s.booking_url, s.format,
               f.title, c.name as cinema
        FROM screenings s
        JOIN films f ON f.id = s.film_id
        JOIN cinemas c ON c.id = s.cinema_id
        WHERE c.name LIKE ? AND DATE(s.showtime) = ?
        ORDER BY s.showtime
    """, (f"%{cinema_name}%", date_filter)).fetchall()
    db.close()

    if not rows:
        return f"No screenings found at '{cinema_name}' on {date_filter}"
    return json.dumps([dict(r) for r in rows], indent=2)


if __name__ == "__main__":
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    mcp.run(transport=transport)
