"""The retro market chart is stored on the book and does not bind it."""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

CAT_XL = [
    {"lolPct": 4, "rolPct": 11},
    {"lolPct": 55, "rolPct": 70},
]
AGG_XL = [
    {"lolPct": 5, "rolPct": 6},
    {"lolPct": 40, "rolPct": 30},
]


def _contract_snapshot() -> list[tuple[str, str]]:
    rows = client.get("/api/contracts").json()
    return sorted((row["programmeId"], row["status"]) for row in rows)


def test_cat_xl_chart_round_trips_on_the_book_and_does_not_bind():
    before = _contract_snapshot()

    missing = client.get("/api/books/book-without-a-saved-chart/retro-market-curves")
    assert missing.status_code == 200, missing.text
    assert missing.json()["bookId"] == "book-without-a-saved-chart"
    assert missing.json()["occurrence"][0] == {"lolPct": 5.0, "rolPct": 10.0}
    assert missing.json()["occurrence"][-1] == {"lolPct": 50.0, "rolPct": 65.0}

    saved = client.put(
        "/api/books/fund-main-j27/retro-market-curves",
        json={"aggregate": AGG_XL, "occurrence": CAT_XL},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["occurrence"][0]["rolPct"] == 11.0

    # A later read, as on another computer, returns the saved Cat XL line.
    again = client.get("/api/books/fund-main-j27/retro-market-curves")
    assert again.status_code == 200
    assert again.json()["occurrence"] == [
        {"lolPct": 4.0, "rolPct": 11.0},
        {"lolPct": 55.0, "rolPct": 70.0},
    ]
    assert again.json()["aggregate"][1]["lolPct"] == 40.0

    other = client.put(
        "/api/books/other-book/retro-market-curves",
        json={
            "aggregate": AGG_XL,
            "occurrence": [{"lolPct": 9, "rolPct": 3}, {"lolPct": 12, "rolPct": 4}],
        },
    )
    assert other.status_code == 200
    assert client.get("/api/books/fund-main-j27/retro-market-curves").json()["occurrence"][0]["rolPct"] == 11.0
    assert client.get("/api/books/other-book/retro-market-curves").json()["occurrence"][0]["rolPct"] == 3.0

    assert _contract_snapshot() == before

    rejected = client.post(
        "/api/optimizer/retro-apply",
        json={
            "layers": [
                {"structure": "OCCURRENCE", "attachmentM": 20, "limitM": 25, "linePct": 100, "rolPct": 10},
            ],
            "confirmed": False,
        },
    )
    assert rejected.status_code == 400
    assert _contract_snapshot() == before


def test_out_of_range_curve_point_is_rejected_without_touching_the_book():
    before = _contract_snapshot()
    rejected = client.put(
        "/api/books/fund-main-j27/retro-market-curves",
        json={"aggregate": AGG_XL, "occurrence": [{"lolPct": 5, "rolPct": 900}, {"lolPct": 50, "rolPct": 10}]},
    )
    assert rejected.status_code == 422
    assert _contract_snapshot() == before
