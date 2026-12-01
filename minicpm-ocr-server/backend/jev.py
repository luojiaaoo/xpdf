import base64
import json
import os
import time
import uuid

import requests

from api_input import ApiError, SOURCE_LIMIT, open_image

JEV_MODEL = "MiniCPM-OCR-Jev"
CATEGORIES = {"text", "formula", "table"}


def score(images, request):
    if not isinstance(request, dict) or request.get("model") != JEV_MODEL:
        raise ApiError(404, "modelNotFound", "model_not_found")
    if request.get("stream", False) is not False:
        raise ApiError(400, "streamNotSupported")
    options = request.get("minicpm_ocr_jev", {})
    if not isinstance(options, dict) or options.get("input_form", "ternary") != "ternary":
        raise ApiError(400, "invalidScoringOptions")
    mode = options.get("mode", "score")
    if mode not in ("score", "score_best", "score_best_batch"):
        raise ApiError(400, "invalidScoringMode")

    encoded = []
    for data in images:
        open_image(data, {"PNG", "JPEG"}).close()
        encoded.append(base64.b64encode(data).decode("ascii"))

    image_bytes = 0

    def image_at(index, *, in_payload=False):
        nonlocal image_bytes
        if type(index) is not int or not 0 <= index < len(encoded):
            raise ApiError(422, "invalidImageIndex")
        if in_payload:
            image_bytes += len(images[index])
            if image_bytes > SOURCE_LIMIT:
                raise ApiError(413, "imageParseFileTooLarge")
        return encoded[index]

    messages = request.get("messages")
    if not isinstance(messages, list) or not messages or not all(isinstance(row, dict) for row in messages):
        raise ApiError(400, "moderation_invalid_input")
    texts, indexes = [], []
    for message in messages:
        if message.get("role") != "user":
            continue
        parts = message.get("content")
        if isinstance(parts, str):
            texts.append(parts)
            continue
        if not isinstance(parts, list) or not all(isinstance(part, dict) for part in parts):
            raise ApiError(400, "moderation_invalid_input")
        for part in parts:
            if part.get("type") == "text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif part.get("type") == "image_url":
                spec = part.get("image_url")
                if not isinstance(spec, dict) or set(spec) != {"file_index"}:
                    raise ApiError(422, "invalidImageIndex")
                image_at(spec["file_index"])
                indexes.append(spec["file_index"])
            else:
                raise ApiError(400, "moderation_invalid_input")
    text = "\n".join(texts)
    if not text.strip() or (not indexes and len(images) != 1):
        raise ApiError(400, "moderation_invalid_input")

    def item(row, index, single):
        category = row.get("category", "text")
        if not isinstance(category, str) or category not in CATEGORIES:
            raise ApiError(422, "invalidScoringCategory")
        default_image = (indexes[0] if indexes else 0) if single else None
        case_id = row.get("case_id", str(index))
        if not isinstance(case_id, str) or not case_id.strip():
            raise ApiError(422, "invalidCaseId")
        block = {"case_id": case_id, "category": category,
                 "image": image_at(row.get("image", default_image), in_payload=True)}
        if mode == "score":
            candidate = row.get("ocr_text", text if single else None)
            if not isinstance(candidate, str) or not candidate.strip():
                raise ApiError(422, "invalidOcrText")
            block["ocr_text"] = candidate
            if "render_image" in row:
                block["render_image"] = image_at(row["render_image"], in_payload=True)
        else:
            candidates = row.get("candidates", [text] if single else None)
            if not isinstance(candidates, list) or not candidates or not all(isinstance(s, str) for s in candidates):
                raise ApiError(422, "invalidCandidates")
            block.update(candidates=candidates, input_form="ternary")
            if "render_images" in row:
                renders = row["render_images"]
                if not isinstance(renders, list) or len(renders) != len(candidates):
                    raise ApiError(422, "invalidRenderImages")
                block["render_images"] = [image_at(i, in_payload=True) for i in renders]
        return block

    rows = options.get("items")
    if mode == "score_best_batch" or "items" in options:
        if (mode == "score_best" or not isinstance(rows, list) or not 1 <= len(rows) <= 64
                or not all(isinstance(row, dict) for row in rows)):
            raise ApiError(400, "invalidScoringItems")
        items = [item(row, index, False) for index, row in enumerate(rows)]
    else:
        items = [item(options, 0, True)]

    if sum(len(row.get("candidates", [None])) for row in items) > 64:
        raise ApiError(400, "tooManyScoringCandidates")
    if len({row["case_id"] for row in items}) != len(items):
        raise ApiError(422, "duplicateCaseId")

    payload = {"input_form": "ternary", "items": items}
    if mode == "score" and "threshold" in options:
        threshold = options["threshold"]
        if type(threshold) not in (int, float) or not 0 <= threshold <= 1:
            raise ApiError(422, "invalidScoringThreshold")
        payload["threshold"] = threshold
    if mode == "score_best":
        payload = items[0]

    base = os.environ.get("OCR_JEV_URL", "").rstrip("/")
    if not base:
        raise ApiError(503, "scoringUnavailable", "server_error")
    key = os.environ.get("OCR_JEV_API_KEY", "").strip()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(f"{base}/v1/rm/{mode}", json=payload, headers=headers,
                                    timeout=(5, 300), allow_redirects=False)
            if response.status_code in (400, 413, 422, 429):
                raise ApiError(response.status_code, "scoringRequestRejected")
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict) or not ("results" in result or "best_index" in result):
                raise ValueError("invalid scoring response")
    except (requests.RequestException, ValueError) as exc:
        raise ApiError(502, "scoringUnavailable", "server_error") from exc
    usage = result.pop("usage", None)
    completion = {
        "id": f"chatcmpl-{uuid.uuid4().hex}", "object": "chat.completion",
        "created": int(time.time()), "model": "minicpm-ocr-jev",
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": json.dumps(result, ensure_ascii=False)}}],
    }
    if usage is not None:
        completion["usage"] = usage
    return completion
