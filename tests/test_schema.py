"""Schema smoke tests: the schema must build and expose the expected
filter inputs and ordering arguments. No database required."""

from mikro_server.schema import schema


def test_array_datasets_query_has_filters() -> None:
    fields = schema.query.__strawberry_definition__.fields
    field = next(f for f in fields if f.name == "array_datasets")
    arg_names = {arg.python_name for arg in field.arguments}
    assert "filters" in arg_names
    assert "ordering" in arg_names


def test_blending_enums_stay_in_sync() -> None:
    """The GraphQL Blending enum values must be a subset of the DB BlendingChoices."""
    from core import enums

    graphql_values = {member.value for member in enums.Blending}
    db_values = set(enums.BlendingChoices.values)
    assert graphql_values <= db_values, graphql_values - db_values


def test_coordinate_enums_stay_in_sync() -> None:
    """Each new GraphQL enum's values must be a subset of the DB TextChoices it is written to.

    The two are separate classes -- strawberry.enum_value corrupts a (str, Enum) --
    so nothing but this test stops them drifting apart, and a drift shows up as a
    Django write of a value the column does not accept.
    """
    from core import enums

    pairs = [
        (enums.TransformKind, enums.TransformKindChoices),
        (enums.CreatableTransformKind, enums.TransformKindChoices),
        (enums.AxisType, enums.AxisTypeChoices),
    ]
    for graphql_enum, db_choices in pairs:
        graphql_values = {member.value for member in graphql_enum}
        db_values = set(db_choices.values)
        assert graphql_values <= db_values, (
            f"{graphql_enum.__name__}: {graphql_values - db_values}"
        )
