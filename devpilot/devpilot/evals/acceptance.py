"""Exact benchmark requirements and their independent pytest evidence."""

from devpilot.verification.verifier import coverage_for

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
    "DEV-002": {
        "shipped -> cancelled 返回 HTTP 409": ("test_cancel_shipped_returns_409",),
        "completed -> cancelled 返回 HTTP 409": ("test_cancel_completed_returns_409",),
        "pending -> cancelled 保持正常": ("test_cancel_pending_order_allowed",),
        "paid -> cancelled 保持正常": ("test_cancel_paid_order_allowed",),
    },
    "DEV-003": {
        "skip 超过总数时返回空列表（200）": ("test_skip_beyond_total_returns_empty",),
        "limit=0 时返回空列表": ("test_limit_zero_returns_empty",),
        "负数 skip/limit 返回 400": (
            "test_negative_skip_returns_400",
            "test_negative_limit_returns_400",
            "test_negative_skip_and_limit_returns_400",
        ),
        "现有正常分页行为不变": (
            "test_default_pagination_unchanged",
            "test_first_page_returns_orders",
            "test_last_page_returns_remaining",
        ),
    },
    "DEV-004": {
        "percentage 折扣不超过订单总额": (
            "test_percentage_never_exceeds_total",
            "test_percentage_final_amount_never_negative",
        ),
        "discount_value=100 时折扣等于总额": ("test_full_percentage_discount",),
        "discount_value>100 时折扣封顶为总额": (
            "test_percentage_over_100_capped_at_total",
            "test_percentage_capped_via_api",
        ),
        "现有 fixed 类型不受影响": (
            "test_fixed_coupon_not_regressed",
            "test_fixed_coupon_capped_at_total",
        ),
    },
    "DEV-005": {
        (
            "Cold-session order detail SELECT count is bounded independently "
            "of item count (at most 5 SELECTs for 1000 items)"
        ): (
            "test_1000_item_query_budget",
            "test_query_count_does_not_grow_with_item_count",
        ),
        "GET /orders/{id} 响应时间 < 500ms（1000 items 场景）": ("test_1000_item_latency",),
        "API response schema 不变": ("test_order_detail_schema_unchanged",),
        "现有行为保持正确": (
            "test_order_item_data_correct",
            "test_large_order_returns_all_items",
            "test_large_order_data_correct_via_service",
        ),
    },
    "DEV-006": {
        "Email stored in lowercase": (
            "test_normalization_persists",
            "test_normalization_idempotent",
        ),
        "Leading/trailing whitespace trimmed": ("test_normalization_persists",),
        "Existing API behavior unchanged except for normalization": (
            "test_existing_customer_api_preserves_schema",
        ),
    },
    "DEV-007": {
        "Paying a paid order returns HTTP 409": ("test_reject_non_pending_payment[paid]",),
        "Paying a shipped order returns HTTP 409": ("test_reject_non_pending_payment[shipped]",),
        "Paying a cancelled order returns HTTP 409": (
            "test_reject_non_pending_payment[cancelled]",
        ),
        "Paying a pending order works as before": ("test_pending_payment_and_duplicate",),
    },
    "DEV-008": {
        "Order has updated_at field (set on any update)": ("test_audit_updates_and_reads",),
        "Order has paid_at field (set when status becomes paid)": ("test_audit_updates_and_reads",),
        "Order has cancelled_at field (set when status becomes cancelled)": (
            "test_pending_cancel_leaves_paid_null",
            "test_audit_updates_and_reads",
        ),
        "GET /orders/{id} includes audit fields": ("test_audit_updates_and_reads",),
    },
}


def acceptance(task, checks, hidden, *, builtin):
    rows = coverage_for(task, checks)
    outcomes = hidden.get("node_outcomes", {})
    for row in rows:
        text = row["criterion"]
        required = BINDINGS.get(task.id, {}).get(text) if builtin else None
        if not required:
            continue
        nodes = {}
        missing = []
        for name in required:
            matches = {
                k: v
                for k, v in outcomes.items()
                if k.split("::")[-1] == name or k.split("::")[-1].startswith(name + "[")
            }
            if not matches:
                missing.append(name)
            nodes.update(matches)
        report = hidden.get("report_file")
        status = "uncovered"
        if report and hidden.get("status") in {"PASS", "FAIL"}:
            if "FAIL" in nodes.values():
                status = "failed"
            elif not missing and set(nodes.values()) == {"PASS"}:
                status = "verified"
        row.update(
            status=status,
            checks=list(required),
            node_outcomes=nodes,
            evidence_refs=[report] if report and nodes else [],
            reason="缺少有效测试证据" if status == "uncovered" else None,
        )
    return rows
