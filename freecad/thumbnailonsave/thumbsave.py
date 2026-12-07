# -*- coding: utf-8 -*-
# SPDX-License-Identifier: LGPL-2.1-or-later
"""
ThumbnailOnSave - automatic, correct thumbnails for .FCStd files (FreeCAD 26.x, Qt6).

After every completed save, only the zip entry thumbnails/Thumbnail.png is rewritten:
  * drawing documents -> the first TechDraw page (template + views) on white,
  * model documents   -> an isometric, view-fit render on white.
Nothing else in the file changes, FreeCAD preferences are not touched, doc.save() is
never called, and any failure leaves the freshly saved file exactly as FreeCAD wrote it.
Only what ships with FreeCAD is used (PySide6, TechDrawGui).
"""

import os
import tempfile
import time
import zipfile

import FreeCAD
import FreeCADGui
from PySide6 import QtCore, QtGui, QtWidgets

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/ThumbnailOnSave"
ENTRY = "thumbnails/Thumbnail.png"
DEFAULT_SIZE = 256
RENDER_PX = 1600          # working resolution before down-scaling (anti-aliasing)
PAD_FRAC = 0.06           # white margin around the content in the final square
MIN_MEAN, MAX_MEAN = 5.0, 252.0
MIN_NONWHITE = 0.015      # fraction of pixels with any channel < 235
WHITE_LEVEL = 235

_observer = None
_actions = {}
_busy = set()


# --------------------------------------------------------------------------- #
# settings / logging
# --------------------------------------------------------------------------- #
def _param():
    return FreeCAD.ParamGet(PARAM_GROUP)


def is_enabled():
    return bool(_param().GetBool("Enabled", True))


def set_enabled(value):
    _param().SetBool("Enabled", bool(value))
    _sync_toggle()


def _thumb_size():
    """Same size FreeCAD's own 'Add thumbnail' preference uses (default 256)."""
    try:
        size = FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Document").GetInt(
            "ThumbnailSize", DEFAULT_SIZE)
        if 64 <= size <= 1024:
            return int(size)
    except Exception:
        pass
    return DEFAULT_SIZE


def _warn(fname, text):
    FreeCAD.Console.PrintWarning("ThumbnailOnSave: %s: %s\n" % (
        os.path.basename(fname or "?"), " ".join(str(text).split())[:220]))


def _info(fname, text):
    FreeCAD.Console.PrintLog("ThumbnailOnSave: %s: %s\n" % (os.path.basename(fname or "?"), text))


# --------------------------------------------------------------------------- #
# image helpers (pure Qt, no numpy)
# --------------------------------------------------------------------------- #
def _gray_bytes(img):
    g = img.convertToFormat(QtGui.QImage.Format_Grayscale8)
    return bytes(g.constBits()), g.bytesPerLine(), g.width(), g.height()


def _content_bbox(img, level=244):
    """Bounding box (x0, y0, x1, y1) of pixels darker than `level`, or None."""
    data, stride, w, h = _gray_bytes(img)
    rows = [y for y in range(h) if min(data[y * stride:y * stride + w]) < level]
    if not rows:
        return None
    cols = [x for x in range(w) if min(data[x::stride][:h]) < level]
    if not cols:
        return None
    return cols[0], rows[0], cols[-1] + 1, rows[-1] + 1


