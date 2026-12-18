"""Exact DEV-001 criteria recognized by the workbench comparison probes."""

# Exact wording prevents silently binding changed requirements by position.
BINDINGS = {
    "DEV-001": {
        "GET /orders?status=paid 仅返回 paid 订单": (
            "test_filter_status[paid]",
            "test_filter_before_pagination",
        ),
        "非法 status 返回 HTTP 400": ("test_invalid_status_is_400",),
        "不传 status 时保持当前行为": ("test_no_filter_preserves_response",),
    },
}
