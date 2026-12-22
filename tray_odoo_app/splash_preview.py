"""Live model picture for the reading splash.

Instead of a predefined gallery render, the splash can show the model
that is actually being read: the preview Inventor stores inside every
.iam / .ipt (the picture Windows Explorer shows), with its plain
background cut away so the model still "breaks out" of the card.

Everything here is best-effort and runs on a background thread:
* no preview, a tiny preview, or a background that can't be removed
  cleanly -> ``None`` and the splash keeps the random gallery model;
* results are cached per file (path + modified time + size), so the
  next read of the same file is instant.

Source, best first: a high-resolution render of the document's current
view in Inventor (sharp), then the small preview saved in the file.

To go back to gallery models only, set ``LIVE_PREVIEW_ENABLED = False``;
to skip the Inventor render only, ``CAPTURE_FROM_INVENTOR = False``.
"""
from __future__ import annotations

import os
import threading
from collections import deque
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QImage

from .logger import get_logger

log = get_logger()

LIVE_PREVIEW_ENABLED = True

REQUEST_SIZE = 768      # asked from the shell thumbnail provider
WORK_MAX = 1200         # processing resolution (longest side)
CAPTURE_FROM_INVENTOR = True     # high-res render of the open document's view
CAPTURE_MAX = 1200      # longest side of that render
MIN_SIDE = 96           # smaller previews would look blurry on the splash
_CACHE_VERSION = "v9"   # v9: captures made with the clean view (old ones had shadows / boxes)
CLEAN_VIEW_FOR_CAPTURE = True    # hide selection, sketches, work planes/axes/points while capturing

# Background detection (per-channel max difference, 0-255)
_STEP_TOL = 6           # neighbour-to-neighbour (handles soft gradients)
_SURF_TOL = 20          # pixel vs. the fitted background colour at its position
_HOLE_TOL = 7           # enclosed hole vs. the fitted background colour
_HOLE_MIN = 25          # ignore tiny specks (mask resolution)
_LEFTOVER_TOL = 10      # "still looks like background"...
_LEFTOVER_MAX = 0.40    # ...for more than this share of the model -> reject
_EDGE_FULL = 110.0      # outline pixel this far from the background -> fully opaque
_SHADOW_SHARE = 0.03    # this much shadow-like area -> the render has floor shadows
_SHADOW_STEP = 6        # shadows fade gradually
_SHADOW_MIN = 95        # darkest shadow brightness (model parts are darker / coloured)
_SHADOW_TINT = 12       # shadow = background colour, just darker
_RETRY_AFTER = 600      # seconds before an unusable Inventor view is captured again
_FRAGMENT_MIN = 30       # detached pieces smaller than this are removed...
_FRAGMENT_SHARE = 0.015  # ...or smaller than this share of the biggest piece
_MASK_MAX = 560         # background is found at this size, edges refined at full size
_GRID = 8               # fitted-surface lookup grid (mask pixels)


# ── cache ────────────────────────────────────────────────────────────────
def _cache_file(path: str, kind: str = "file") -> Optional[Path]:
    try:
        from . import preview_cache

        key = preview_cache._key(path)
        if key is None:
            return None
        folder = preview_cache._cache_dir().parent / "splash"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f"{key}_{kind}_{_CACHE_VERSION}{'.png' if not kind.endswith('fail') else ''}"
    except Exception:
        return None


# ── background removal ──────────────────────────────────────────────────
def _channels(img: QImage):
    w, h = img.width(), img.height()
    bpl = img.bytesPerLine()
    raw = bytes(img.constBits())[: bpl * h]
    if bpl != w * 4:
        raw = b"".join(raw[y * bpl: y * bpl + w * 4] for y in range(h))
    return raw, raw[0::4], raw[1::4], raw[2::4], raw[3::4]


def _solve(m, v):
    """Gaussian elimination with partial pivoting (small dense system)."""
    n = len(v)
    a = [row[:] + [v[i]] for i, row in enumerate(m)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(a[r][c]))
        if abs(a[piv][c]) < 1e-12:
            return None
        a[c], a[piv] = a[piv], a[c]
        for r in range(c + 1, n):
            f = a[r][c] / a[c][c]
            if f:
                for k in range(c, n + 1):
                    a[r][k] -= f * a[c][k]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (a[r][n] - sum(a[r][k] * x[k] for k in range(r + 1, n))) / a[r][r]
    return x


