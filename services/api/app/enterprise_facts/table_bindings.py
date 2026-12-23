"""Explicit unit constraints on logical rows; never infer from neighbouring data."""
from .registry import NUMERIC, clean
from .quantities import normalize_value
from .tables import evidence, unit_from_header


def bind_units(report, block, rows, mapping, collection, row, field, view, header, parents, statements=()):
    path = f'{collection}.{field}'
    if path not in NUMERIC:
        return None, [], []
    constraints = []
    for source in [header, *parents]:
        if unit := unit_from_header(source.text):
            constraints.append((unit, evidence(report, block, source.text, view=source)))
    numeric_columns = [col for col, (name, _) in mapping.items() if f'{collection}.{name}' in NUMERIC]
    units = [v for v in row if clean(next((h.text for hr in rows[:header.row] for h in hr if h.cell.grid_column == v.cell.grid_column and clean(h.text) in {'单位', '计量单位'}), '')) in {'单位', '计量单位'} and v.text.strip()]
    issues = []
    if units and len(numeric_columns) != 1:
        issues.append('unit_binding_ambiguous')
    elif units:
        constraints.extend((v.text, evidence(report, block, v.text, view=v)) for v in units if not v.invalid_merge)
    # Table declarations only apply when every quantitative column shares a dimension.
    explicit_dimensions = set()
    header_end = max((source.row for _, source in mapping.values()), default=header.row)
    for data_row in rows[header_end:]:
        for data in data_row:
            if data.cell.grid_column in numeric_columns:
                normalized = normalize_value(path, data.text)
                if normalized.unit:
                    explicit_dimensions.add(normalized.unit.removesuffix('/a').removesuffix('/h'))
    if len(numeric_columns) == 1 and len(explicit_dimensions) <= 1:
        constraints.extend(statements)
    if not constraints and collection == 'risk_substances' and field in {'mass_t', 'threshold_t'}:
        # Q tables normally put the unit on only one of the two mass columns
        # (最大储存量q(t) / 临界量Q). Both columns share the mass dimension;
        # inherit the explicit unit and keep the value flagged for review.
        other = 'threshold_t' if field == 'mass_t' else 'mass_t'
        other_header = next((source for name, source in mapping.values() if name == other), None)
        if other_header and (unit := unit_from_header(other_header.text)) in {'t', 'kg', '吨', '万吨'}:
            constraints.append((unit, evidence(report, block, other_header.text, view=other_header)))
            issues.append('unit_inferred')
    if not constraints:
        return None, [], issues
    interpretations = [normalize_value(path, view.text, unit) for unit, _ in constraints]
    if len({(str(n.value), n.unit) for n in interpretations}) > 1 or any('unit_mismatch' in n.issues for n in interpretations):
        issues.append('unit_mismatch')
    return constraints[0][0], [ev for _, ev in constraints], issues
