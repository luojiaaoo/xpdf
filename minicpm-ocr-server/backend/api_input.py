from contextlib import asynccontextmanager
from io import BytesIO

import pymupdf
from PIL import Image, UnidentifiedImageError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

MIB = 1024 * 1024
IMAGE_LIMIT = 24 * MIB
SOURCE_LIMIT = 64 * MIB
PAGE_LIMIT = 500
RENDER_SCALE = 2  # 144 DPI
IMAGE_FORMATS = {"PNG", "JPEG", "GIF", "BMP", "WEBP"}


class ApiError(Exception):
    def __init__(self, status=400, message="imageParseInvalidRequest", code="invalid_request_error"):
        super().__init__(message)
        self.status = status
        self.code = code


class _BodyTooLarge(MultiPartException):
    pass


@asynccontextmanager
async def upload_form(request, limit, *, max_files=1):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise ApiError()
    # Allow multipart framing and textual options in addition to the source limit.
    request_limit = limit + MIB
    length = request.headers.get("content-length", "")
    if length.isdecimal() and int(length) > request_limit:
        raise ApiError(413, "imageParseFileTooLarge")

    async def bounded_stream():
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > request_limit:
                raise _BodyTooLarge("source exceeds size limit")
            yield chunk

    parser = MultiPartParser(request.headers, bounded_stream(), max_files=max_files, max_fields=6,
                             max_part_size=256 * 1024)
    try:
        form = await parser.parse()
    except _BodyTooLarge as exc:
        raise ApiError(413, "imageParseFileTooLarge") from exc
    except MultiPartException as exc:
        raise ApiError() from exc
    try:
        yield form
    finally:
        await form.close()


async def read_upload(upload, limit):
    if not isinstance(upload, UploadFile):
        raise ApiError()
    if upload.size is not None and upload.size > limit:
        raise ApiError(413, "imageParseFileTooLarge")
    data = await upload.read(limit + 1)
    if not data:
        raise ApiError()
    if len(data) > limit:
        raise ApiError(413, "imageParseFileTooLarge")
    return data


def check_dimensions(width, height):
    if not width or not height or max(width, height) > 8192 or width * height > 40_000_000:
        raise ApiError(413, "imageParsePageTooLarge")


def open_image(data, allowed=IMAGE_FORMATS):
    if len(data) > IMAGE_LIMIT:
        raise ApiError(413, "imageParseFileTooLarge")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format not in allowed:
                raise ApiError()
            check_dimensions(*image.size)
            return image.convert("RGB")
    except Image.DecompressionBombError as exc:
        raise ApiError(413, "imageParsePageTooLarge") from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ApiError() from exc


def source_info(data, allow_pdf):
    if b"%PDF-" not in data[:1024]:
        open_image(data).close()
        return False, 1
    if not allow_pdf:
        raise ApiError()
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if not doc.is_pdf or doc.needs_pass or not doc.page_count:
                raise ApiError()
            if doc.page_count > PAGE_LIMIT:
                raise ApiError(413, "imageParseTooManyPages")
            for page in doc:
                rect = (page.rect * pymupdf.Matrix(RENDER_SCALE, RENDER_SCALE)).irect
                check_dimensions(rect.width, rect.height)
            return True, doc.page_count
    except (RuntimeError, ValueError) as exc:
        raise ApiError() from exc


def iter_pages(data, is_pdf, first):
    if not is_pdf:
        if first == 0:
            with open_image(data) as image:
                yield 0, image
        return

    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for index in range(first, doc.page_count):
            pixmap = doc[index].get_pixmap(dpi=144, alpha=False, colorspace=pymupdf.csRGB)
            with Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples) as image:
                yield index, image
