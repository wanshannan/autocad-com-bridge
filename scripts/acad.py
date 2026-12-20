"""AutoCAD COM bridge helpers for Windows + AutoCAD 2022.

Usage:
    python acad.py --check
    python acad.py --layers
    python acad.py --counts
    python acad.py --pdf out.pdf --media "ISO_A1_(841.00_x_594.00_MM)"

Imported as a library:
    import acad
    app = acad.connect()                    # attaches to a running AutoCAD
    doc = acad.get_document(app)
    acad.ensure_layer(doc, "OUTLINE", color=7, lineweight=50)
    acad.ensure_text_style(doc, "GB")
    acad.style_dimension(dim, linear_scale=2.0, text_height=3.5)
    acad.save_as(doc, r"D:\work\out.dwg")    # refuses to overwrite by default
    acad.plot_pdf(doc, r"D:\work\sheet.pdf", media="ISO_A2_(594.00_x_420.00_MM)")
"""
from __future__ import annotations

import argparse
import collections
import os
import sys
import time
import uuid

import pythoncom
import win32com.client
from win32com.client import VARIANT


# ---------------------------------------------------------------------------
# COM busy retry
# ---------------------------------------------------------------------------

def _is_busy_error(exc) -> bool:
    """True for the RPC_E_CALL_REJECTED family seen when AutoCAD is busy."""
    args = getattr(exc, "args", ()) or ()
    if args and args[0] == -2147418111:       # RPC_E_CALL_REJECTED
        return True
    text = str(exc).lower()
    return ("被呼叫方拒绝" in text) or ("call rejected" in text) or ("server busy" in text)


def com_retry(fn, what: str = "COM call", tries: int = 30, delay: float = 1.5):
    """Retry an idempotent COM call while AutoCAD reports itself busy.

    A long drawing run can trigger ``被呼叫方拒绝接收呼叫`` (RPC_E_CALL_REJECTED)
    not only on Add/Open/SaveAs but also on GetVariable, Update and ZoomExtents.
    Wrap one complete, repeatable operation in this helper; do not wrap a loop
    that has already created half of a document or entity.
    """
    last = None
    for i in range(tries):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if not _is_busy_error(exc):
                raise
            print("AutoCAD busy (%s), retry %d/%d: %s" % (
                what, i + 1, tries, str(exc)[:100]), flush=True)
            time.sleep(delay)
    raise last


def _set_prop(obj, names, value):
    """Set the first existing property spelling (gen_py can differ in case)."""
    last = None
    for name in names:
        try:
            setattr(obj, name, value)
            return True
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise last if last is not None else AttributeError(str(names))


def _get_prop(obj, names):
    last = None
    for name in names:
        try:
            return getattr(obj, name)
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise last if last is not None else AttributeError(str(names))


# ---------------------------------------------------------------------------
# Connection / documents
# ---------------------------------------------------------------------------

def connect(visible: bool = True, autostart: bool = True):
    """Attach to a running AutoCAD; optionally start it and wait until usable.

    A non-elevated DSH process can attach to a running elevated AutoCAD on this
    machine; only run the client elevated if AutoCAD returns ELEVATION_REQUIRED.
    Pass autostart=False to avoid launching AutoCAD implicitly.
    """
    pythoncom.CoInitialize()
    try:
        acad = win32com.client.GetActiveObject("AutoCAD.Application")
    except Exception:
        if not autostart:
            raise RuntimeError(
                "AutoCAD is not running. Start it first, or call connect(autostart=True)."
            )
        print("AutoCAD not running; starting via COM Dispatch ...", flush=True)
        acad = win32com.client.Dispatch("AutoCAD.Application")

    last = None
    for _ in range(60):
        try:
            _ = acad.Documents.Count
            break
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(2)
    else:
        raise RuntimeError("AutoCAD did not become ready in time") from last

    try:
        acad.Visible = visible
    except Exception:
        pass
    return acad


