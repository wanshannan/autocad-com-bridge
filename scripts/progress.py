# -*- coding: utf-8 -*-
"""Live progress for long AutoCAD COM drawing jobs.

Two channels update together:

* a temporary green TEXT HUD in the drawing area, and
* AutoCAD's status bar via the MODEMACRO system variable,
* plus a flushed stdout line such as ``PROGRESS 42% | 主视图 | 齿廓 3/4`` that
  a DSH background job can poll with job_output.

Call ``finish()`` when done so the HUD is deleted and MODEMACRO is cleared
BEFORE the final DWG is saved. Call ``fail(stage, exc)`` on error so the HUD
stays visible with the failing stage; call close() after inspecting it.

Example::

    from acad import connect, get_document
    from progress import CadProgress

    app = connect()
    doc = get_document(app)
    prog = CadProgress(app, doc, anchor=(40.0, 400.0), title="PGS-001")
    prog.update("图框与表格", 15)
    ...
    prog.finish()

The anchor is in drawing/model coordinates (left baseline of the HUD text).
Place it above the drawing extents and call app.ZoomExtents() after creating
the HUD so the user can see both the area being drawn and the progress line.
AutoCAD's window must be visible (not minimized) for the HUD to be seen.
"""
from __future__ import annotations

import time

import acad


def progress_bar(percent: float, width: int = 20) -> str:
    p = max(0.0, min(100.0, float(percent)))
    filled = int(round(p / 100.0 * width))
    return "#" * filled + "-" * (width - filled)


class CadProgress:
    """Temporary CAD HUD + MODEMACRO + flushed stdout progress reporter."""

    def __init__(self, app, doc, anchor, title: str = "绘图", hud_height: float = 10.0,
                 layer: str = "PROGRESS", text_style: str = "GB",
                 use_hud: bool = True, use_status: bool = True, use_stdout: bool = True,
                 quiet: bool = False):
        self.app = app
        self.doc = doc
        self.title = title
        self.hud = None
        self.use_status = use_status
        self.use_stdout = use_stdout
        self.quiet = quiet
        self.layer = layer
        self.last_line = None

        if use_hud:
            try:
                acad.ensure_layer(doc, layer, color=3, lineweight=35)  # bright green
            except Exception:
                pass
            try:
                acad.ensure_text_style(doc, "GB")
            except Exception:
                pass
            try:
                self.hud = acad.add_text(
                    doc.ModelSpace, "正在准备 ...", anchor[0], anchor[1], hud_height,
                    layer=layer, style=text_style, center=False)
            except Exception as exc:  # noqa: BLE001
                if not quiet:
                    print("CadProgress: cannot create HUD: %s" % exc, flush=True)
                self.hud = None
            if use_status:
                try:
                    doc.SetVariable("MODEMACRO", "%s | 准备中" % title)
                except Exception:
                    pass
            try:
                self.app.Update()
            except Exception:
                pass

    # -- output -------------------------------------------------------------
    def update(self, stage: str, percent: float, note: str = ""):
        """Show one progress update. percent is 0..100 (clamped for the bar)."""
        p = max(0.0, min(100.0, float(percent)))
        bar = progress_bar(p)
        text = "%s  [%s]  %3.0f%%  %s" % (self.title, bar, p, stage)
        if note:
            text += "  " + note
        self.last_line = text

        if self.use_stdout and not self.quiet:
            print("PROGRESS %3.0f%% | %s%s" % (
                p, stage, (" | " + note) if note else ""), flush=True)

        if self.hud is not None:
            try:
                self.hud.TextString = text
            except Exception as exc:  # noqa: BLE001
                if not self.quiet:
                    print("CadProgress: HUD update failed: %s" % exc, flush=True)
        if self.use_status:
            try:
                self.doc.SetVariable("MODEMACRO", "%s %d%% | %s" % (self.title, int(p), stage))
            except Exception:
                pass
        try:
            acad.com_retry(lambda: self.app.Update(), "app.Update progress", tries=20, delay=1.0)
        except Exception:
            pass
        return text

    def finish(self, message: str = "完成"):
        """Show 100%, pause briefly, then remove the HUD and clear the status bar."""
        try:
            self.update(message, 100)
        except Exception:
            pass
        time.sleep(0.4)
        self.close()

    def fail(self, stage: str, exc):
        """Leave a visible failure message in the HUD/status bar (does not close)."""
        text = "失败 @ %s: %s" % (stage, str(exc).replace("\n", " ")[:160])
        try:
            if self.hud is not None:
                self.hud.TextString = text[:200]
            self.doc.SetVariable("MODEMACRO", ("失败 %s" % stage)[:200])
            self.app.Update()
        except Exception:
            pass
        if self.use_stdout and not self.quiet:
            print("PROGRESS FAILED | %s | %s" % (stage, exc), flush=True)

    def close(self):
        """Delete the HUD, clear MODEMACRO, and refresh the window."""
        if self.hud is not None:
            try:
                acad.com_retry(lambda: self.hud.Delete(), "delete progress HUD", tries=20, delay=1.0)
            except Exception:
                pass
            self.hud = None
        if self.use_status:
            try:
                self.doc.SetVariable("MODEMACRO", "")
            except Exception:
                pass
        try:
            acad.com_retry(lambda: self.app.Update(), "app.Update after progress", tries=20, delay=1.0)
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.finish()
        else:
            self.fail("未捕获异常", exc)
        return False
