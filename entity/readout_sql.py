"""The DuckDB statements a readout's TABLE columns run over the table a row's path ends at.

Built here, carried by the plan: Orkestrator, the Python client and any export run the same
statement and build none of their own. The one parameter is the Parquet URL (the executor's
own grant; never in a plan). Column `i` of the plan comes back as ``v{i}`` (DOUBLE) and
``c{i}`` (VARCHAR: the text, for a value that is no number); the plan's factor is applied by
the executor (``v * factor``), never to COUNT.
"""

NUMERIC = {"MEAN": "avg", "MEDIAN": "median", "MIN": "min", "MAX": "max", "SUM": "sum"}


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _aggregate(column: str, aggregate: str) -> tuple[str, str]:
    target = quote_identifier(column)
    number = f"TRY_CAST({target} AS DOUBLE)"
    if aggregate == "COUNT":
        return f"CAST(COUNT({target}) AS DOUBLE)", "NULL"
    if aggregate == "ONLY":
        return (
            f"CASE WHEN COUNT(*) = 1 THEN max({number}) END",
            f"CASE WHEN COUNT(*) = 1 THEN max(TRY_CAST({target} AS VARCHAR)) END",
        )
    if aggregate in NUMERIC:
        return f"{NUMERIC[aggregate]}({number})", "NULL"
    raise ValueError(f"A table column does not {aggregate}")


def build_member_sql(columns: list[tuple[str, str]]) -> str:
    """One row: each `(column, aggregate)` over the whole table, and `n` the rows read."""
    parts = []
    for index, (column, aggregate) in enumerate(columns):
        value, code = _aggregate(column, aggregate)
        parts += [f"{value} AS v{index}", f"{code} AS c{index}"]
    return f"SELECT {', '.join([*parts, 'COUNT(*) AS n'])} FROM read_parquet(?)"


def build_instance_sql(columns: list[str], key: str | None) -> str:
    """One row per row of the table: `k` its key (the INDEX column, else its position), then each column."""
    parts = [
        f"CAST({quote_identifier(key)} AS VARCHAR) AS k"
        if key
        else "CAST(row_number() OVER () AS VARCHAR) AS k"
    ]
    for index, column in enumerate(columns):
        target = quote_identifier(column)
        parts += [
            f"TRY_CAST({target} AS DOUBLE) AS v{index}",
            f"TRY_CAST({target} AS VARCHAR) AS c{index}",
        ]
    return f"SELECT {', '.join(parts)} FROM read_parquet(?)"