def get_document(acad, attempts: int = 60):
    """Return the active document once its collections are readable."""
    last = None
    for _ in range(attempts):
        try:
            doc = acad.ActiveDocument
            if doc.ModelSpace.Count >= 0 and doc.Layers.Count >= 0:
                return doc
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(1)
    raise RuntimeError("ActiveDocument not readable") from last


def wait_until_ready(doc, attempts: int = 60, delay: float = 1.0):
    """Wait until basic document reads stop being rejected after Documents.Add."""
    last = None
    for _ in range(attempts):
        try:
            _ = doc.ModelSpace.Count
            _ = doc.Layers.Count
            return doc
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(delay)
    raise RuntimeError("Document not ready") from last


def new_document(acad, attempts: int = 20):
    """Create ONE new document, then wait for it to become the active one.

    The Add call is never blindly repeated after a timeout: after a busy error
    the document count is checked first, because Documents.Add may have landed.
    """
    before = acad.Documents.Count
    added = False
    for _ in range(attempts):
        try:
            acad.Documents.Add()
            added = True
            break
        except Exception as exc:  # noqa: BLE001
            if not _is_busy_error(exc):
                raise
            time.sleep(2)
            try:
                if acad.Documents.Count > before:
                    added = True
                    break
            except Exception:
                pass
    if not added:
        raise RuntimeError("Documents.Add rejected by AutoCAD")

    last = None
    for _ in range(60):
        try:
            doc = acad.ActiveDocument
            if acad.Documents.Count > before and doc.ModelSpace.Count == 0:
                return wait_until_ready(doc)
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(1.0)
    raise RuntimeError("new document did not become active") from last


def open_document(acad, path: str, attempts: int = 20):
    """Open a drawing once and return the active document.

    If the same file is already open, activate and return that document rather
    than opening a duplicate.
    """
    want = os.path.normcase(os.path.abspath(path))
    try:
        for i in range(acad.Documents.Count):
            d = acad.Documents.Item(i)
            try:
                if os.path.normcase(os.path.abspath(str(d.FullName))) == want:
                    try:
                        d.Activate()
                    except Exception:
                        pass
                    return d
            except Exception:
                pass
    except Exception:
        pass

    for _ in range(attempts):
        try:
            doc = acad.Documents.Open(path)
            if doc is not None:
                try:
                    doc.Activate()
                except Exception:
                    pass
                return doc
            return get_document(acad)
        except Exception as exc:  # noqa: BLE001
            if not _is_busy_error(exc):
                raise
            time.sleep(3)
            # The Open may have landed even though the reply was lost: look
            # for the same full path before issuing another Open.
            try:
                for i in range(acad.Documents.Count):
                    d = acad.Documents.Item(i)
                    try:
                        if os.path.normcase(os.path.abspath(str(d.FullName))) == want:
                            try:
                                d.Activate()
                            except Exception:
                                pass
                            return d
                    except Exception:
                        pass
            except Exception:
                pass
    raise RuntimeError(f"Open rejected by AutoCAD: {path}")


# ---------------------------------------------------------------------------
# Saving / plotting
# ---------------------------------------------------------------------------

def save_as(doc, path: str, overwrite: bool = False, backup: bool = True):
    """Save the document under `path`.

    By default refuses to replace an existing file. With overwrite=True the old
    file is first moved to a timestamped ``.bak-...`` file (unless backup=False),
    so a failed SaveAs never destroys the previous good copy.
    """
    path = os.fspath(path)
    bak = None
    if os.path.exists(path):
        if not overwrite:
            raise FileExistsError(
                f"{path} already exists. Choose a new path or pass overwrite=True."
            )
        if backup:
            bak = path + ".bak-" + time.strftime("%Y%m%d-%H%M%S")
            if os.path.exists(bak):
                bak += "-" + uuid.uuid4().hex[:6]
            os.replace(path, bak)
        else:
            os.remove(path)

    try:
        com_retry(lambda: doc.SaveAs(path), "SaveAs", tries=45, delay=2.0)
    except Exception:
        # If the save failed and the previous file was only moved aside, put it back.
        if bak is not None and os.path.exists(bak) and not os.path.exists(path):
            try:
                os.replace(bak, path)
            except Exception:
                pass
        raise
    return path


