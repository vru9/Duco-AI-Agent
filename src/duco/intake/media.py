"""Type sniffing, per-page PDF routing, OpenCV preprocessing and RapidOCR."""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from ..config import get_settings

TEXT_LAYER_MIN_CHARS = 50
RENDER_DPI = 200


def sniff(path: Path) -> str:
    head = Path(path).read_bytes()[:16]
    if head.startswith(b"%PDF"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    try:
        Path(path).read_bytes().decode("utf-8")
        return "text/plain"
    except UnicodeDecodeError:
        return "application/octet-stream"


@dataclass
class PageRoute:
    page: int
    kind: str
    chars: int = 0
    text: str = ""
    image: np.ndarray | None = field(default=None, repr=False)


def route_pdf(path: Path) -> list[PageRoute]:
    routes = []
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc):
            text = page.get_text()
            n = len(text.strip())
            if n > TEXT_LAYER_MIN_CHARS:
                routes.append(PageRoute(page=i + 1, kind="text", chars=n, text=text))
            else:
                pix = page.get_pixmap(dpi=RENDER_DPI)
                img = cv2.imdecode(np.frombuffer(pix.tobytes("png"), np.uint8), cv2.IMREAD_COLOR)
                routes.append(PageRoute(page=i + 1, kind="image", chars=n, image=img))
    return routes


def route(path: Path, media_type: str) -> list[PageRoute]:
    if media_type == "application/pdf":
        return route_pdf(path)
    if media_type.startswith("image/"):
        return [PageRoute(page=1, kind="image", image=load_image(path))]
    return []


def load_image(path: Path) -> np.ndarray:
    img = cv2.imdecode(np.frombuffer(Path(path).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"cannot decode image {path}")
    return img


def page_image(path: Path, page: int) -> np.ndarray:
    if sniff(path) == "application/pdf":
        with pymupdf.open(path) as doc:
            pix = doc[page - 1].get_pixmap(dpi=RENDER_DPI)
            return cv2.imdecode(np.frombuffer(pix.tobytes("png"), np.uint8), cv2.IMREAD_COLOR)
    return load_image(path)


def encode_jpeg(img: np.ndarray, max_side: int = 2000, quality: int = 88) -> bytes:
    h, w = img.shape[:2]
    s = min(1.0, max_side / max(h, w))
    if s < 1.0:
        img = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("jpeg encode failed")
    return buf.tobytes()


def _order(pts: np.ndarray) -> np.ndarray:
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], np.float32)


def find_document_quad(img: np.ndarray) -> np.ndarray | None:
    h, w = img.shape[:2]
    scale = 1000 / max(h, w)
    small = cv2.resize(img, (int(w * scale), int(h * scale)))
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (7, 7), 0)
    area_total = small.shape[0] * small.shape[1]
    _, otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    otsu = cv2.morphologyEx(otsu, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    edges = cv2.dilate(cv2.Canny(gray, 50, 150), np.ones((3, 3), np.uint8), iterations=2)
    for mask in (otsu, edges):
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:5]:
            approx = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                frac = cv2.contourArea(approx) / area_total
                if 0.2 <= frac <= 0.95:
                    return _order(approx.reshape(4, 2).astype(np.float32) / scale)
    return None


def warp_quad(img: np.ndarray, quad: np.ndarray) -> np.ndarray:
    tl, tr, br, bl = quad
    w = int(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl)))
    h = int(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl)))
    dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)
    return cv2.warpPerspective(img, cv2.getPerspectiveTransform(quad, dst), (w, h))


def skew_angle(img: np.ndarray) -> float:
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 50, 150)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 720, threshold=200, minLineLength=img.shape[1] // 4, maxLineGap=10)
    if lines is None:
        return 0.0
    angles = []
    for x1, y1, x2, y2 in lines.reshape(-1, 4):
        a = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        if abs(a) < 10:
            angles.append(a)
    return float(np.median(angles)) if angles else 0.0


def deskew(img: np.ndarray) -> tuple[np.ndarray, float]:
    a = skew_angle(img)
    if abs(a) < 0.1:
        return img, 0.0
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0)
    return cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE), a


def clahe(img: np.ndarray) -> np.ndarray:
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    lab[:, :, 0] = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(lab[:, :, 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def cache_dir() -> Path:
    d = get_settings().root / "out" / ".cache" / "intake"
    d.mkdir(parents=True, exist_ok=True)
    return d


def preprocess(img: np.ndarray) -> tuple[np.ndarray, list[str]]:
    key = hashlib.sha1(img.tobytes()).hexdigest()[:16]
    cached = cache_dir() / f"{key}.jpg"
    steps: list[str] = []
    try:
        out = img
        quad = find_document_quad(img)
        if quad is not None:
            out = warp_quad(img, quad)
            steps.append("opencv:quad-warp")
        else:
            out, a = deskew(img)
            steps.append(f"opencv:deskew({a:.2f}deg)" if a else "opencv:deskew(none)")
        out = clahe(out)
        steps.append("opencv:clahe")
    except cv2.error:
        return img, ["opencv:failed-kept-original"]
    if not cached.exists():
        cv2.imwrite(str(cached), out, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return out, steps


@dataclass
class OcrToken:
    text: str
    conf: float
    bbox: tuple[float, float, float, float]


_ocr = None
_ocr_lock = threading.Lock()


def ocr(img: np.ndarray) -> list[OcrToken]:
    global _ocr
    from rapidocr_onnxruntime import RapidOCR

    with _ocr_lock:
        if _ocr is None:
            _ocr = RapidOCR()
        result, _ = _ocr(img)
    h, w = img.shape[:2]
    tokens = []
    for box, text, conf in result or []:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        tokens.append(OcrToken(text=text, conf=float(conf),
                               bbox=(max(0.0, min(xs) / w), max(0.0, min(ys) / h),
                                     min(1.0, max(xs) / w), min(1.0, max(ys) / h))))
    return tokens
