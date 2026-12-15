"""The DuckDB statements a readout's TABLE columns run over the tables its paths end at.

Built here, carried by the plan: Orkestrator, the Python client and any export run the same
statement and build none of their own. The one parameter is the Parquet URL (the executor's
own grant; never in a plan). One result row per row of the table: ``k`` its key, then per
plan column `i` ``v{i}`` (DOUBLE) and ``c{i}`` (VARCHAR: the text, for a value that is no
number). The executor applies the plan's factor (``v * factor``).
"""


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def build_rows_sql(columns: list[str], key: str | None) -> str:
    """Every row: `k` its key (the INDEX column, else its position), then each column."""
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


NUMERIC = {"MEAN": "avg", "MEDIAN": "median", "MIN": "min", "MAX": "max", "SUM": "sum"}


def build_aggregate_sql(column: str, aggregate: str) -> str:
    """One row for a member: `v0` the column made one value, `c0` its text (ONLY), `n` the rows."""
    target = quote_identifier(column)
    number = f"TRY_CAST({target} AS DOUBLE)"
    if aggregate == "COUNT":
        value, code = f"CAST(COUNT({target}) AS DOUBLE)", "NULL"
    elif aggregate == "ONLY":
        value = f"CASE WHEN COUNT(*) = 1 THEN max({number}) END"
        code = f"CASE WHEN COUNT(*) = 1 THEN max(TRY_CAST({target} AS VARCHAR)) END"
    elif aggregate in NUMERIC:
        value, code = f"{NUMERIC[aggregate]}({number})", "NULL"
    else:
        raise ValueError(f"A table column does not {aggregate}")
    return f"SELECT {value} AS v0, {code} AS c0, COUNT(*) AS n FROM read_parquet(?)"