def plot_pdf(doc, path: str, media: str | None = None,
             device: str = "DWG To PDF.pc3", style: str = "monochrome.ctb",
             overwrite: bool = False, standard_scale: int | None = None,
             wait_seconds: float = 60.0):
    """Plot the active layout to a PDF without destroying an existing good file.

    - Device and CTB must be set explicitly, otherwise white objects vanish.
    - ``standard_scale`` is the AutoCAD AcPlotScale enum value (0 = fit to paper;
      in this AutoCAD 2022: 16 = 1:1, 17 = 1:2, 18 = 1:4, 19 = 1:5, 21 = 1:10).
      Leave it None to keep the layout's current setting.
    - Writes to a temporary file first and only replaces `path` after checking
      the new PDF exists. By default refuses to overwrite `path`.
    """
    path = os.fspath(path)
    if os.path.exists(path) and not overwrite:
        raise FileExistsError(
            f"{path} already exists. Choose a new path or pass overwrite=True."
        )

    layout = None
    last = None
    for _ in range(30):
        try:
            layout = doc.ActiveLayout
            _ = layout.StyleSheet
            break
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(1)
    if layout is None:
        raise RuntimeError("ActiveLayout not readable") from last

    layout.ConfigName = device
    if media:
        layout.CanonicalMediaName = media
    layout.StyleSheet = style
    layout.PlotWithPlotStyles = True
    layout.PlotWithLineweights = True
    layout.PlotType = 1                     # extents
    layout.CenterPlot = True
    layout.PlotRotation = 0
    layout.PaperUnits = 1                   # millimetres
    if standard_scale is not None:
        layout.StandardScale = standard_scale
    try:
        doc.SetVariable("BACKGROUNDPLOT", 0)
        doc.SetVariable("LWDISPLAY", 1)
    except Exception:
        pass

    base, ext = os.path.splitext(path)
    if not ext:
        ext = ".pdf"
    tmp = base + ".tmp-" + uuid.uuid4().hex[:8] + ext
    try:
        com_retry(lambda: doc.Plot.PlotToFile(tmp), "PlotToFile", tries=30, delay=2.0)
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            if os.path.exists(tmp) and os.path.getsize(tmp) > 0:
                break
            time.sleep(0.5)
        if not (os.path.exists(tmp) and os.path.getsize(tmp) > 0):
            raise RuntimeError(f"PDF was not produced: {tmp}")
        if not overwrite and os.path.exists(path):
            raise FileExistsError(f"{path} already exists.")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass
    return path


# ---------------------------------------------------------------------------
# Layers, text, dimensions
# ---------------------------------------------------------------------------

def ensure_layer(doc, name: str, color: int = 7, lineweight: int | None = None,
                 linetype: str | None = None):
    """Create a layer if needed and set its colour/lineweight/linetype."""
    try:
        layer = com_retry(lambda: doc.Layers.Add(name), "Layers.Add " + name)
    except Exception:
        layer = doc.Layers.Item(name)

    try:
        _set_prop(layer, ("color", "Color"), color)
    except Exception:
        pass
    if lineweight is not None:
        try:
            layer.Lineweight = lineweight      # hundredths of mm, 50 = 0.50 mm
        except Exception:
            pass
    if linetype:
        try:
            doc.Linetypes.Load(linetype, "acadiso.lin")
        except Exception:
            pass
        try:
            layer.Linetype = linetype
        except Exception:
            pass
    return layer


def ensure_text_style(doc, name: str = "GB", font: str = "txt.shx",
                      bigfont: str = "gbcbig.shx"):
    """TrueType assignment fails in this build, so default to the GB SHX pair."""
    try:
        style = doc.TextStyles.Add(name)
    except Exception:
        style = doc.TextStyles.Item(name)
    try:
        style.fontFile = font
        style.BigFontFile = bigfont
        style.Height = 0.0
    except Exception:
        pass
    return style


