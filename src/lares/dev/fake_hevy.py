"""A local fake of the Hevy API (GET endpoints used by the sync), for development and tests."""

from __future__ import annotations

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .health_fixtures import fake_workouts

FAKE_HEVY_KEY = "dev-hevy-key"


class FakeHevyState:
    def __init__(self):
        self.workouts = {w["id"]: w for w in fake_workouts()}
        self.deleted: dict[str, str] = {}  # id -> deleted_at
        self.requests: list[str] = []


def create_fake_hevy(state: FakeHevyState | None = None) -> Starlette:
    state = state or FakeHevyState()

    def auth(request: Request):
        state.requests.append(f"{request.method} {request.url.path}?{request.url.query}")
        if request.headers.get("api-key") != FAKE_HEVY_KEY:
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        return None

    def page(items: list, request: Request, key: str):
        p = int(request.query_params.get("page", 1))
        size = min(int(request.query_params.get("pageSize", 10)), 10)
        count = max(1, -(-len(items) // size))
        return JSONResponse({"page": p, "page_count": count, key: items[(p - 1) * size:p * size]})

    async def workouts(request: Request):
        if (err := auth(request)) is not None:
            return err
        items = sorted(state.workouts.values(), key=lambda w: w["start_time"], reverse=True)
        return page(items, request, "workouts")

    async def events(request: Request):
        if (err := auth(request)) is not None:
            return err
        since = request.query_params.get("since", "")
        evs = [{"type": "updated", "workout": w} for w in state.workouts.values() if w["updated_at"] > since]
        evs += [{"type": "deleted", "id": wid, "deleted_at": at} for wid, at in state.deleted.items() if at > since]
        return page(evs, request, "events")

    async def count(request: Request):
        if (err := auth(request)) is not None:
            return err
        return JSONResponse({"workout_count": len(state.workouts)})

    app = Starlette(routes=[Route("/v1/workouts", workouts), Route("/v1/workouts/events", events),
                            Route("/v1/workouts/count", count)])
    app.state.fake = state
    return app
