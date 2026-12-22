def resolve(meta, available, operator_limit):
    effective = set(available)
    if operator_limit is not None:
        if set(operator_limit) - effective:
            raise ValueError("Unknown operator tool")
        effective.intersection_update(operator_limit)
    if meta:
        effective.intersection_update(meta.allowed_tools)
        if set(meta.required_tools) - effective:
            raise ValueError("Required skill tool unavailable")
    return tuple(sorted(effective))
