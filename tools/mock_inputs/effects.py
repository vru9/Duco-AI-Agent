"""Physical-world degradations for clean document renders.

All functions take and return RGB float32 images in [0, 1] and are deterministic for a given
numpy Generator. Three end-to-end looks are provided:

* ``flatbed_scan``  - a crumpled sheet pressed onto a flatbed scanner (PT invoice)
* ``phone_photo``   - a tri-folded sheet photographed on a desk at an angle (surgeon estimate)
* ``scanner_app``   - a phone "document scanner" app output, contrast-boosted (MRI referral slip)
"""

from __future__ import annotations

import cv2
import numpy as np

Rng = np.random.Generator


# --------------------------------------------------------------------------- primitives

def smooth_noise(h: int, w: int, cell: float, rng: Rng) -> np.ndarray:
    """Band-limited noise with features roughly ``cell`` pixels wide, zero mean, unit-ish std."""
    gh, gw = max(2, int(round(h / cell)) + 2), max(2, int(round(w / cell)) + 2)
    grid = rng.standard_normal((gh, gw)).astype(np.float32)
    return cv2.resize(grid, (w, h), interpolation=cv2.INTER_CUBIC)


def fractal_noise(h: int, w: int, base_cell: float, octaves: int, rng: Rng) -> np.ndarray:
    out = np.zeros((h, w), np.float32)
    amp, cell, norm = 1.0, base_cell, 0.0
    for _ in range(octaves):
        out += amp * smooth_noise(h, w, cell, rng)
        norm += amp
        amp *= 0.5
        cell /= 2.0
    return out / norm


def paper_tone(img: np.ndarray, rng: Rng, tint=(0.985, 0.972, 0.94), grain: float = 0.012, age: float = 0.025) -> np.ndarray:
    """Off-white paper, fibre grain and faint blotchy ageing. Ink is darkened multiplicatively."""
    h, w = img.shape[:2]
    paper = np.ones((h, w, 3), np.float32) * np.array(tint, np.float32)
    blotch = fractal_noise(h, w, max(h, w) / 5, 4, rng)[..., None]
    paper *= 1.0 - age * (0.5 + 0.5 * blotch) * np.array([0.6, 0.9, 1.6], np.float32)
    paper += grain * rng.standard_normal((h, w, 1)).astype(np.float32)
    return np.clip(img * paper, 0, 1)


def crease_heightmap(h: int, w: int, rng: Rng, n: int, length=(0.08, 0.45), width_px=(3.0, 22.0),
                     slope=(0.15, 0.6)) -> np.ndarray:
    """Height field made of ``n`` creases.

    Each crease is a narrow ridge or valley (a kink in the surface normal) that fades out along its
    length, which is what a crumpled-then-flattened sheet looks like: thin light/dark line pairs on an
    otherwise mostly flat page.
    """
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    H = np.zeros((h, w), np.float32)
    diag = float(np.hypot(h, w))
    for _ in range(n):
        px, py = rng.uniform(0, w), rng.uniform(0, h)
        th = rng.uniform(0, np.pi)
        tx, ty = np.cos(th), np.sin(th)
        d = (xx - px) * -ty + (yy - py) * tx            # distance across the crease
        t = (xx - px) * tx + (yy - py) * ty             # distance along the crease
        half = rng.uniform(*length) * diag / 2
        along = np.clip(1.0 - (t / half) ** 2, 0.0, 1.0) ** 0.6
        wd = rng.uniform(*width_px)
        s = rng.uniform(*slope) * rng.choice([-1.0, 1.0])
        H += s * along * wd * np.tanh(np.abs(d) / wd)
    return H


def shade_from_height(H: np.ndarray, light=(-0.45, -0.6, 0.66), strength: float = 1.0) -> np.ndarray:
    """Lambertian shading of a height field. Returns a multiplicative map centred on 1."""
    gy, gx = np.gradient(H)
    lx, ly, lz = light
    n = np.sqrt(gx * gx + gy * gy + 1.0)
    lam = (-gx * lx - gy * ly + lz) / n
    lam = lam / np.median(lam)
    return 1.0 + strength * (lam - 1.0)


def displace(img: np.ndarray, dx: np.ndarray, dy: np.ndarray, border=(1, 1, 1)) -> np.ndarray:
    h, w = img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    return cv2.remap(img, xx + dx, yy + dy, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=border)


