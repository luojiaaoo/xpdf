import hmac
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

import jev
from api_input import ApiError, IMAGE_LIMIT, SOURCE_LIMIT, open_image, read_upload, source_info, upload_form
from jobs import DocumentJobs
from pipeline_api import DATA_DIR, MODEL_ID, OcrPipeline, normalize_fields

LOG = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    key = os.environ.get("API_SERVER_API_KEY", "").strip()
    if not key or key in (os.environ.get("OCR_API_KEY", "").strip(), os.environ.get("OCR_JEV_API_KEY", "").strip()):
        raise RuntimeError("Set API_SERVER_API_KEY to a key distinct from both model keys")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    app.state.api_key = key.encode()
    app.state.pipeline = OcrPipeline()
    app.state.jobs = DocumentJobs(DATA_DIR, app.state.pipeline)
    try:
        yield
    finally:
        app.state.jobs.close()


app = FastAPI(title="MiniCPM-OCR", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def error_response(status, message, code):
    return JSONResponse({"error": {"message": message, "type": code, "code": code}}, status_code=status)


@app.exception_handler(ApiError)
async def api_error(request, exc):
    return error_response(exc.status, str(exc), exc.code)


@app.middleware("http")
async def authenticate(request: Request, call_next):
    request_id = uuid.uuid4().hex
    if request.method == "GET" and request.url.path == "/health":
        response = await call_next(request)
    else:
        parts = request.headers.get("authorization", "").split()
        if (len(parts) != 2 or parts[0].lower() != "bearer"
                or not hmac.compare_digest(parts[1].encode(), request.app.state.api_key)):
            response = error_response(401, "Missing or invalid API key", "authentication_error")
            response.headers["WWW-Authenticate"] = "Bearer"
        else:
            try:
                response = await call_next(request)
            except Exception:
                LOG.exception("Request %s failed", request_id)
                response = error_response(502, "imageParseInvalidResult", "server_error")
    response.headers["X-Request-Id"] = request_id
    return response


@app.get("/health")
async def health():
    return {"status": "ok"}


def _kind(request):
    return "kie" if request.url.path.startswith("/v1/kie") else "document"


def _form_bool(form, field, default):
    value = form.get(field, "true" if default else "false")
    if not isinstance(value, str) or value.lower() not in ("true", "false"):
        raise ApiError()
    return value.lower() == "true"


async def _document_input(request, kind, synchronous):
    if "idempotency-key" in request.headers:
        raise ApiError()
    limit = IMAGE_LIMIT if synchronous else SOURCE_LIMIT
    async with upload_form(request, limit) as form:
        extra = "fields" if kind == "kie" else "recognize_seal"
        if set(form) - {"file", "model", "upright", extra} or len(form.multi_items()) != len(form):
            raise ApiError()
        if form.get("model", MODEL_ID) != MODEL_ID:
            raise ApiError(404, "modelNotFound", "model_not_found")
        options = {"upright": _form_bool(form, "upright", kind == "document")}
        if kind == "kie":
            try:
                fields = json.loads(form.get("fields", "null"))
            except (ValueError, TypeError) as exc:
                raise ApiError(400, "imageParseKieFieldsInvalid") from exc
            options["fields"] = normalize_fields(fields)
        else:
            options["recognize_seal"] = _form_bool(form, "recognize_seal", True)
        data = await read_upload(form.get("file"), limit)
    return data, options


def _sync_page(pipeline, kind, data, options):
    with open_image(data) as image:
        return pipeline.parse(kind, image, 0, options)


@app.post("/v1/document-parse")
@app.post("/v1/kie")
async def parse_page(request: Request):
    kind = _kind(request)
    data, options = await _document_input(request, kind, synchronous=True)
    return await run_in_threadpool(_sync_page, request.app.state.pipeline, kind, data, options)


@app.post("/v1/document-parse/jobs", status_code=202)
@app.post("/v1/kie/jobs", status_code=202)
async def submit_job(request: Request):
    kind = _kind(request)
    data, options = await _document_input(request, kind, synchronous=False)
    is_pdf, total = await run_in_threadpool(source_info, data, True)
    return await run_in_threadpool(request.app.state.jobs.submit, kind, data, is_pdf, total, options)


@app.get("/v1/document-parse/jobs/{id}")
@app.get("/v1/kie/jobs/{id}")
def query_job(request: Request, id: str):
    return request.app.state.jobs.get(_kind(request), id)


@app.delete("/v1/document-parse/jobs/{id}")
@app.delete("/v1/kie/jobs/{id}")
def cancel_job(request: Request, id: str):
    return request.app.state.jobs.get(_kind(request), id, cancel=True)


@app.get("/v1/models")
def models():
    names = [MODEL_ID]
    if os.environ.get("OCR_JEV_URL"):
        names.append(jev.JEV_MODEL)
    return {"object": "list", "data": [{"id": name, "object": "model", "owned_by": "self-hosted"} for name in names]}


@app.post("/v1/chat/completions")
async def score(request: Request):
    async with upload_form(request, SOURCE_LIMIT, max_files=128) as form:
        if set(form) != {"file", "request"} or len(form.getlist("request")) != 1:
            raise ApiError()
        try:
            options = json.loads(form["request"])
        except (ValueError, TypeError) as exc:
            raise ApiError() from exc
        images = [await read_upload(upload, IMAGE_LIMIT) for upload in form.getlist("file")]
    if sum(map(len, images)) > SOURCE_LIMIT:
        raise ApiError(413, "imageParseFileTooLarge")
    return await run_in_threadpool(jev.score, images, options)
