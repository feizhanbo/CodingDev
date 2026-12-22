"""Exact criteria and independent evidence for the built-in dataset."""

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

# Empty groups need test evidence or human review. Never infer from YAML position.
HIDDEN_CASES = {
    "DEV-001": {
        "GET /orders?status=paid 仅返回 paid 订单": (
            "test_filter_status[paid]",
            "test_filter_before_pagination",
        ),
        "非法 status 返回 HTTP 400": (
            "test_invalid_status_is_400[invalid]",
            "test_invalid_status_is_400[PAID]",
            "test_invalid_status_is_400[unknown-state]",
            "test_invalid_status_is_400[]",
        ),
        "不传 status 时保持当前行为": ("test_no_filter_preserves_response",),
        "必须新增测试": (),
    },
    "DEV-002": {
        "shipped -> cancelled 返回 HTTP 409": (
            "test_cancel_shipped_returns_409",
            "test_shipped_status_not_modified_after_failed_cancel",
        ),
        "completed -> cancelled 返回 HTTP 409": (
            "test_cancel_completed_returns_409",
            "test_completed_status_not_modified_after_failed_cancel",
        ),
        "pending -> cancelled 保持正常": ("test_cancel_pending_order_allowed",),
        "paid -> cancelled 保持正常": ("test_cancel_paid_order_allowed",),
        "必须新增回归测试": (),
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
            "test_first_page_returns_orders",
            "test_limit_one_returns_single_item",
            "test_last_page_returns_remaining",
            "test_default_pagination_unchanged",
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
        "Cold-session order detail SELECT count is bounded independently of "
        "item count (at most 5 SELECTs for 1000 items)": (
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
            "test_normalization_persists[  Mixed.Case+tag@EXAMPLE.Org  -"
            "mixed.case+tag@example.org]",
            "test_normalization_persists[\\tALPHA@EXAMPLE.COM\\n-alpha@example.com]",
            "test_normalization_idempotent",
        ),
        "Leading/trailing whitespace trimmed": (
            "test_normalization_persists[  Mixed.Case+tag@EXAMPLE.Org  -"
            "mixed.case+tag@example.org]",
            "test_normalization_persists[\\tALPHA@EXAMPLE.COM\\n-alpha@example.com]",
            "test_normalization_idempotent",
        ),
        "Existing API behavior unchanged except for normalization": (
            "test_existing_customer_api_preserves_schema",
        ),
        "Must add tests for normalization": (),
    },
    "DEV-007": {
        "Paying a paid order returns HTTP 409": (
            "test_reject_non_pending_payment[paid]",
            "test_pending_payment_and_duplicate",
        ),
        "Paying a shipped order returns HTTP 409": ("test_reject_non_pending_payment[shipped]",),
        "Paying a cancelled order returns HTTP 409": (
            "test_reject_non_pending_payment[cancelled]",
        ),
        "Paying a pending order works as before": ("test_pending_payment_and_duplicate",),
        "Must add tests for duplicate payment prevention": (),
    },
    "DEV-008": {
        "Order has updated_at field (set on any update)": (
            "test_audit_updates_and_reads",
            "test_existing_database_migration_twice",
        ),
        "Order has paid_at field (set when status becomes paid)": (
            "test_audit_updates_and_reads",
            "test_pending_cancel_leaves_paid_null",
        ),
        "Order has cancelled_at field (set when status becomes cancelled)": (
            "test_audit_updates_and_reads",
            "test_pending_cancel_leaves_paid_null",
        ),
        "GET /orders/{id} includes audit fields": ("test_audit_updates_and_reads",),
        "Must add tests for audit field behavior": (),
    },
}


def benchmark_coverage(task, digest, hidden, existing):
    """Join only the current run's trusted JUnit nodes to exact issue text."""
    rows = []
    bindings = HIDDEN_CASES.get(task.id, {})
    original = {(r.get("index"), r.get("criterion")): r for r in existing}
    for index, text in enumerate(task.acceptance_criteria):
        names = bindings.get(text)
        row = dict(
            index=index,
            criterion=text,
            checks=[],
            status="uncovered",
            evidence_refs=[],
            reason="No matching independent evidence",
        )
        if names:
            prefix = f"tests.test_hidden_dev{task.id[-3:]}::"
            nodes = [prefix + name for name in names]
            method = "performance" if names == ("test_1000_item_latency",) else "hidden"
            row.update(checks=nodes, method=method)
            if (
                digest
                and hidden.get("candidate_sha256") == digest
                and hidden.get("status") in {"PASS", "FAIL"}
                and hidden.get("report_file")
            ):
                results = [hidden.get("node_outcomes", {}).get(node) for node in nodes]
                if "FAIL" in results:
                    row.update(status="failed", reason="Independent assertion failed")
                elif all(value == "PASS" for value in results):
                    row.update(status="verified", reason=None)
                if row["status"] != "uncovered":
                    row.update(evidence_refs=[hidden["report_file"]], candidate_sha256=digest)
        elif names == ():
            # English conditions require tests for a specific behavior, not just any new file.
            if task.id in {"DEV-001", "DEV-002"}:
                row.update(method="required_new_tests")
                if digest:
                    row.update(original.get((index, text), {}), candidate_sha256=digest)
            else:
                row.update(method="manual", reason="Review whether added tests cover this behavior")
        rows.append(row)
    return rows


def complete_cases(rows, method="hidden"):
    """The optional timing suite has its own gate, separate from functional cases."""
    selected = [row for row in rows if row.get("method") == method]
    return (
        bool(selected)
        and all(row.get("method") for row in rows)
        and all(row["status"] == "verified" for row in selected)
    )
