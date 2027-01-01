from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from postgrest.exceptions import APIError
from app.api.v1.router import api_router
from app.core.config import settings

app = FastAPI(
    title="WaterTrace AI",
    description="Water infrastructure incident intelligence platform",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.exception_handler(APIError)
async def database_error(request: Request, exc: APIError):
    # .single() raises instead of returning nothing: PGRST116 is "no row", 22P02 a malformed id
    if exc.code in ("PGRST116", "22P02"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    raise exc


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "watertrace-ai-backend"}


@app.get("/")
async def root():
    return {
        "service": "WaterTrace AI Backend",
        "version": "1.0.0",
        "docs": "/docs",
    }
