from fastapi import FastAPI
from app.core.local_access import LocalOnlyMiddleware
from app.api.routes.auth import router as auth_router
from app.api.routes.models import router as models_router
from app.api.routes.routes import router

app = FastAPI(title="FRIDAY", version="0.1.0")
app.add_middleware(LocalOnlyMiddleware)
app.include_router(auth_router)
app.include_router(router)
app.include_router(models_router)

@app.get("/")
def root():
    return {"name": "FRIDAY", "version": "0.1.0", "status": "online"}

@app.get("/health")
def health():
    return {"status": "healthy"}
