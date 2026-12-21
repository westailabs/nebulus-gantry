"""gantry-runner ASGI app (port 8001). Stub: health only until the runner service lands."""

from fastapi import FastAPI

app = FastAPI(title="Gantry Runner")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy", "service": "gantry-runner"}
