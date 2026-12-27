"""Tests for Menu & Dish Read APIs (`GET /api/restaurants/{id}/menu`, `GET /api/dishes/{id}`)."""

from __future__ import annotations

from collections.abc import Generator
from datetime import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.main import create_app
from app.models import Allergen, Dish, DishAllergen, Restaurant
from app.services import dish_service
from app.services.dish_service import DishNotFoundError
from app.services.restaurant_service import RestaurantNotFoundError


def _client_for_session(db_session: Session) -> TestClient:
    application = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield db_session

    application.dependency_overrides[get_db] = _override_get_db
    return TestClient(application)


def _seed_menu_fixture(db_session: Session) -> None:
    allergens = [
        Allergen(code="dairy", display_name="Dairy"),
        Allergen(code="egg", display_name="Egg"),
        Allergen(code="gluten", display_name="Gluten"),
        Allergen(code="peanut", display_name="Peanut"),
    ]
    db_session.add_all(allergens)
    db_session.flush()

    restaurants = [
        Restaurant(
            id="RM01",
            name="Menu Palace",
            city="Bengaluru",
            cuisine="South Indian",
            description="Open restaurant with varied menu.",
            lat=Decimal("12.971600"),
            lng=Decimal("77.594600"),
            rating=Decimal("4.4"),
            open_time=time(10, 0),
            close_time=time(23, 0),
            is_open=True,
            price_band=2,
            is_active=True,
        ),
        Restaurant(
            id="RM02",
            name="Empty Kitchen",
            city="Mumbai",
            cuisine="Healthy",
            description="Active restaurant with zero dishes.",
            lat=Decimal("19.076000"),
            lng=Decimal("72.877700"),
            rating=Decimal("4.0"),
            open_time=time(10, 0),
            close_time=time(22, 0),
            is_open=True,
            price_band=1,
            is_active=True,
        ),
        Restaurant(
            id="RM03",
            name="Closed Bistro",
            city="Pune",
            cuisine="North Indian",
            description="Closed but active restaurant.",
            lat=Decimal("18.520400"),
            lng=Decimal("73.856700"),
            rating=Decimal("4.1"),
            open_time=time(10, 0),
            close_time=time(23, 0),
            is_open=False,
            price_band=2,
            is_active=True,
        ),
        Restaurant(
            id="RM04",
            name="Inactive Spot",
            city="Delhi",
            cuisine="Chinese",
            description="Soft-deleted restaurant.",
            lat=Decimal("28.613900"),
            lng=Decimal("77.209000"),
            rating=Decimal("4.8"),
            open_time=time(10, 0),
            close_time=time(23, 0),
            is_open=True,
            price_band=3,
            is_active=False,
        ),
    ]
    db_session.add_all(restaurants)
    db_session.flush()

    dishes = [
        Dish(
            id="DM001",
            restaurant_id="RM01",
            name="Sweet Lassi",
            veg_type="veg",
            jain_friendly=True,
            spice_level=0,
            price=Decimal("100.00"),
            prep_minutes=10,
            rating=Decimal("4.5"),
            is_available=True,
        ),
        Dish(
            id="DM002",
            restaurant_id="RM01",
            name="Masala Dosa",
            veg_type="veg",
            jain_friendly=False,
            spice_level=3,
            price=Decimal("180.00"),
            prep_minutes=15,
            rating=Decimal("4.5"),
            is_available=True,
        ),
        Dish(
            id="DM003",
            restaurant_id="RM01",
            name="Jain Millet Khichdi",
            veg_type="veg",
            jain_friendly=True,
            spice_level=1,
            price=Decimal("220.00"),
            prep_minutes=20,
            rating=Decimal("4.2"),
            is_available=True,
        ),
        Dish(
            id="DM004",
            restaurant_id="RM01",
            name="Egg Fried Rice",
            veg_type="egg",
            jain_friendly=False,
            spice_level=2,
            price=Decimal("250.00"),
            prep_minutes=18,
            rating=Decimal("4.0"),
            is_available=True,
        ),
        Dish(
            id="DM005",
            restaurant_id="RM01",
            name="Spicy Chicken 65",
            veg_type="nonveg",
            jain_friendly=False,
            spice_level=5,
            price=Decimal("320.00"),
            prep_minutes=25,
            rating=Decimal("4.7"),
            is_available=True,
        ),
        Dish(
            id="DM006",
            restaurant_id="RM01",
            name="Unavailable Special",
            veg_type="veg",
            jain_friendly=True,
            spice_level=0,
            price=Decimal("150.00"),
            prep_minutes=12,
            rating=Decimal("4.9"),
            is_available=False,
        ),
        Dish(
            id="DM007",
            restaurant_id="RM03",
            name="Closed Spot Paneer",
            veg_type="veg",
            jain_friendly=False,
            spice_level=2,
            price=Decimal("240.00"),
            prep_minutes=20,
            rating=Decimal("4.1"),
            is_available=True,
        ),
        Dish(
            id="DM008",
            restaurant_id="RM04",
            name="Ghost Noodles",
            veg_type="veg",
            jain_friendly=False,
            spice_level=3,
            price=Decimal("200.00"),
            prep_minutes=15,
            rating=Decimal("4.6"),
            is_available=True,
        ),
    ]
    db_session.add_all(dishes)
    db_session.flush()

    links = [
        # Add intentionally unsorted order to verify canonical sorted output.
        DishAllergen(dish_id="DM001", allergen_code="dairy"),
        DishAllergen(dish_id="DM002", allergen_code="gluten"),
        DishAllergen(dish_id="DM002", allergen_code="dairy"),
        DishAllergen(dish_id="DM003", allergen_code="peanut"),
        DishAllergen(dish_id="DM004", allergen_code="egg"),
        DishAllergen(dish_id="DM004", allergen_code="gluten"),
    ]
    db_session.add_all(links)
    db_session.flush()


