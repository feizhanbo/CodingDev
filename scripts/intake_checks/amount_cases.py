import pytest
from app.models.order import Order


@pytest.mark.parametrize(
    "query,expected",
    [
        ("", [5, 10, 15, 20]),
        ("min_amount=10&max_amount=15", [10, 15]),
        ("min_amount=15", [15, 20]),
        ("max_amount=-0.5", []),
        ("min_amount=10.5", [15, 20]),
        ("max_amount=10", [5, 10]),
        ("min_amount=10&max_amount=10", [10]),
        ("min_amount=10&skip=1&limit=1", [15]),
        ("min_amount=20&max_amount=10", None),
    ],
)
def test_amount(seeded_client, session_factory, query, expected):
    client, ids = seeded_client
    with session_factory() as db:
        db.add_all(
            [
                Order(
                    customer_id=ids["customers"]["alice"],
                    status="pending",
                    total_amount=n,
                )
                for n in [5, 10, 15, 20]
            ]
        )
        db.commit()
    r = client.get("/orders?" + query)
    if expected is None:
        assert r.status_code == 400
    else:
        assert r.status_code == 200
        assert [float(x["total_amount"]) for x in r.json()] == expected
