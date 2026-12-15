"""The DuckDB statement a readout's TABLE cell runs: one value out of one table's rows.

Built here, carried by the plan: Orkestrator, the Python client and any export run the same
statement and build none of their own.

Bind order: the parquet URL first (the executor's own grant; never in a plan), then the
``rows`` filter values in order. Identifiers are quoted; values are ``?`` placeholders.

The statement returns one row: ``value`` (DOUBLE), ``code`` (VARCHAR, ONLY's text when the
cell is not a number) and ``n`` (the rows it read). The plan's ``factor`` is applied by the
executor (``value * factor``), never by COUNT.
"""

NUMERIC = {"MEAN": "avg", "MEDIAN": "median", "MIN": "min", "MAX": "max", "SUM": "sum"}


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def build_readout_sql(column: str, aggregate: str, rows: list[str]) -> str:
    """``rows``: the columns a ``= ?`` filter compares, in bind order (as text)."""
    target = quote_identifier(column)
    number = f"TRY_CAST({target} AS DOUBLE)"
    if aggregate == "COUNT":
        value, code = "CAST(COUNT(*) AS DOUBLE)", "NULL"
    elif aggregate == "ONLY":
        value = f"CASE WHEN COUNT(*) = 1 THEN max({number}) END"
        code = f"CASE WHEN COUNT(*) = 1 THEN max(TRY_CAST({target} AS VARCHAR)) END"
    elif aggregate in NUMERIC:
        value, code = f"{NUMERIC[aggregate]}({number})", "NULL"
    else:
        raise ValueError(f"A table cell does not {aggregate}")
    where = " AND ".join(
        f"TRY_CAST({quote_identifier(name)} AS VARCHAR) = ?" for name in rows
    )
    return (
        f"SELECT {value} AS value, {code} AS code, COUNT(*) AS n FROM read_parquet(?)"
        + (f" WHERE {where}" if where else "")
    )