def add_text(ms, content: str, x: float, y: float, height: float, layer: str = "TEXT",
             style: str = "GB", rotation: float = 0.0, center: bool = True):
    point = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(x), float(y), 0.0])
    entity = ms.AddText(content, point, float(height))
    try:
        entity.StyleName = style
    except Exception:
        pass
    if rotation:
        try:
            entity.Rotation = float(rotation)
        except Exception:
            pass
    if center:
        try:
            entity.Alignment = 10          # acAlignmentMiddleCenter
            entity.TextAlignmentPoint = point
        except Exception:
            pass
    entity.Layer = layer
    return entity


def style_dimension(dim, linear_scale: float = 1.0, text_height: float = 3.5,
                    arrow_size: float = 2.5, text_gap: float = 1.2,
                    extension_offset: float = 1.0, extension_extend: float = 1.5,
                    text_style: str | None = "GB"):
    """Apply paper-style overrides to a newly created DIMENSION entity.

    Verified on this AutoCAD 2022 build: AddDimRotated snapshots the stored
    ISO-25 style values and ignores the current DIMTXT / DIMLFAC system
    variables. In a 1:2 drawing the raw Measurement is half-size (122 / 31.5 /
    30) until ``dim.LinearScaleFactor = 2.0`` is set on each dimension.
    """
    props = [
        ("LinearScaleFactor", linear_scale),
        ("TextHeight", text_height),
        ("TextGap", text_gap),
        ("ExtensionLineOffset", extension_offset),
        ("ExtensionLineExtend", extension_extend),
        ("ArrowheadSize", arrow_size),
    ]
    for attr, val in props:
        try:
            setattr(dim, attr, val)
        except Exception:
            pass
    if text_style is not None:
        try:
            dim.TextStyle = text_style
        except Exception:
            pass
    try:
        dim.Update()
    except Exception:
        pass
    return dim


def entity_counts(doc) -> dict:
    counts = collections.Counter()
    ms = doc.ModelSpace
    for index in range(ms.Count):
        counts[str(ms.Item(index).ObjectName)] += 1
    return dict(counts)


def layer_report(doc) -> list:
    rows = []
    for index in range(doc.Layers.Count):
        layer = doc.Layers.Item(index)
        rows.append({
            "name": str(layer.Name),
            "color": _get_prop(layer, ("color", "Color")),
            "linetype": str(layer.Linetype),
            "lineweight": layer.Lineweight,
        })
    return rows


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="AutoCAD COM bridge")
    parser.add_argument("--check", action="store_true", help="connect and print a summary")
    parser.add_argument("--layers", action="store_true", help="list layers")
    parser.add_argument("--counts", action="store_true", help="entity type distribution")
    parser.add_argument("--pdf", help="plot active layout to this PDF")
    parser.add_argument("--media", help="paper name, e.g. ISO_A1_(841.00_x_594.00_MM)")
    args = parser.parse_args()

    acad = connect()
    if acad.Documents.Count == 0:
        print("AutoCAD is running but no drawing is open. Open a drawing or call acad.new_document(app) first.")
        return 1
    doc = get_document(acad)

    if args.check or not any((args.layers, args.counts, args.pdf)):
        print("AutoCAD:", acad.Version)
        print("document:", doc.Name)
        print("modelspace entities:", doc.ModelSpace.Count)
        try:
            print("INSUNITS:", doc.GetVariable("INSUNITS"))
        except Exception:
            pass
    if args.layers:
        for row in layer_report(doc):
            print(row)
    if args.counts:
        for name, count in sorted(entity_counts(doc).items(), key=lambda kv: -kv[1]):
            print(f"{name}: {count}")
    if args.pdf:
        path = plot_pdf(doc, args.pdf, media=args.media, overwrite=True)
        print("pdf:", path, os.path.getsize(path), "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
