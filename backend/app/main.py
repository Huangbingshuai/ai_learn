import logging
from contextlib import asynccontextmanager
from threading import Event, Thread
from time import monotonic

from fastapi import FastAPI

from app.api import (
    attempts,
    coin_ledger,
    favorites,
    jobs,
    knowledge,
    mistakes,
    profile,
    records,
    shop,
    topics,
)
from app.api.auth import exchange_wechat_code, local_router, router
from app.api.errors import RequestBodyLimit, install_errors
from app.config import Settings
from app.db import make_session_factory
from app.worker.ai import build_ai
from app.worker.documents import DocumentProcessingWorker
from app.worker.queue import Worker

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None, session_factory=None, wechat_exchange=None
) -> FastAPI:
    settings = settings or Settings()
    owns_session_factory = session_factory is None
    resolved_session_factory = session_factory or make_session_factory(settings.database_url)

    @asynccontextmanager
    async def lifespan(api: FastAPI):
        stop = Event()
        worker_thread = None
        if settings.app_env == "development" and owns_session_factory:
            ai = build_ai(settings)
            generation_worker = Worker(settings, resolved_session_factory, ai)
            document_worker = DocumentProcessingWorker(settings, resolved_session_factory)

            def run_workers() -> None:
                logger.info("Development background workers started")
                next_cleanup = 0.0
                while not stop.is_set():
                    try:
                        if monotonic() >= next_cleanup:
                            generation_worker.cleanup()
                            next_cleanup = monotonic() + 60
                        if generation_worker.process_once():
                            continue
                        if document_worker.process_once():
                            continue
                    except Exception:
                        logger.exception("Development background worker iteration failed")
                    stop.wait(settings.worker_poll_seconds)
                logger.info("Development background workers stopped")

            worker_thread = Thread(target=run_workers, name="qingzhi-dev-worker", daemon=True)
            worker_thread.start()
            api.state.worker_enabled = True
        else:
            api.state.worker_enabled = False
        try:
            yield
        finally:
            stop.set()
            if worker_thread is not None:
                worker_thread.join(timeout=10)

    api = FastAPI(title="轻知闯关 API", version="1.0.0", lifespan=lifespan)
    api.state.settings = settings
    api.state.session_factory = resolved_session_factory
    api.state.wechat_exchange = wechat_exchange or exchange_wechat_code
    api.add_middleware(
        RequestBodyLimit, document_upload_max_bytes=settings.document_max_upload_bytes
    )
    install_errors(api)
    api.include_router(router, prefix="/v1")
    api.include_router(profile.router, prefix="/v1")
    api.include_router(shop.router, prefix="/v1")
    api.include_router(coin_ledger.router, prefix="/v1")
    api.include_router(mistakes.router, prefix="/v1")
    api.include_router(favorites.router, prefix="/v1")
    api.include_router(attempts.router, prefix="/v1")
    api.include_router(records.router, prefix="/v1")
    api.include_router(topics.router, prefix="/v1")
    api.include_router(jobs.router, prefix="/v1")
    api.include_router(knowledge.router, prefix="/v1")
    if settings.app_env == "development":
        api.include_router(local_router, prefix="/v1")

    @api.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return api


app = create_app()
