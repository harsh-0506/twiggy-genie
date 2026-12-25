import asyncio
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.commerce import CommerceError
from app.core.config import Settings
from app.core.database import check_database, create_engine
from app.mcp_http import MCPRoute, create_manager
from app.orders import OrderSimulator
from app.routes import router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.settings = Settings()
    app.state.evaluation_times = deque()
    engine = create_engine(app.state.settings)
    app.state.engine = engine
    simulator = OrderSimulator(app.state.settings.order_step_seconds)
    app.state.order_simulator = simulator
    if app.state.settings.database_url:
        simulator.idle_seconds = 900
    app.state.session_factory = async_sessionmaker(
        engine, expire_on_commit=False, info={"order_wakeup": simulator.wakeup}
    )
    worker = asyncio.create_task(
        simulator.run(app.state.session_factory, app.state.settings.order_poll_seconds)
    )
    try:
        app.state.mcp_manager = create_manager(app.state.settings)
        async with app.state.mcp_manager.run():
            yield
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
        await engine.dispose()


app = FastAPI(title="Twiggy Genie", version="0.1.0", lifespan=lifespan)
app.include_router(router)
app.add_route("/mcp", MCPRoute(), methods=["GET", "POST", "DELETE"])


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
async def ready(request: Request) -> dict[str, str]:
    try:
        await check_database(request.app.state.engine)
    except SQLAlchemyError, OSError:
        raise HTTPException(status_code=503, detail="Database unavailable") from None
    return {"status": "ok", "database": "connected"}


@app.exception_handler(RequestValidationError)
async def invalid_request(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # FastAPI's default validation response can echo credentials.
    errors = [
        {"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})


@app.exception_handler(SQLAlchemyError)
async def database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Database unavailable"})


@app.exception_handler(CommerceError)
async def commerce_error(request: Request, exc: CommerceError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": exc.detail})
