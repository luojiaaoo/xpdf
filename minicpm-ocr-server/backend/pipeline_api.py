import json
import os
import queue
import re
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

import minicpmvocr
import numpy as np
from PIL import Image
from minicpmvocr import create_backend, create_layout_detector, load_config, pipelined_run
from minicpmvocr.pipeline._response import RESPONSE_DIRNAME, rotation_record
from minicpmvocr.pipeline.upright import build_upright_pool

from api_input import ApiError
from recognition_client import SERVED_MODEL, VLLM_URL, OcrService

DATA_DIR = Path(os.environ.get("OCRWEB_DATA_DIR", "/data"))
MODEL_ID = "MiniCPM-OCR-1.0"
CONFIG_PATH = Path(minicpmvocr.__file__).parent / "configs" / "minicpmvocr.yaml"
_FENCE = re.compile(r"^```(?:json)?\s*([\s\S]*?)\s*```$", re.IGNORECASE)


def normalize_fields(fields):
    if not isinstance(fields, list) or not 1 <= len(fields) <= 20:
        raise ApiError(400, "imageParseKieFieldsInvalid")
    if any(not isinstance(field, str) or not field.strip() or any(c in field for c in "\"'\n\r")
           for field in fields):
        raise ApiError(400, "imageParseKieFieldsInvalid")
    fields = [field.strip() for field in fields]
    if len(set(fields)) != len(fields):
        raise ApiError(400, "imageParseKieFieldsInvalid")
    return fields


class OcrPipeline:
    def __init__(self):
        self.ocr = OcrService()
        self.engine = None
        self.detectors = queue.Queue()
        self.rotation = None
        self.model_lock = threading.Lock()
        self.rotation_lock = threading.Lock()

    def _layout_engine(self, cfg):
        with self.model_lock:
            if self.engine is None:
                engine = create_backend(cfg)
                engine.start()
                count = max(1, int(os.environ.get("OCR_LAYOUT_WORKERS", "1")))
                # The SDK prompt map applies per-request seal settings. Keep the shared layout pool reusable.
                layout = dict(cfg["layout"], use_seal_recognition=True)
                detectors = [create_layout_detector(layout) for _ in range(count)]
                for detector in detectors:
                    detector.start()
                for detector in detectors:
                    self.detectors.put(detector)
                self.engine = engine
            return self.engine

    def _upright(self):
        with self.rotation_lock:
            if self.rotation is None:
                root = Path(os.environ["OCR_UPRIGHT_DIR"])
                self.rotation = build_upright_pool({"upright": {
                    "model_dir": str(root / "PP-LCNet_x1_0_doc_ori"),
                    "det_model_dir": str(root / "PP-OCRv5_mobile_det"),
                    "textline_model_dir": str(root / "PP-LCNet_x1_0_textline_ori"),
                    "device": os.environ.get("OCR_UPRIGHT_DEVICE", "cpu"),
                }}, workers=1)
            return self.rotation

    def document_page(self, image, index, *, upright, recognize_seal):
        with TemporaryDirectory(prefix="page-", dir=DATA_DIR) as temp:
            source = Path(temp) / "page.png"
            image.save(source, compress_level=1)
            cfg = load_config(str(CONFIG_PATH), {
                "run": {"run_root": temp, "run_tag": "result"},
                "input": {"file_path": str(source)},
                "engine": {
                    "server_url": VLLM_URL,
                    "model_name": SERVED_MODEL,
                    "startup_timeout_sec": int(os.environ.get("OCR_STARTUP_TIMEOUT_SEC", "15")),
                },
                "layout": {"use_seal_recognition": recognize_seal},
                "upright": {"enabled": upright},
                "pipeline": {"overlap_layout": True},
                "markdown": {"image_render": "placeholder"},
            })
            engine = self._layout_engine(cfg)
            rotation = self._upright() if upright else None
            detector = self.detectors.get()
            try:
                pipelined_run(cfg, resources={"detectors": [detector], "engine": engine, "upright": rotation})
            finally:
                self.detectors.put(detector)
            result = Path(cfg["_meta"]["run_dir"]) / RESPONSE_DIRNAME / "page.json"
            if not result.is_file():
                raise ApiError(502, "imageParseInvalidResult", "server_error")
            page = json.loads(result.read_text(encoding="utf-8"))
        page["metadata"] = {"page_index": index}
        return page

    def kie_page(self, image, index, *, upright, fields):
        rotation = rotation_record(None)
        if upright:
            pixels, record = self._upright().correct(np.asarray(image))
            image = Image.fromarray(pixels)
            rotation = rotation_record(record)
        names = ", ".join(f'"{field}"' for field in fields)
        prompt = (f"Extract the {names}. Format the output as a JSON object with keys: {names}. "
                  'If an item is not in the image, use "###".')
        text = self.ocr.recognize(image, prompt=prompt, max_new_tokens=1024, slice_nums=9)["text"].strip()
        fence = _FENCE.match(text)
        if fence:
            text = fence.group(1).strip()
        width, height = image.size
        bbox = [0, 0, width, height]
        return {
            "metadata": {"page_index": index},
            "choices": [{"message": {"content": text}}],
            "ocr": {"mode": "kie", "fields": fields, "image_width": width, "image_height": height,
                    "blocks": [{"order": 0, "label": "kie", "bbox": bbox, "regions": [bbox],
                                "content": text, "status": "ok"}], "rotation": rotation},
        }

    def parse(self, kind, image, index, options):
        if kind == "kie":
            return self.kie_page(image, index, **options)
        return self.document_page(image, index, **options)
