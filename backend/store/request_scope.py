"""Keep the existing process-local computation cache consistent with remote storage."""
import asyncio

from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from store.postgres import PostgresStore


class PostgresRequestScope(BaseHTTPMiddleware):
    def __init__(self, app, get_service):
        super().__init__(app)
        self.get_service = get_service
        self.lock = asyncio.Lock()

    async def dispatch(self, request, call_next):
        service = self.get_service()
        store = service.store
        if not isinstance(store, PostgresStore) or not request.url.path.startswith("/api/"):
            return await call_next(request)

        # The original SQLite app is one process. Serialize remote requests too,
        # including an overlap during deployments, and reload stale cached state.
        async with self.lock:
            conn = await run_in_threadpool(store.begin)
            token = store.bind(conn)
            try:
                version = await run_in_threadpool(store.generation)
                if version != store.cache_generation:
                    service.states.clear()
                    service._stamps.clear()
                response = await call_next(request)
                version = await run_in_threadpool(store.generation)
            except BaseException:
                service.states.clear()
                service._stamps.clear()
                store.cache_generation = None
                await run_in_threadpool(store.finish, conn, False)
                raise
            else:
                try:
                    await run_in_threadpool(store.finish, conn, True)
                except BaseException:
                    service.states.clear()
                    service._stamps.clear()
                    store.cache_generation = None
                    raise
                store.cache_generation = version
                return response
            finally:
                store.unbind(token)