def test_service_validates_bounds_without_http_coupling() -> None:
    with pytest.raises(ValueError, match="veg_type"):
        dish_service.get_restaurant_menu(None, "RM01", veg_type="eggetarian")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="sort_by"):
        dish_service.get_restaurant_menu(None, "RM01", sort_by="calories")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="min_spice"):
        dish_service.get_restaurant_menu(None, "RM01", min_spice=4, max_spice=2)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="min_price"):
        dish_service.get_restaurant_menu(None, "RM01", min_price=300, max_price=100)  # type: ignore[arg-type]


@pytest.mark.db
def test_menu_retrieval_empty_unavailable_and_restaurant_404s(db_session: Session) -> None:
    _seed_menu_fixture(db_session)
    client = _client_for_session(db_session)

    # Normal menu returns only available dishes (5 of 6; DM006 excluded).
    resp = client.get("/api/restaurants/RM01/menu")
    assert resp.status_code == 200
    data = resp.json()
    assert data["restaurant_id"] == "RM01"
    assert data["total"] == 5
    ids = [i["id"] for i in data["items"]]
    assert "DM006" not in ids
    # Deterministic sort: rating desc, id asc -> DM005(4.7), DM001(4.5), DM002(4.5), DM003(4.2), DM004(4.0).
    assert ids == ["DM005", "DM001", "DM002", "DM003", "DM004"]

    # Verify JSON number types and sorted allergens.
    dm002 = next(i for i in data["items"] if i["id"] == "DM002")
    assert type(dm002["price"]) is float
    assert type(dm002["rating"]) is float
    assert dm002["allergens"] == ["dairy", "gluten"]

    # Active restaurant with empty menu returns 200 with items=[] and total=0.
    empty = client.get("/api/restaurants/RM02/menu")
    assert empty.status_code == 200
    assert empty.json() == {
        "restaurant_id": "RM02",
        "items": [],
        "total": 0,
        "limit": 20,
        "offset": 0,
    }

    # Closed but active restaurant menu remains browsable.
    closed_menu = client.get("/api/restaurants/RM03/menu")
    assert closed_menu.status_code == 200
    assert [i["id"] for i in closed_menu.json()["items"]] == ["DM007"]

    # Missing and inactive restaurants return 404.
    assert client.get("/api/restaurants/MISSING/menu").status_code == 404
    assert client.get("/api/restaurants/RM04/menu").status_code == 404
    with pytest.raises(RestaurantNotFoundError):
        dish_service.get_restaurant_menu(db_session, "   ")


