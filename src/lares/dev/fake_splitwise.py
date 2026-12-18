"""A tiny fake of the three Splitwise endpoints the broker uses, for local development.

Mimics Splitwise's quirk of answering HTTP 200 with a non-empty `errors` object.
GET /_dev/expenses shows what the broker "sent".
"""

from __future__ import annotations

from decimal import Decimal

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

FAKE_KEY = "dev-fake-key"
ME = {"id": 1, "first_name": "Dev", "last_name": "User", "email": "dev@example.invalid"}
FRIENDS = [
    {"id": 1001, "first_name": "Alex", "last_name": "Tran", "email": "alex@example.invalid", "balance": []},
    {"id": 1002, "first_name": "Sam", "last_name": "Rivera", "email": "sam@example.invalid", "balance": []},
]


def create_fake_app() -> Starlette:
    expenses: list[dict] = []

    def authed(request: Request) -> bool:
        return request.headers.get("authorization") == f"Bearer {FAKE_KEY}"

    async def current_user(request: Request):
        if not authed(request):
            return JSONResponse({"error": "Invalid API request: you are not logged in"}, 401)
        return JSONResponse({"user": ME})

    async def friends(request: Request):
        if not authed(request):
            return JSONResponse({"error": "Invalid API request: you are not logged in"}, 401)
        return JSONResponse({"friends": FRIENDS})

    async def create_expense(request: Request):
        if not authed(request):
            return JSONResponse({"error": "Invalid API request: you are not logged in"}, 401)
        body = await request.json()
        errors: dict[str, list[str]] = {}
        try:
            cost = Decimal(body["cost"])
            paid = owed = Decimal(0)
            i = 0
            while f"users__{i}__user_id" in body:
                paid += Decimal(body[f"users__{i}__paid_share"])
                owed += Decimal(body[f"users__{i}__owed_share"])
                i += 1
            if paid != cost or owed != cost:
                errors["base"] = ["The total of everyone's paid/owed shares must equal the cost"]
        except (KeyError, ArithmeticError, ValueError):
            errors["base"] = ["Invalid expense"]
        if errors:
            return JSONResponse({"expenses": [], "errors": errors})  # 200 + errors, like the real API
        expense = {"id": 900000 + len(expenses) + 1, **body}
        expenses.append(expense)
        return JSONResponse({"expenses": [expense], "errors": {}})

    async def dev_expenses(request: Request):
        return JSONResponse({"expenses": expenses})

    return Starlette(routes=[
        Route("/api/v3.0/get_current_user", current_user),
        Route("/api/v3.0/get_friends", friends),
        Route("/api/v3.0/create_expense", create_expense, methods=["POST"]),
        Route("/_dev/expenses", dev_expenses),
    ])
