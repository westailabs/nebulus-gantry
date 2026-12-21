"""gantry-apply ASGI app (port 8002). Stub: health only until the apply service lands."""

from fastapi import FastAPI

app = FastAPI(title="Gantry Apply")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy", "service": "gantry-apply"}
