"""Helpers of the web app that do not need a web server: labels, the REAL schema of each database,
routing of a question to a domain, and profiling of a query result (KPIs + chart suggestion)."""
import re
import sqlite3
from functools import lru_cache

from data_engineering import data_api
from data_engineering.config import database_path

LABELS = {"financial": "Finance", "formula_1": "Formula 1", "student_club": "Student Club"}
DESCRIPTIONS = {
    "financial": "Financial data and business performance.",
    "formula_1": "Formula 1 racing statistics and performance data.",
    "student_club": "Student club activities, memberships, and events.",
}


def label(db_id):
    return LABELS.get(db_id, db_id.replace("_", " ").title())


# ---------- the real schema, read from the SQLite files ----------
@lru_cache(maxsize=None)
def _schema(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        tables, primary = [], {}
        for name in names:
            quoted = name.replace('"', '""')
            columns = [{"name": c[1], "type": c[2] or "", "notnull": bool(c[3]), "pk": bool(c[5])}
                       for c in conn.execute(f'PRAGMA table_info("{quoted}")')]
            primary[name.lower()] = [c["name"] for c in columns if c["pk"]]
            tables.append({"name": name, "rows": conn.execute(f'SELECT COUNT(*) FROM "{quoted}"').fetchone()[0],
                           "columns": columns,
                           "foreign_keys": [{"column": f[3], "ref_table": f[2], "ref_column": f[4]}
                                            for f in conn.execute(f'PRAGMA foreign_key_list("{quoted}")')]})
    finally:
        conn.close()
    relationships = []
    for table in tables:
        for fk in table["foreign_keys"]:
            target = fk["ref_column"] or (primary.get(fk["ref_table"].lower()) or [None])[0]
            fk["ref_column"] = target
            relationships.append({"from_table": table["name"], "from_column": fk["column"],
                                  "to_table": fk["ref_table"], "to_column": target})
    return {"tables": tables, "relationships": relationships}


def get_schema(db_id):
    return _schema(database_path(db_id).as_posix())


def columns_of(db_id, table):
    for t in get_schema(db_id)["tables"]:
        if t["name"].lower() == table.lower():
            return [c["name"] for c in t["columns"]]
    return []


# ---------- "All databases": which domain does the question belong to? ----------
def route_database(question, k=8):
    """Search the descriptions of ALL tables; the domain whose tables match best wins."""
    hits = data_api.get_vector_store().similarity_search_with_score(question, k=k)
    totals = {}
    for doc, score in hits:
        db = doc.metadata["db_id"]
        totals[db] = totals.get(db, 0.0) + max(float(score), 0.0) ** 2        # squared: favours strong matches
    if not totals:
        return None
    total = sum(totals.values()) or 1.0
    ranking = sorted(totals.items(), key=lambda kv: -kv[1])
    return {"db_id": ranking[0][0], "confidence": round(ranking[0][1] / total, 2),
            "ranking": [{"db_id": d, "share": round(s / total, 2)} for d, s in ranking]}


# ---------- profile of a result: KPI cards + a chart that fits the data ----------
_TIME_TEXT = re.compile(r"^\d{4}(-\d{2}){0,2}")


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _kind(name, values):
    present = [v for v in values if v is not None]
    if not present:
        return "empty"
    if all(_is_number(v) for v in present):
        year_like = all(float(v).is_integer() and 1800 <= v <= 2100 for v in present)
        return "time" if year_like and re.search(r"year|season|month", name.lower()) else "number"
    if all(isinstance(v, str) and _TIME_TEXT.match(v) for v in present):
        return "time"
    return "text"


def pretty(name):
    return re.sub(r"\s+", " ", str(name).replace("_", " ")).strip().capitalize()


def profile_result(columns, rows, max_points=25):
    n = len(rows)
    kinds = [_kind(c, [r[i] for r in rows]) for i, c in enumerate(columns)]
    numeric = [i for i, k in enumerate(kinds) if k == "number"]
    metrics = [i for i in numeric if not columns[i].lower().endswith("id")] or numeric
    labels = [i for i, k in enumerate(kinds) if k in ("text", "time")]

    if n == 1:
        kpis = [{"label": pretty(columns[i]), "value": rows[0][i]} for i in range(len(columns))][:4]
    else:
        kpis = [{"label": "Rows returned", "value": n}] if n else []
        if n > 1 and metrics:
            i = metrics[0]
            values = [(r[i], str(r[labels[0]]) if labels else "") for r in rows if _is_number(r[i])]
            if values:
                best, worst = max(values, key=lambda v: v[0]), min(values, key=lambda v: v[0])
                kpis += [{"label": f"Highest {columns[i]}", "value": best[0], "hint": best[1]},
                         {"label": f"Lowest {columns[i]}", "value": worst[0], "hint": worst[1]},
                         {"label": f"Average {columns[i]}", "value": round(sum(v[0] for v in values) / len(values), 2)}]

    chart = {"type": "none"}
    if n >= 2 and metrics and labels:
        x = labels[0]
        shown = rows[:max_points]
        chart = {"type": "line" if kinds[x] == "time" and n >= 3 else "bar", "x": columns[x],
                 "labels": [str(r[x]) for r in shown],
                 "series": [{"name": columns[i], "data": [r[i] if _is_number(r[i]) else None for r in shown]}
                            for i in metrics[:3]],
                 "truncated": n > max_points}
    return {"kinds": dict(zip(columns, kinds)), "kpis": kpis, "chart": chart}