@pytest.mark.db
def test_menu_diet_jain_spice_allergen_and_price_filters(db_session: Session) -> None:
    _seed_menu_fixture(db_session)
    client = _client_for_session(db_session)

    # veg_type filters.
    egg_only = client.get("/api/restaurants/RM01/menu", params={"veg_type": "egg"})
    assert [i["id"] for i in egg_only.json()["items"]] == ["DM004"]

    nonveg_only = client.get("/api/restaurants/RM01/menu", params={"veg_type": "nonveg"})
    assert [i["id"] for i in nonveg_only.json()["items"]] == ["DM005"]

    # Jain-friendly filter (DM001 and DM003; DM006 unavailable).
    jain = client.get("/api/restaurants/RM01/menu", params={"jain_friendly": True})
    assert [i["id"] for i in jain.json()["items"]] == ["DM001", "DM003"]

    # Jain-friendly does NOT imply allergen-free; combining exclude_allergen=peanut keeps only DM001.
    jain_no_peanut = client.get(
        "/api/restaurants/RM01/menu",
        params={"jain_friendly": True, "exclude_allergen": "peanut"},
    )
    assert [i["id"] for i in jain_no_peanut.json()["items"]] == ["DM001"]

    # Repeated and comma-separated allergen exclusions (case-insensitive).
    multi_excl = client.get(
        "/api/restaurants/RM01/menu",
        params={"exclude_allergen": ["DAIRY, gluten", "peanut"]},
    )
    assert multi_excl.status_code == 200
    assert [i["id"] for i in multi_excl.json()["items"]] == ["DM005"]
    assert multi_excl.json()["total"] == 1

    # Spice-level filtering including spice_level=0.
    non_spicy = client.get("/api/restaurants/RM01/menu", params={"max_spice": 0})
    assert [i["id"] for i in non_spicy.json()["items"]] == ["DM001"]

    spice_range = client.get("/api/restaurants/RM01/menu", params={"min_spice": 2, "max_spice": 3})
    assert [i["id"] for i in spice_range.json()["items"]] == ["DM002", "DM004"]

    # Price range filtering.
    price_range = client.get(
        "/api/restaurants/RM01/menu",
        params={"min_price": 150, "max_price": 250, "sort_by": "price", "sort_order": "asc"},
    )
    assert [i["id"] for i in price_range.json()["items"]] == ["DM002", "DM003", "DM004"]
    assert price_range.json()["total"] == 3


@pytest.mark.db
def test_menu_pagination_sorting_and_invalid_params(db_session: Session) -> None:
    _seed_menu_fixture(db_session)
    client = _client_for_session(db_session)

    # Pagination across prep_minutes ascending.
    p1 = client.get(
        "/api/restaurants/RM01/menu",
        params={"sort_by": "prep_minutes", "sort_order": "asc", "limit": 2, "offset": 0},
    )
    p2 = client.get(
        "/api/restaurants/RM01/menu",
        params={"sort_by": "prep_minutes", "sort_order": "asc", "limit": 2, "offset": 2},
    )
    assert p1.status_code == 200 and p2.status_code == 200
    assert p1.json()["total"] == 5 and p2.json()["total"] == 5
    assert [i["id"] for i in p1.json()["items"]] == ["DM001", "DM002"]
    assert [i["id"] for i in p2.json()["items"]] == ["DM004", "DM003"]

    # Sort by name asc and spice_level desc.
    by_name = client.get(
        "/api/restaurants/RM01/menu",
        params={"sort_by": "name", "sort_order": "asc", "limit": 2},
    )
    assert [i["id"] for i in by_name.json()["items"]] == ["DM004", "DM003"]

    by_spice = client.get(
        "/api/restaurants/RM01/menu",
        params={"sort_by": "spice_level", "sort_order": "desc", "limit": 1},
    )
    assert [i["id"] for i in by_spice.json()["items"]] == ["DM005"]

    # Inverted ranges return 400.
    assert client.get("/api/restaurants/RM01/menu", params={"min_spice": 4, "max_spice": 1}).status_code == 400
    assert client.get("/api/restaurants/RM01/menu", params={"min_price": 300, "max_price": 100}).status_code == 400

    # Invalid query params return 422.
    for bad in (
        {"veg_type": "eggetarian"},
        {"min_spice": -1},
        {"max_spice": 6},
        {"min_price": 0},
        {"max_price": -10},
        {"sort_by": "invalid"},
        {"sort_order": "up"},
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
    ):
        assert client.get("/api/restaurants/RM01/menu", params=bad).status_code == 422


@pytest.mark.db
def test_get_dish_detail_and_404_edge_cases(db_session: Session) -> None:
    _seed_menu_fixture(db_session)
    client = _client_for_session(db_session)

    resp = client.get("/api/dishes/DM002")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "id": "DM002",
        "restaurant_id": "RM01",
        "name": "Masala Dosa",
        "veg_type": "veg",
        "jain_friendly": False,
        "spice_level": 3,
        "allergens": ["dairy", "gluten"],
        "price": 180.0,
        "prep_minutes": 15,
        "rating": 4.5,
        "restaurant_name": "Menu Palace",
        "restaurant_city": "Bengaluru",
        "restaurant_is_open": True,
    }
    assert type(body["price"]) is float
    assert type(body["rating"]) is float

    # Unavailable dish returns 404.
    assert client.get("/api/dishes/DM006").status_code == 404
    # Dish belonging to inactive restaurant returns 404.
    assert client.get("/api/dishes/DM008").status_code == 404
    # Missing dish returns 404.
    assert client.get("/api/dishes/NOPE999").status_code == 404
    # Dish belonging to closed-but-active restaurant remains viewable with is_open=False.
    closed_dish = client.get("/api/dishes/DM007")
    assert closed_dish.status_code == 200
    assert closed_dish.json()["restaurant_is_open"] is False

    # Service-layer domain exception check.
    with pytest.raises(DishNotFoundError):
        dish_service.get_dish_detail(db_session, "   ")