def coffee_ring(img: np.ndarray, rng: Rng, centre, radius: float, strength: float = 0.18) -> np.ndarray:
    h, w = img.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    wob = smooth_noise(h, w, radius / 2, rng) * radius * 0.05
    r = np.hypot(xx - centre[0], yy - centre[1]) + wob
    ring = np.exp(-((r - radius) / (radius * 0.025)) ** 2)
    fill = (r < radius).astype(np.float32) * 0.22
    stain = cv2.GaussianBlur(ring + fill, (0, 0), radius * 0.01 + 1)
    stain *= 0.6 + 0.4 * (smooth_noise(h, w, radius / 3, rng) * 0.5 + 0.5)
    tint = np.array([0.35, 0.55, 0.85], np.float32)
    return np.clip(img * (1 - strength * stain[..., None] * tint), 0, 1)


def place_on_background(sheet: np.ndarray, bg: np.ndarray, dst_quad: np.ndarray, shadow: float, shadow_blur: float,
                        shadow_offset=(10, 14)) -> np.ndarray:
    """Perspective-warp ``sheet`` onto ``bg`` at ``dst_quad`` (TL, TR, BR, BL) with a soft drop shadow."""
    h, w = sheet.shape[:2]
    H, W = bg.shape[:2]
    src = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
    M = cv2.getPerspectiveTransform(src, np.float32(dst_quad))
    warped = cv2.warpPerspective(sheet, M, (W, H), flags=cv2.INTER_AREA if w > W else cv2.INTER_CUBIC)
    mask = cv2.warpPerspective(np.ones((h, w), np.float32), M, (W, H), flags=cv2.INTER_LINEAR)
    sh = cv2.GaussianBlur(mask, (0, 0), shadow_blur)
    sh = np.roll(sh, shadow_offset, axis=(0, 1))
    out = bg * (1 - shadow * sh[..., None])
    mask = cv2.GaussianBlur(mask, (0, 0), 0.7)[..., None]
    return out * (1 - mask) + warped * mask