_TERMS = [(i, j) for i in range(5) for j in range(5 - i)]   # u^i v^j, degree <= 4


def _fit_surface(B, G, R, bg, w, h):
    """Least-squares smooth surface (degree-4 polynomial in x, y) through
    the background pixels found so far - models plain, linear and radial
    CAD-view backgrounds alike. Returns a lookup grid fn(x, y)->(b,g,r)."""
    idx = [i for i in range(0, w * h, 1) if bg[i] == 1]
    if len(idx) < 50:
        return None
    step = max(1, len(idx) // 1500)
    idx = idx[::step]
    sx, sy = 2.0 / max(1, w - 1), 2.0 / max(1, h - 1)
    nt = len(_TERMS)
    ata = [[0.0] * nt for _ in range(nt)]
    atb = [[0.0] * nt for _ in range(3)]
    for i in idx:
        y, x = divmod(i, w)
        u, v = x * sx - 1.0, y * sy - 1.0
        f = [u ** a * v ** b for a, b in _TERMS]
        for r in range(nt):
            fr = f[r]
            row = ata[r]
            for c in range(nt):
                row[c] += fr * f[c]
            atb[0][r] += fr * B[i]
            atb[1][r] += fr * G[i]
            atb[2][r] += fr * R[i]
    for r in range(nt):
        ata[r][r] += 1e-6
    coef = [_solve(ata, atb[ch]) for ch in range(3)]
    if any(c is None for c in coef):
        return None
    gw, gh = (w + _GRID - 1) // _GRID + 1, (h + _GRID - 1) // _GRID + 1
    grid = []
    for gy in range(gh):
        v = min(h - 1, gy * _GRID) * sy - 1.0
        for gx in range(gw):
            u = min(w - 1, gx * _GRID) * sx - 1.0
            f = [u ** a * v ** b for a, b in _TERMS]
            grid.append(tuple(sum(c * t for c, t in zip(coef[ch], f)) for ch in range(3)))

    def expected(x, y):
        return grid[(y // _GRID) * gw + (x // _GRID)]

    return expected


def _is_shadow(bi, gi, ri, bj, gj, rj, eb, eg, er) -> bool:  # used only to DETECT shadows
    """CAD-view floor shadow (ground / scene shadows) or
    a lighter patch of the scene background: the background colour made
    darker or lighter - same tint - and changing very gradually (no
    edges, unlike the model's outline)."""
    if abs(bj - bi) > _SHADOW_STEP or abs(gj - gi) > _SHADOW_STEP or abs(rj - ri) > _SHADOW_STEP:
        return False
    lum, elum = (bj + gj + rj) / 3.0, (eb + eg + er) / 3.0
    if lum < _SHADOW_MIN or elum <= 0:
        return False
    k = lum / elum
    return (abs(bj - eb * k) <= _SHADOW_TINT and abs(gj - eg * k) <= _SHADOW_TINT
            and abs(rj - er * k) <= _SHADOW_TINT)


def _background_mask(img: QImage, shadows: bool = False):
    """Find the background of a (small) image. Returns (bg bytearray,
    expected-colour fn) or None when there's no clean background.
    ``shadows``: also flood through shadow-like areas (detection only -
    on light-grey models it would eat into the model)."""
    w, h = img.width(), img.height()
    _raw, B, G, R, A = _channels(img)
    n = w * h
    if min(A) < 250:
        return None

    # Smooth runs along the border ring = background seeds.
    ring = ([i for i in range(w)] + [y * w + w - 1 for y in range(1, h)]
            + [(h - 1) * w + x for x in range(w - 2, -1, -1)] + [y * w for y in range(h - 2, 0, -1)])
    runs, start = [], 0
    for k in range(1, len(ring) + 1):
        if k == len(ring):
            runs.append((start, k))
            break
        i, j = ring[k - 1], ring[k]
        if not (abs(B[i] - B[j]) <= _STEP_TOL and abs(G[i] - G[j]) <= _STEP_TOL
                and abs(R[i] - R[j]) <= _STEP_TOL):
            runs.append((start, k))
            start = k
    min_run = max(8, len(ring) // 20)
    bg = bytearray(n)
    seeds = 0
    for a, b in runs:
        if b - a >= min_run:
            for k in range(a, b):
                if not bg[ring[k]]:
                    bg[ring[k]] = 1
                    seeds += 1
    if seeds < 0.6 * len(ring):
        return None               # border isn't a plain background

    def flood(expected, starts):
        """Grow the background; returns the pixels where growth stopped
        only because of the fitted colour (where a refit may continue)."""
        queue = deque(starts)
        blocked = []
        while queue:
            i = queue.popleft()
            y, x = divmod(i, w)
            bi, gi, ri = B[i], G[i], R[i]
            for j, xj, yj in ((i - 1, x - 1, y), (i + 1, x + 1, y), (i - w, x, y - 1), (i + w, x, y + 1)):
                if xj < 0 or xj >= w or yj < 0 or yj >= h or bg[j]:
                    continue
                bj, gj, rj = B[j], G[j], R[j]
                if not (abs(bj - bi) <= _STEP_TOL and abs(gj - gi) <= _STEP_TOL and abs(rj - ri) <= _STEP_TOL):
                    continue
                eb, eg, er = expected(xj, yj)
                if abs(bj - eb) > _SURF_TOL or abs(gj - eg) > _SURF_TOL or abs(rj - er) > _SURF_TOL:
                    if shadows and _is_shadow(bi, gi, ri, bj, gj, rj, eb, eg, er):
                        bg[j] = 2         # floor shadow: background, but not used for the fit
                        queue.append(j)
                        continue
                    blocked.append(i)
                    continue
                bg[j] = 1
                queue.append(j)
        return blocked

    expected = None
    starts = [i for i in range(n) if bg[i]]
    for _ in range(3):            # fit -> grow -> refit with what was found
        fitted = _fit_surface(B, G, R, bg, w, h)
        if fitted is None:
            return None
        expected = fitted
        starts = flood(expected, starts)
        if not starts:
            break

    def like_bg(i, tol):
        y, x = divmod(i, w)
        eb, eg, er = expected(x, y)
        return abs(B[i] - eb) <= tol and abs(G[i] - eg) <= tol and abs(R[i] - er) <= tol

    # Background seen through openings in the model.
    seen = bytearray(n)
    for s0 in range(n):
        if bg[s0] or seen[s0] or not like_bg(s0, _HOLE_TOL):
            continue
        region, queue = [s0], deque([s0])
        seen[s0] = 1
        while queue:
            i = queue.popleft()
            x = i % w
            for j in ((i - 1) if x > 0 else -1, (i + 1) if x < w - 1 else -1, i - w, i + w):
                if 0 <= j < n and not bg[j] and not seen[j] and like_bg(j, _HOLE_TOL):
                    seen[j] = 1
                    region.append(j)
                    queue.append(j)
        if len(region) >= _HOLE_MIN:
            for i in region:
                bg[i] = 1

    # Drop small detached fragments (left-over bits of shadow outlines);
    # the model itself is the big connected piece(s).
    comp = [0] * n
    sizes = [0]
    for s0 in range(n):
        if bg[s0] or comp[s0]:
            continue
        cid = len(sizes)
        comp[s0] = cid
        queue, count = deque([s0]), 0
        while queue:
            i = queue.popleft()
            count += 1
            y, x = divmod(i, w)
            for dy in (-1, 0, 1):
                yy = y + dy
                if yy < 0 or yy >= h:
                    continue
                for dx in (-1, 0, 1):
                    xx = x + dx
                    if 0 <= xx < w:
                        j = yy * w + xx
                        if not bg[j] and not comp[j]:
                            comp[j] = cid
                            queue.append(j)
        sizes.append(count)
    if len(sizes) > 2:
        keep_min = max(_FRAGMENT_MIN, int(max(sizes) * _FRAGMENT_SHARE))
        for i in range(n):
            if comp[i] and sizes[comp[i]] < keep_min:
                bg[i] = 2

    fg = [i for i in range(n) if not bg[i]]
    if not (0.03 * n <= len(fg) <= 0.92 * n):
        return None               # nothing left, or nothing removed
    leftover = sum(1 for i in fg[:: max(1, len(fg) // 4000)] if like_bg(i, _LEFTOVER_TOL))
    if leftover > _LEFTOVER_MAX * len(fg[:: max(1, len(fg) // 4000)]):
        return None               # what's left still looks like background
    return bg, expected


class SceneShadows(Exception):
    """The picture has floor shadows - don't use it."""


def _cutout(img: QImage, reject_shadows: bool = False) -> Optional[QImage]:
    """Return a copy of ``img`` with the background made transparent and
    cropped to the model, or None when it can't be done cleanly.
    ``reject_shadows``: raise SceneShadows when the picture shows floor
    shadows (they can't be removed safely without risking the model)."""
    img = img.convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    raw, B, G, R, A = _channels(img)
    n = w * h

    border = ([i for i in range(w)] + [(h - 1) * w + i for i in range(w)]
              + [y * w for y in range(1, h - 1)] + [y * w + w - 1 for y in range(1, h - 1)])
    if sum(1 for i in border if A[i] < 16) >= 0.8 * len(border):
        # The provider already delivered a transparent background: crop.
        xs = [i % w for i in range(n) if A[i] >= 16]
        ys = [i // w for i in range(n) if A[i] >= 16]
        if len(xs) < 0.03 * n:
            return None
        return img.copy(min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)

    # 1) Find the background on a small copy (fast).
    if max(w, h) > _MASK_MAX:
        small = img.scaled(_MASK_MAX, _MASK_MAX, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    else:
        small = img
    ws, hs = small.width(), small.height()
    found = _background_mask(small)
    if found is None:
        return None
    bg_s, expected = found
    if reject_shadows:
        fg_plain = len(bg_s) - sum(1 for b in bg_s if b)
        probe = _background_mask(small, shadows=True)
        fg_probe = (len(probe[0]) - sum(1 for b in probe[0] if b)) if probe is not None else 0
        if fg_plain and (fg_plain - fg_probe) > _SHADOW_SHARE * fg_plain:
            raise SceneShadows()

    # 2) Scale the mask up smoothly; the soft band along the outline is
    #    then refined at full resolution with a colour-key matte against
    #    the fitted background, removing the background blend (no halo).
    mask_s = QImage(bytes(0 if b else 255 for b in bg_s), ws, hs, ws, QImage.Format_Grayscale8).copy()
    mask = mask_s.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation) if (ws, hs) != (w, h) else mask_s
    mbpl = mask.bytesPerLine()
    mraw = bytes(mask.constBits())[: mbpl * h]
    alpha = bytearray(b"".join(mraw[y * mbpl: y * mbpl + w] for y in range(h)) if mbpl != w else mraw)
    out = bytearray(raw)
    fx, fy = ws / float(w), hs / float(h)
    # Band = partly covered pixels, plus two pixels around them.
    band = set()
    for y in range(h):
        row = alpha[y * w:(y + 1) * w]
        if row.count(0) + row.count(255) == w:
            continue
        for x in range(w):
            if 0 < row[x] < 255:
                for dy in (-2, -1, 0, 1, 2):
                    yy = y + dy
                    if 0 <= yy < h:
                        base = yy * w
                        for dx in (-2, -1, 0, 1, 2):
                            xx = x + dx
                            if 0 <= xx < w:
                                band.add(base + xx)
    inside = bytes(alpha)         # 255 = surely model (before refinement)
    for i in band:
        y, x = divmod(i, w)
        eb, eg, er = expected(min(ws - 1, int(x * fx)), min(hs - 1, int(y * fy)))
        cb, cg, cr = B[i], G[i], R[i]
        # The model's own colour just inside the outline (7x7 neighbours).
        sb = sg = sr = cnt = 0
        for yy in range(max(0, y - 3), min(h, y + 4)):
            base = yy * w
            for xx in range(max(0, x - 3), min(w, x + 4)):
                j = base + xx
                if inside[j] == 255 and j not in band:
                    sb += B[j]; sg += G[j]; sr += R[j]; cnt += 1
        a = None
        if cnt:
            fb, fg_, fr = sb / cnt, sg / cnt, sr / cnt
            db, dg, dr = fb - eb, fg_ - eg, fr - er
            den = db * db + dg * dg + dr * dr
            if den > 400:          # model clearly differs from the background
                # How far this pixel sits from the background towards the
                # model's colour = how much of it is model.
                a = ((cb - eb) * db + (cg - eg) * dg + (cr - er) * dr) / den
                a = 0.0 if a < 0 else 1.0 if a > 1 else a
        if a is None:
            a = min(1.0, max(abs(cb - eb), abs(cg - eg), abs(cr - er)) / _EDGE_FULL)
        if a < 0.08:
            alpha[i] = 0
            continue
        if a < 1.0:
            k = 4 * i
            for c, ch, e in ((0, B, eb), (1, G, eg), (2, R, er)):
                v = (ch[i] - (1.0 - a) * e) / a
                out[k + c] = 0 if v < 0 else 255 if v > 255 else int(v)
        alpha[i] = int(a * 255)
    out[3::4] = bytes(alpha)

    # 3) Crop to the model (from the small mask, scaled up).
    xs = [i % ws for i in range(ws * hs) if not bg_s[i]]
    ys = [i // ws for i in range(ws * hs) if not bg_s[i]]
    m = 3
    x0 = max(0, int(min(xs) / fx) - m); x1 = min(w - 1, int((max(xs) + 1) / fx) + m)
    y0 = max(0, int(min(ys) / fy) - m); y1 = min(h - 1, int((max(ys) + 1) / fy) + m)
    full = QImage(bytes(out), w, h, w * 4, QImage.Format_ARGB32).copy()
    return full.copy(x0, y0, x1 - x0 + 1, y1 - y0 + 1)


def _load_cached(cache: Optional[Path]) -> Optional[QImage]:
    try:
        if cache is not None and cache.exists():
            img = QImage(str(cache))
            if not img.isNull():
                return img
    except Exception:
        pass
    return None


def _process(img: QImage, cache: Optional[Path], reject_shadows: bool = False) -> Optional[QImage]:
    if max(img.width(), img.height()) > WORK_MAX:
        img = img.scaled(WORK_MAX, WORK_MAX, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    cut = _cutout(img, reject_shadows=reject_shadows)
    if cut is not None and cache is not None:
        try:
            cut.save(str(cache), "PNG")
        except Exception:
            pass
    return cut


# ── high-resolution capture of the Inventor view ────────────────────────
# What the user sees in Inventor is captured as-is, so shown work
# features (planes, axes, points), sketches and the selection highlight
# would end up in the splash picture. While capturing, these are switched
# off for a moment and switched back on right after (only what was on is
# touched). Floor shadows are not switched off: a render with shadows is
# detected below and the file preview is used instead.
_HIDE_WHILE_CAPTURING = ("AllWorkFeatures", "Sketches", "Sketches3D")


def _clean_view(app, doc) -> list:
    """Switch off what should not be in the picture. Returns what to
    restore. Never raises."""
    undo = []
    if not CLEAN_VIEW_FOR_CAPTURE:
        return undo
    try:
        visibility = doc.ObjectVisibility
    except Exception as exc:
        log.info("Splash: could not read Inventor object visibility (%s)", exc)
        visibility = None
    if visibility is not None:
        for name in _HIDE_WHILE_CAPTURING:
            try:
                if bool(getattr(visibility, name)):
                    setattr(visibility, name, False)
                    undo.append(name)
            except Exception as exc:
                log.info("Splash: could not hide %s (%s)", name, exc)
    try:
        # A selected component is drawn highlighted.
        doc.SelectSet.Clear()
    except Exception:
        pass
    if undo:
        try:
            app.ActiveView.Update()
        except Exception:
            pass
    return undo


def _restore_view(app, doc, undo: list) -> None:
    if not undo:
        return
    try:
        visibility = doc.ObjectVisibility
    except Exception as exc:
        log.info("Splash: could not restore view settings (%s)", exc)
        return
    for name in reversed(undo):
        try:
            setattr(visibility, name, True)
        except Exception as exc:
            log.info("Splash: could not restore %s (%s)", name, exc)
    try:
        app.ActiveView.Update()
    except Exception:
        pass


def has_view_capture(path: str) -> bool:
    """True when a capture for this file version is cached, or one was
    tried in the last few minutes and couldn't be used."""
    cache, fail = _cache_file(path, "view"), _cache_file(path, "viewfail")
    if cache is not None and cache.exists():
        return True
    try:
        import time

        # Retry a failed capture after a while (e.g. shadows turned off).
        return bool(fail is not None and fail.exists() and time.time() - fail.stat().st_mtime < _RETRY_AFTER)
    except OSError:
        return False


def capture_active_view(path: str) -> Optional[str]:
    """Render the document's current Inventor view at high resolution
    into a temporary BMP (View.SaveAsBitmap). UI thread only (COM).
    Returns the file path or None. Never raises."""
    if not LIVE_PREVIEW_ENABLED or not CAPTURE_FROM_INVENTOR or not path:
        return None
    import tempfile
    import time

    t0 = time.monotonic()
    try:
        import pythoncom

        from .cad_reader import get_running_inventor

        pythoncom.CoInitialize()
        app = get_running_inventor()
        if app is None:
            return None
        doc = app.ActiveDocument
        if doc is None:
            return None

        doc_path = str(doc.FullFileName or "")
        if os.path.normcase(os.path.abspath(doc_path)) != os.path.normcase(os.path.abspath(path)):
            return None
        view = app.ActiveView
        width = height = 0
        try:
            width, height = int(view.Width or 0), int(view.Height or 0)
        except Exception:
            pass
        if width <= 0 or height <= 0:
            width, height = 1200, 900
        scale = min(1.0, CAPTURE_MAX / float(max(width, height)))
        width, height = max(1, int(width * scale)), max(1, int(height * scale))
        out = os.path.join(tempfile.gettempdir(), f"aktiv_splash_view_{os.getpid()}.bmp")
        if os.path.exists(out):
            os.remove(out)
        undo = _clean_view(app, doc)
        try:
            view.SaveAsBitmap(out, width, height)
        finally:
            _restore_view(app, doc, undo)
        if os.path.isfile(out) and os.path.getsize(out) > 0:
            log.info("Splash: captured the Inventor view %dx%d in %.2fs", width, height, time.monotonic() - t0)
            return out
    except Exception as exc:
        log.info("Splash: Inventor view capture not available (%s) - using the file preview", exc)
    return None


def build_live_model(path: str, captured: Optional[str] = None) -> Optional[QImage]:
    """Transparent picture of the model in ``path`` (QImage, thread-safe),
    or None. ``captured``: a high-resolution view capture to use first.
    Never raises."""
    if not LIVE_PREVIEW_ENABLED or not path or not os.path.isfile(path):
        return None
    name = os.path.basename(path)
    try:
        # 1) High-resolution Inventor view (fresh capture or cached).
        view_cache = _cache_file(path, "view")
        if captured:
            try:
                img = QImage(captured)
            finally:
                try:
                    os.remove(captured)
                except OSError:
                    pass
            try:
                cut = _process(img, view_cache, reject_shadows=True) if not img.isNull() else None
            except SceneShadows:
                cut = None
                log.info("Splash: the Inventor view shows floor shadows (View > Appearance > Shadows)"
                         " - using the file preview instead (%s)", name)
            else:
                if cut is None:
                    log.info("Splash: couldn't separate the model from the Inventor view background (%s)"
                             " - using the file preview", name)
            if cut is not None:
                return cut
            fail = _cache_file(path, "viewfail")
            if fail is not None:
                try:
                    fail.write_bytes(b"")
                except OSError:
                    pass
        else:
            cached = _load_cached(view_cache)
            if cached is not None:
                return cached

        # 2) The preview saved inside the file.
        shell_cache = _cache_file(path, "file")
        cached = _load_cached(shell_cache)
        if cached is not None:
            return cached
        from .shell_thumbnail import get_thumbnail_png

        data = get_thumbnail_png(path, REQUEST_SIZE)
        if not data:
            log.info("Splash: no embedded preview for %s - using a gallery model", name)
            return None
        img = QImage.fromData(data)
        if img.isNull() or min(img.width(), img.height()) < MIN_SIDE:
            log.info("Splash: preview too small for %s - using a gallery model", name)
            return None
        cut = _process(img, shell_cache)
        if cut is None:
            log.info("Splash: couldn't separate the model from its background (%s) - using a gallery model", name)
        return cut
    except Exception as exc:
        log.info("Splash: live preview failed for %s: %s", name, exc)
        return None


class LivePreviewJob(QObject):
    """Builds the live picture on a background thread; ``ready`` is
    delivered on the UI thread with a QImage or None."""

    ready = Signal(object)

    def start(self, path: str, captured: Optional[str] = None):
        def run():
            try:
                img = build_live_model(path, captured)
            except Exception:
                img = None
            try:
                self.ready.emit(img)
            except RuntimeError:      # receiver already gone
                pass

        threading.Thread(target=run, name="splash-live-preview", daemon=True).start()
