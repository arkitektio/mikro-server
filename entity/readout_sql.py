"""The DuckDB statement a readout's TABLE columns run over the table a member's path ends at.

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