def _fit_square(img, size, darken=False):
    """Crop to content, centre on a white square with a margin, scale to size x size (RGB888)."""
    img = img.convertToFormat(QtGui.QImage.Format_RGB32)
    box = _content_bbox(img)
    if box is None:
        return None
    x0, y0, x1, y1 = box
    crop = img.copy(x0, y0, x1 - x0, y1 - y0)
    side = int(max(crop.width(), crop.height()) * (1.0 + 2.0 * PAD_FRAC)) + 1
    sq = QtGui.QImage(side, side, QtGui.QImage.Format_RGB32)
    sq.fill(QtGui.QColor(255, 255, 255))
    p = QtGui.QPainter(sq)
    p.drawImage((side - crop.width()) // 2, (side - crop.height()) // 2, crop)
    p.end()
    out = sq.scaled(size, size, QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation)
    if darken:  # thin drawing lines turn pale when down-scaled; one multiply pass restores them
        p = QtGui.QPainter(out)
        p.setCompositionMode(QtGui.QPainter.CompositionMode_Multiply)
        p.drawImage(0, 0, out.copy())
        p.end()
    return out.convertToFormat(QtGui.QImage.Format_RGB888)


def _thumb_ok(img, size):
    """True if the image is size x size and neither black nor blank."""
    if img is None or img.isNull() or img.width() != size or img.height() != size:
        return False, "wrong size"
    rgb = img.convertToFormat(QtGui.QImage.Format_RGB888)
    stride = rgb.bytesPerLine()
    raw = bytes(rgb.constBits())
    r = b"".join(raw[y * stride + 0:y * stride + size * 3:3] for y in range(size))
    g = b"".join(raw[y * stride + 1:y * stride + size * 3:3] for y in range(size))
    b = b"".join(raw[y * stride + 2:y * stride + size * 3:3] for y in range(size))
    n = float(size * size)
    lum = [(299 * a + 587 * c + 114 * d) / 1000.0 for a, c, d in zip(r, g, b)]
    mean = sum(lum) / n
    nonwhite = sum(1 for a, c, d in zip(r, g, b) if min(a, c, d) < WHITE_LEVEL) / n
    if mean <= MIN_MEAN:
        return False, "black (mean %.1f)" % mean
    if mean >= MAX_MEAN or nonwhite < MIN_NONWHITE:
        return False, "blank (mean %.1f, content %.3f)" % (mean, nonwhite)
    return True, "mean %.1f, content %.3f" % (mean, nonwhite)


def _png_bytes(img):
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.WriteOnly)
    ok = img.convertToFormat(QtGui.QImage.Format_RGB888).save(buf, "PNG")
    buf.close()
    data = bytes(buf.data())
    if not ok or not data.startswith(b"\x89PNG"):
        raise RuntimeError("PNG encode failed")
    return data


