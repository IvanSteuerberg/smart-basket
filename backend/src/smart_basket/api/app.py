"""FastAPI application factory."""

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError

from smart_basket import __version__
from smart_basket.api.agent import router as agent_router
from smart_basket.api.anomalies import router as anomalies_router
from smart_basket.api.canonicals import router as canonicals_router
from smart_basket.api.catalog import router as catalog_router
from smart_basket.api.chains import router as chains_router
from smart_basket.api.health import router as health_router
from smart_basket.api.http_cache import CatalogHttpCache
from smart_basket.api.kept_answers import KeptAnswers
from smart_basket.api.navigation import router as navigation_router
from smart_basket.api.photos import router as photos_router
from smart_basket.api.price_alerts import router as price_alerts_router
from smart_basket.api.products import router as products_router
from smart_basket.api.recommendations import router as recommendations_router
from smart_basket.api.validation import check_address, invalid_request
from smart_basket.api.warmup import lifespan
from smart_basket.llm.usage import install_db_usage_sink


def create_app() -> FastAPI:
    install_db_usage_sink()
    app = FastAPI(
        title="Smart Basket API",
        version=__version__,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
        dependencies=[Depends(check_address)],
    )
    app.add_exception_handler(RequestValidationError, invalid_request)
    app.state.answers = KeptAnswers()
    app.add_middleware(CatalogHttpCache, answers=app.state.answers)
    app.include_router(health_router, prefix="/api")
    app.include_router(catalog_router, prefix="/api")
    app.include_router(products_router, prefix="/api")
    app.include_router(photos_router, prefix="/api")
    app.include_router(canonicals_router, prefix="/api")
    app.include_router(navigation_router, prefix="/api")
    app.include_router(chains_router, prefix="/api")
    app.include_router(recommendations_router, prefix="/api")
    app.include_router(agent_router, prefix="/api")
    app.include_router(anomalies_router, prefix="/api")
    app.include_router(price_alerts_router, prefix="/api")
    return app


app = create_app()
