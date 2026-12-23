"""Emergency-plan API assembly; no local RAG or model initialization at startup."""
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from app.config import Settings, load_dotenv
from app.drawings.api import router as drawings_router
from app.enterprise_facts.upload import router as enterprise_facts_router
from app.generation.api import router as plans_router


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application):
        if settings is None:
            load_dotenv()
        application.state.settings = settings or Settings.from_env()
        yield

    application = FastAPI(title="应急预案编写服务", version="0.2.0", lifespan=lifespan)
    application.include_router(enterprise_facts_router)
    application.include_router(drawings_router)
    application.include_router(plans_router)

    @application.get("/", include_in_schema=False)
    def home():
        return RedirectResponse("/docs")

    @application.get("/health", tags=["服务"])
    def health():
        return {"status": "ok", "service": "emergency-plan",
                "weknora_configured": application.state.settings.weknora_configured}

    return application


app = create_app()