def jpeg_roundtrip(img: np.ndarray, quality: int) -> np.ndarray:
    u8 = cv2.cvtColor((np.clip(img, 0, 1) * 255).astype(np.uint8), cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(".jpg", u8, [cv2.IMWRITE_JPEG_QUALITY, quality])
    back = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    return cv2.cvtColor(back, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0


def unsharp(img: np.ndarray, sigma: float, amount: float) -> np.ndarray:
    blur = cv2.GaussianBlur(img, (0, 0), sigma)
    return np.clip(img + amount * (img - blur), 0, 1)


def wood_desk(h: int, w: int, rng: Rng) -> np.ndarray:
    """Procedural walnut-ish desk surface."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    warp = fractal_noise(h, w, w / 3, 4, rng) * 60 + fractal_noise(h, w, 80, 2, rng) * 6
    rings = np.sin((xx * 0.9 + yy * 0.12 + warp) / 11.0)
    fine = fractal_noise(h, w, 6, 2, rng)
    streak = cv2.resize(rng.standard_normal((h // 40 + 2, w // 2 + 2)).astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC)
    v = 0.5 + 0.12 * rings + 0.06 * fine + 0.08 * streak
    v = np.clip(v, 0, 1)[..., None]
    dark = np.array([0.16, 0.09, 0.05], np.float32)
    light = np.array([0.42, 0.26, 0.15], np.float32)
    return dark + (light - dark) * v


# --------------------------------------------------------------------------- end-to-end looks

def flatbed_scan(page: np.ndarray, rng: Rng, out_width: int = 1700) -> np.ndarray:
    """Crumpled paper flattened on a scanner glass, lid slightly lifted."""
    img = paper_tone(page, rng, tint=(0.988, 0.976, 0.948), grain=0.010, age=0.035)
    h, w = img.shape[:2]

    # Crumple: many short creases plus soft large-scale buckling.
    H = crease_heightmap(h, w, rng, n=42, length=(0.06, 0.5), width_px=(2.5, 18.0), slope=(0.08, 0.45))
    H += fractal_noise(h, w, 45, 3, rng) * 2.2                # fine wrinkling
    H += fractal_noise(h, w, max(h, w) / 3, 2, rng) * 30      # gentle large-scale buckling
    H = cv2.GaussianBlur(H, (0, 0), 1.0)
    shade = shade_from_height(H, light=(-0.5, -0.55, 0.67), strength=0.42)
    # Text lines wobble a little where the paper never fully flattened.
    img = displace(img, smooth_noise(h, w, 260, rng) * 2.2, smooth_noise(h, w, 260, rng) * 2.2)
    img = np.clip(img * shade[..., None], 0, 1)

    img = coffee_ring(img, rng, centre=(w * 0.83, h * 0.12), radius=w * 0.075, strength=0.3)

    # Place on scanner bed: lid gap darkens toward the edges, slight skew.
    pad_x, pad_y = int(w * 0.035), int(h * 0.03)
    W, Hh = w + 2 * pad_x, h + 2 * pad_y
    yy, xx = np.mgrid[0:Hh, 0:W].astype(np.float32)
    edge = np.minimum(np.minimum(xx, W - xx), np.minimum(yy, Hh - yy)) / (0.06 * W)
    bed = (0.30 + 0.45 * np.clip(edge, 0, 1))[..., None] * np.array([0.93, 0.94, 0.96], np.float32)
    ang = np.deg2rad(rng.uniform(1.0, 1.8))
    cx, cy = W / 2 + rng.uniform(-6, 6), Hh / 2 + rng.uniform(-6, 6)
    corners = np.float32([[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]])
    rot = np.float32([[np.cos(ang), -np.sin(ang)], [np.sin(ang), np.cos(ang)]])
    quad = corners @ rot.T + np.float32([cx, cy])
    quad += rng.uniform(-4, 4, quad.shape).astype(np.float32)
    img = place_on_background(img, bed, quad, shadow=0.35, shadow_blur=10, shadow_offset=(4, 6))

    # Edge-of-sheet lift: the crumpled border doesn't touch the glass and goes darker.
    m = cv2.warpPerspective(np.ones((h, w), np.float32),
                            cv2.getPerspectiveTransform(np.float32([[0, 0], [w, 0], [w, h], [0, h]]), quad), (W, Hh))
    inner = cv2.GaussianBlur(cv2.erode(m, np.ones((25, 25), np.uint8)), (0, 0), 18)
    img *= (0.86 + 0.14 * inner)[..., None]

    # Scanner optics and sensor.
    img = cv2.GaussianBlur(img, (0, 0), 0.55)
    img += 0.008 * rng.standard_normal(img.shape).astype(np.float32)
    streak_x = int(rng.uniform(0.25, 0.7) * W)
    img[:, streak_x:streak_x + 2] *= 0.94                    # dust line on the glass
    img = np.clip((img - 0.03) / 0.95, 0, 1) ** 1.04          # scanner auto-levels

    scale = out_width / img.shape[1]
    img = cv2.resize(img, (out_width, int(round(img.shape[0] * scale))), interpolation=cv2.INTER_AREA)
    return jpeg_roundtrip(img, 72)                            # most "scans" have been through JPEG once


def phone_photo(page: np.ndarray, rng: Rng, out_size=(2250, 3000)) -> np.ndarray:
    """Tri-folded sheet lying on a desk, shot hand-held from slightly off-axis under a warm lamp."""
    img = paper_tone(page, rng, tint=(0.99, 0.985, 0.97), grain=0.008, age=0.012)
    h, w = img.shape[:2]

    # Two horizontal folds (letter fold) + a little handling wear.
    yy = np.mgrid[0:h, 0:w][0].astype(np.float32)
    H = np.zeros((h, w), np.float32)
    for frac, sign in ((1 / 3, 1.0), (2 / 3, -1.0)):
        y0 = frac * h + rng.uniform(-8, 8)
        H += sign * 0.06 * np.abs(yy - y0)
    H += crease_heightmap(h, w, rng, n=8, length=(0.05, 0.25), width_px=(3.0, 12.0), slope=(0.05, 0.2))
    H += fractal_noise(h, w, max(h, w) / 3, 2, rng) * 10
    shade = shade_from_height(cv2.GaussianBlur(H, (0, 0), 1.5), light=(0.35, -0.75, 0.56), strength=0.5)
    img = np.clip(img * shade[..., None], 0, 1)

    W, Hh = out_size
    desk = wood_desk(Hh, W, rng)
    # Sheet occupies most of the frame, keystoned because the phone is tilted toward the top.
    mx, my = W * 0.07, Hh * 0.05
    quad = np.float32([
        [mx + W * 0.06, my + Hh * 0.02],
        [W - mx - W * 0.03, my],
        [W - mx + W * 0.02, Hh - my - Hh * 0.01],
        [mx - W * 0.03, Hh - my + Hh * 0.005],
    ]) + rng.uniform(-14, 14, (4, 2)).astype(np.float32)
    rot = np.deg2rad(rng.uniform(-2.5, -1.2))
    c = quad.mean(axis=0)
    R = np.float32([[np.cos(rot), -np.sin(rot)], [np.sin(rot), np.cos(rot)]])
    quad = (quad - c) @ R.T + c
    img = place_on_background(img, desk, quad, shadow=0.55, shadow_blur=22, shadow_offset=(18, 26))

    # Lighting: warm lamp from upper-left, falloff, and the photographer's hand/phone shadow at lower right.
    yy, xx = np.mgrid[0:Hh, 0:W].astype(np.float32)
    lamp = 1.08 - 0.32 * np.hypot((xx - W * 0.15) / W, (yy - Hh * 0.05) / Hh)
    blob = np.zeros((Hh, W), np.float32)
    pts = np.int32([[W * 0.62, Hh], [W * 0.78, Hh * 0.80], [W * 1.05, Hh * 0.70], [W * 1.05, Hh]])
    cv2.fillPoly(blob, [pts], 1.0)
    blob = cv2.GaussianBlur(blob, (0, 0), W * 0.06)
    light = lamp * (1 - 0.38 * blob)
    img = img * light[..., None] * np.array([1.05, 1.0, 0.9], np.float32)

    # Optics: tilt causes the far (top) edge to be softer; vignette; sensor noise; phone over-sharpening.
    soft = cv2.GaussianBlur(img, (0, 0), 2.0)
    depth = np.clip(1 - yy / (Hh * 0.45), 0, 1)[..., None] ** 1.5
    img = img * (1 - depth) + soft * depth
    vig = 1 - 0.22 * (np.hypot((xx - W / 2) / (W / 2), (yy - Hh / 2) / (Hh / 2)) / 1.414) ** 2
    img *= vig[..., None]
    lum_noise = rng.standard_normal((Hh, W, 1)).astype(np.float32) * 0.012
    chroma = cv2.GaussianBlur(rng.standard_normal((Hh, W, 3)).astype(np.float32), (0, 0), 1.2) * 0.01
    img = img + lum_noise + chroma
    return unsharp(np.clip(img, 0, 1), sigma=1.6, amount=0.55)   # caller encodes the JPEG


def scanner_app(page: np.ndarray, rng: Rng, out_width: int = 1240) -> np.ndarray:
    """Phone scanner app output: de-skewed but imperfect, whitened background, boosted contrast."""
    img = paper_tone(page, rng, tint=(0.99, 0.98, 0.95), grain=0.01, age=0.02)
    h, w = img.shape[:2]
    H = crease_heightmap(h, w, rng, n=10, length=(0.1, 0.5), width_px=(3.0, 14.0), slope=(0.08, 0.3))
    H += fractal_noise(h, w, max(h, w) / 3, 2, rng) * 8
    img = np.clip(img * shade_from_height(H, strength=0.45)[..., None], 0, 1)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    img *= (1.0 - 0.18 * (xx / w) * (yy / h))[..., None]     # uneven room light

    # Residual perspective after the app's auto-crop: corners off by a few pixels.
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = src + rng.uniform(-0.012, 0.012, (4, 2)).astype(np.float32) * np.float32([w, h])
    img = cv2.warpPerspective(img, cv2.getPerspectiveTransform(src, dst), (w, h), borderMode=cv2.BORDER_REPLICATE)

    # "Magic colour" enhancement: divide by estimated background, then a contrast curve.
    bgest = cv2.GaussianBlur(cv2.dilate(img, np.ones((15, 15), np.uint8)), (0, 0), 25)
    img = np.clip(img / np.maximum(bgest, 1e-3), 0, 1)
    img = np.clip((img - 0.12) / 0.83, 0, 1) ** 1.35
    img = unsharp(img, 1.0, 0.6)
    scale = out_width / w
    img = cv2.resize(img, (out_width, int(round(h * scale))), interpolation=cv2.INTER_AREA)
    return jpeg_roundtrip(img, 78)