# --------------------------------------------------------------------------- #
# document classification
# --------------------------------------------------------------------------- #
def _pages(doc):
    return [o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage"]


def _solid_visible(obj):
    try:
        vo = obj.ViewObject
        if vo is None or not vo.Visibility:
            return False
        if obj.TypeId.startswith("TechDraw::"):
            return False
        if obj.isDerivedFrom("App::Link"):
            tgt = obj.getLinkedObject(True)
            obj = tgt if tgt is not None else obj
        if not obj.isDerivedFrom("Part::Feature"):
            return False
        shape = obj.Shape
        return (not shape.isNull()) and len(shape.Solids) > 0
    except Exception:
        return False


def has_visible_solid(doc):
    return any(_solid_visible(o) for o in doc.Objects)


def is_drawing(doc, filename):
    if "_drawing" in os.path.basename(filename or "").lower():
        return True
    return bool(_pages(doc)) and not has_visible_solid(doc)


# --------------------------------------------------------------------------- #
# renderers
# --------------------------------------------------------------------------- #
def _mdi_ids():
    try:
        return {id(w): w for w in FreeCADGui.getMainWindow().findChildren(QtWidgets.QMdiSubWindow)}
    except Exception:
        return {}


def _export_page_svg(page, path):
    """Export the page to SVG. If its tab is closed, TechDraw needs it open: open it and close it again."""
    import TechDrawGui
    try:
        TechDrawGui.exportPageAsSvg(page, path)
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            return
    except Exception:
        pass
    before = _mdi_ids()
    try:
        page.ViewObject.doubleClicked()
        QtWidgets.QApplication.processEvents()
        TechDrawGui.exportPageAsSvg(page, path)
    finally:
        for key, win in _mdi_ids().items():
            if key not in before:
                try:
                    win.close()
                except Exception:
                    pass


def _edge_counts(page):
    counts = []
    for v in page.Views:
        if v.isDerivedFrom("TechDraw::DrawViewPart"):
            try:
                counts.append(len(v.getVisibleEdges()))
            except Exception:
                counts.append(0)
    return counts


def _wait_for_views(page, max_secs=8.0):
    """TechDraw computes view geometry in background threads after a file is loaded; give it a moment
    (events pumped, user input excluded) so a freshly opened and saved sheet is not rendered half empty.
    Returns as soon as the edge counts stop changing (views that stay empty are the sheet's real state)."""
    t0 = time.time()
    prev, same = None, 0
    flags = QtCore.QEventLoop.ExcludeUserInputEvents
    while time.time() - t0 < max_secs:
        for _ in range(4):
            QtWidgets.QApplication.processEvents(flags)
            time.sleep(0.05)
        cur = _edge_counts(page)
        same = same + 1 if cur == prev else 0
        prev = cur
        if (same >= 2 and all(c > 0 for c in cur)) or same >= 6:
            return


def render_drawing(doc, size):
    """First TechDraw page -> square thumbnail on white."""
    pages = _pages(doc)
    if not pages:
        raise RuntimeError("no TechDraw page")
    from PySide6.QtSvg import QSvgRenderer
    fd, svg = tempfile.mkstemp(prefix="tos_", suffix=".svg")
    os.close(fd)
    try:
        _wait_for_views(pages[0])
        _export_page_svg(pages[0], svg)
        rend = QSvgRenderer(svg)
        if not rend.isValid():
            raise RuntimeError("page SVG not renderable")
        box = rend.viewBoxF()
        if box.width() <= 0 or box.height() <= 0:
            raise RuntimeError("page SVG has no size")
        k = RENDER_PX / max(box.width(), box.height())
        img = QtGui.QImage(max(1, int(box.width() * k)), max(1, int(box.height() * k)),
                           QtGui.QImage.Format_RGB32)
        img.fill(QtGui.QColor(255, 255, 255))
        p = QtGui.QPainter(img)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        p.setRenderHint(QtGui.QPainter.TextAntialiasing, True)
        rend.render(p, QtCore.QRectF(0, 0, img.width(), img.height()))
        p.end()
        return _fit_square(img, size, darken=True)
    finally:
        try:
            os.remove(svg)
        except Exception:
            pass


def _find_3d_view(doc):
    gdoc = FreeCADGui.getDocument(doc.Name)
    av = gdoc.ActiveView
    if av is not None and hasattr(av, "saveImage") and hasattr(av, "viewIsometric"):
        return av
    views = gdoc.mdiViewsOfType("Gui::View3DInventor")
    return views[0] if views else None


def render_model(doc, size):
    """Isometric view-fit render of the document's 3D view on white; the user's camera is restored."""
    view = _find_3d_view(doc)
    if view is None:
        raise RuntimeError("no 3D view open")
    fd, png = tempfile.mkstemp(prefix="tos_", suffix=".png")
    os.close(fd)
    camera = view.getCamera()
    viewer = view.getViewer()
    navicube = viewer.isEnabledNaviCube()
    cross = view.isCornerCrossVisible()
    try:
        viewer.setEnabledNaviCube(False)       # in-memory only, not a preference
        view.setCornerCrossVisible(False)
        view.viewIsometric()
        view.fitAll()
        view.saveImage(png, RENDER_PX // 2, RENDER_PX // 2, "#ffffff")
    finally:
        for fn in (lambda: view.setCamera(camera),
                   lambda: viewer.setEnabledNaviCube(navicube),
                   lambda: view.setCornerCrossVisible(cross)):
            try:
                fn()
            except Exception:
                pass
    try:
        img = QtGui.QImage(png)
        if img.isNull():
            raise RuntimeError("3D render failed")
        # saveImage can leave transparent pixels; flatten onto white
        flat = QtGui.QImage(img.size(), QtGui.QImage.Format_RGB32)
        flat.fill(QtGui.QColor(255, 255, 255))
        p = QtGui.QPainter(flat)
        p.drawImage(0, 0, img)
        p.end()
        return _fit_square(flat, size)
    finally:
        try:
            os.remove(png)
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# zip surgery: replace ONLY thumbnails/Thumbnail.png
# --------------------------------------------------------------------------- #
def rewrite_thumbnail(path, png):
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tos_", suffix=".tmp", dir=folder)
    os.close(fd)
    try:
        with zipfile.ZipFile(path) as zin:
            infos = zin.infolist()
            comment = zin.comment
            with zipfile.ZipFile(tmp, "w") as zout:
                done = False
                for info in infos:
                    data = zin.read(info)
                    if info.filename == ENTRY:
                        ni = zipfile.ZipInfo(ENTRY, date_time=time.localtime()[:6])
                        ni.compress_type = zipfile.ZIP_DEFLATED
                        ni.external_attr = info.external_attr
                        zout.writestr(ni, png)
                        done = True
                    else:
                        zout.writestr(info, data)
                if not done:
                    ni = zipfile.ZipInfo(ENTRY, date_time=time.localtime()[:6])
                    ni.compress_type = zipfile.ZIP_DEFLATED
                    zout.writestr(ni, png)
                zout.comment = comment
            old = {i.filename: i.CRC for i in infos if i.filename != ENTRY}
        with zipfile.ZipFile(tmp) as chk:  # verify before replacing
            if chk.testzip() is not None:
                raise RuntimeError("temp zip failed CRC test")
            new = {i.filename: i.CRC for i in chk.infolist() if i.filename != ENTRY}
            if new != old or chk.comment != comment:
                raise RuntimeError("temp zip differs from original")
            if chk.read(ENTRY) != png:
                raise RuntimeError("thumbnail not stored")
        try:
            os.chmod(tmp, os.stat(path).st_mode & 0o777)
        except Exception:
            pass
        last = None
        for _ in range(6):  # Windows: Explorer / sync tools may briefly hold the file
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                last = exc
                time.sleep(0.25)
        raise last
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass


# --------------------------------------------------------------------------- #
# main entry
# --------------------------------------------------------------------------- #
def process(doc, filename, force=False):
    """Write a good thumbnail into the saved file `filename`. Never raises."""
    key = (doc.Name, filename)
    if key in _busy:
        return False
    _busy.add(key)
    try:
        if not force and not is_enabled():
            return False
        if not filename or not str(filename).lower().endswith(".fcstd") or not os.path.isfile(filename):
            return False
        if getattr(doc, "Temporary", False):
            return False
        if "fc_recovery_files" in filename.replace("\\", "/"):
            return False
        size = _thumb_size()
        order = ("drawing", "model") if is_drawing(doc, filename) else ("model", "drawing")
        reasons = []
        for kind in order:
            try:
                img = render_drawing(doc, size) if kind == "drawing" else render_model(doc, size)
                ok, why = _thumb_ok(img, size)
            except Exception as exc:
                ok, why = False, repr(exc)
            if ok:
                rewrite_thumbnail(filename, _png_bytes(img))
                _info(filename, "%s thumbnail written (%s)" % (kind, why))
                return True
            reasons.append("%s: %s" % (kind, why))
        _warn(filename, "no usable thumbnail (%s); kept FreeCAD's own" % "; ".join(reasons))
    except Exception as exc:
        _warn(filename, "failed (%r); file left as saved" % exc)
    finally:
        _busy.discard(key)
    return False


class _Observer(object):
    def slotFinishSaveDocument(self, doc, filename):
        process(doc, filename)


def install_observer():
    global _observer
    if _observer is None:
        _observer = _Observer()
        FreeCAD.addDocumentObserver(_observer)


# --------------------------------------------------------------------------- #
# commands + menu
# --------------------------------------------------------------------------- #
class _ToggleCmd(object):
    def GetResources(self):
        return {"MenuText": "Auto thumbnails on save: toggle",
                "ToolTip": "Turn automatic .FCStd thumbnails on or off"}

    def IsActive(self):
        return True

    def Activated(self):
        set_enabled(not is_enabled())


class _NowCmd(object):
    def GetResources(self):
        return {"MenuText": "Rewrite thumbnail of the saved file now",
                "ToolTip": "Re-create thumbnails/Thumbnail.png of the active document's saved file"}

    def IsActive(self):
        return FreeCAD.ActiveDocument is not None and bool(FreeCAD.ActiveDocument.FileName)

    def Activated(self):
        doc = FreeCAD.ActiveDocument
        if doc is not None and doc.FileName:
            process(doc, doc.FileName, force=True)


def _sync_toggle():
    act = _actions.get("toggle")
    if act is not None:
        act.blockSignals(True)
        act.setChecked(is_enabled())
        act.blockSignals(False)


def _ensure_menu(*_args):
    """Add the toggle to the Tools menu (FreeCAD rebuilds menus on workbench change, so re-add)."""
    try:
        mw = FreeCADGui.getMainWindow()
        tools = None
        for m in mw.menuBar().findChildren(QtWidgets.QMenu):
            if m.objectName() in ("&Tools", "Std_ToolsMenu") or m.title().replace("&", "") == "Tools":
                tools = m
                break
        if tools is None:
            return
        if "toggle" not in _actions:
            a = QtGui.QAction("Auto thumbnails on save", mw)
            a.setCheckable(True)
            a.setToolTip("Rewrite thumbnails/Thumbnail.png after each save: TechDraw page for drawings, "
                         "white isometric for models")
            a.toggled.connect(lambda c: set_enabled(c))
            _actions["toggle"] = a
        _sync_toggle()
        if _actions["toggle"] not in tools.actions():
            tools.addSeparator()
            tools.addAction(_actions["toggle"])
    except Exception as exc:
        FreeCAD.Console.PrintWarning("ThumbnailOnSave: menu not added (%r)\n" % exc)


def start():
    install_observer()
    FreeCADGui.addCommand("ThumbnailOnSave_Toggle", _ToggleCmd())
    FreeCADGui.addCommand("ThumbnailOnSave_Now", _NowCmd())
    try:
        mw = FreeCADGui.getMainWindow()
        mw.workbenchActivated.connect(lambda _n: QtCore.QTimer.singleShot(0, _ensure_menu))
    except Exception:
        pass
    QtCore.QTimer.singleShot(1500, _ensure_menu)
