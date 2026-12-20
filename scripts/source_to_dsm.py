#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Convert point/mesh sources to a DSM GeoTIFF for two_period_volume.py.

Supported source kinds:
  * LAS point clouds (laspy; one .las file or a folder of .las files)
  * PLY point clouds / vertex meshes (plyfile; one .ply or folder; local coords
    plus Terra terra_osgbs/metadata.xml SRSOrigin when x/y are local)
  * CASS .dat/.txt text point files: point_id,code,easting,northing,elevation
  * 3D Tiles: DJI Terra terra_pnts (pnts feature-table POSITION + tileset
    transforms + ECEF→target CRS) and terra_b3dms Draco meshes (leaf tiles)
  * OSGB: DJI Terra terra_osgbs via optional alosg reader; mesh vertices are
    local offsets from metadata.xml SRSOrigin

All adapters sample per-cell median elevation by default into a float32
GeoTIFF.  They do not classify ground points and do not replace a certified
surface model.  Keep the source point cloud / mesh as the authority.

Example:
  python source_to_dsm.py --source ...\terra_las --out D:\tmp\a_las.tif ^
      --crs EPSG:4548 --resolution 0.5
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import rasterio
from rasterio.transform import from_origin
from pyproj import CRS, Transformer

sys.stdout.reconfigure(encoding="utf-8")


def _crs_from_text(s: str) -> Any:
    m = re.search(r"EPSG\s*:+\s*(\d+)", s, re.I)
    if m:
        return CRS.from_epsg(int(m.group(1)))
    return CRS.from_user_input(s)


def _metadata_origin(source: Path) -> tuple[float, float, float] | None:
    base = source if source.is_dir() else source.parent
    candidates = []
    for anc in [base] + list(base.parents)[:6]:
        candidates += [anc / "terra_osgbs" / "metadata.xml", anc / "metadata.xml"]
    for c in candidates:
        if c.is_file():
            try:
                root = ET.parse(c).getroot()
                def txt(name: str) -> str | None:
                    for el in root.iter():
                        if el.tag.rsplit("}", 1)[-1] == name and el.text:
                            return el.text.strip()
                    return None
                origin = txt("SRSOrigin")
                if origin:
                    vals = [float(x) for x in origin.split(",")[:3]]
                    if len(vals) == 3 and all(math.isfinite(v) for v in vals):
                        return vals[0], vals[1], vals[2]
            except Exception:
                continue
    return None


def _crs_from_metadata(source: Path) -> str | None:
    base = source if source.is_dir() else source.parent
    for anc in [base] + list(base.parents)[:6]:
        for c in (anc / "terra_osgbs" / "metadata.xml", anc / "metadata.xml"):
            if c.is_file():
                try:
                    root = ET.parse(c).getroot()
                    for el in root.iter():
                        if el.tag.rsplit("}", 1)[-1] == "SRS" and el.text:
                            return el.text.strip()
                except Exception:
                    pass
    return None


def _files_for(source: Path, suffixes: tuple[str, ...]) -> list[Path]:
    if source.is_file():
        return [source]
    if not source.is_dir():
        return []
    fs = []
    for p in source.rglob("*"):
        if p.is_file() and p.suffix.lower() in suffixes and ".temp" not in p.parts:
            fs.append(p)
    return sorted(set(fs))


# ---------------------------------------------------------------------------
# point readers
# ---------------------------------------------------------------------------

def load_las(source: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    import laspy
    paths = _files_for(source, (".las",))
    if not paths:
        raise RuntimeError("未找到 LAS 文件: %s" % source)
    xs, ys, zs = [], [], []
    n_files = 0
    for p in paths:
        with laspy.open(str(p)) as f:
            for ch in f.chunk_iterator(2_000_000):
                xs.append(np.asarray(ch.x, dtype=np.float64))
                ys.append(np.asarray(ch.y, dtype=np.float64))
                zs.append(np.asarray(ch.z, dtype=np.float32))
                n_files += 1
    x = np.concatenate(xs); y = np.concatenate(ys); z = np.concatenate(zs)
    return x, y, z, {"format": "LAS", "files": [str(p) for p in paths],
                     "chunks": n_files, "points": int(x.size)}


def load_ply(source: Path, origin_override: list[float] | None = None
             ) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    from plyfile import PlyData
    paths = _files_for(source, (".ply",))
    if not paths:
        raise RuntimeError("未找到 PLY 文件: %s" % source)
    xs, ys, zs = [], [], []
    for p in paths:
        pl = PlyData.read(str(p), mmap=True)
        if "vertex" not in pl:
            raise RuntimeError("PLY 没有 vertex 元素: %s" % p)
        v = pl["vertex"]
        names = v.data.dtype.names or ()
        for nm in ("x", "y", "z"):
            if nm not in names:
                raise RuntimeError("PLY vertex 缺少 %s: %s" % (nm, p))
        xs.append(np.asarray(v["x"], dtype=np.float64))
        ys.append(np.asarray(v["y"], dtype=np.float64))
        zs.append(np.asarray(v["z"], dtype=np.float32))
    x = np.concatenate(xs); y = np.concatenate(ys); z = np.concatenate(zs)
    origin = origin_override or _metadata_origin(source)
    world = bool(np.nanmax(np.abs(x)) > 100000 and np.nanmax(np.abs(y)) > 100000)
    if not world:
        if origin is None:
            raise RuntimeError("PLY 看起来是局部坐标，但找不到 metadata.xml SRSOrigin；请用 --origin x,y,z")
        ox, oy, oz = origin
        x = x + ox; y = y + oy; z = z + oz
    return x, y, z, {"format": "PLY", "files": [str(p) for p in paths],
                     "points": int(x.size), "local_coordinates": not world,
                     "origin": list(origin) if origin is not None else None}


def load_cass(source: Path, east_prefix: float | None = None
              ) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    paths = _files_for(source, (".dat", ".txt", ".csv"))
    if not paths:
        raise RuntimeError("未找到 CASS DAT/TXT 点文件: %s" % source)
    # A single text file is the normal interface.  If a directory is passed,
    # refuse silently combining unrelated files; the caller can pass one file.
    if len(paths) != 1:
        raise RuntimeError("CASS 点文件请逐个转换（目前目录下有 %d 个 txt/dat/csv）" % len(paths))
    p = paths[0]
    raw = p.read_bytes()
    text = None
    for enc in ("utf-8-sig", "gb18030", "gbk", "latin1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise RuntimeError("无法解码 CASS 点文件: %s" % p)
    xyz = []
    bad = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        f = [v.strip() for v in line.split(",")]
        if len(f) < 5:
            bad += 1
            continue
        try:
            e = float(f[2]); n = float(f[3]); z = float(f[4])
        except Exception:
            bad += 1
            continue
        if not (math.isfinite(e) and math.isfinite(n) and math.isfinite(z)):
            bad += 1
            continue
        xyz.append((e, n, z))
    if len(xyz) < 3:
        raise RuntimeError("CASS DAT 解析出的点数不足: %s" % p)
    a = np.asarray(xyz, dtype=np.float64)
    prefix_source = "none"
    if east_prefix is not None:
        a[:, 0] -= float(east_prefix)
        prefix_source = "--east-prefix"
    elif a[:, 0].max() > 10_000_000:
        # CASS files commonly carry the 2-digit zone prefix: 39 607651.126.
        pref = math.floor(a[:, 0].max() / 1_000_000) * 1_000_000
        a[:, 0] -= pref
        prefix_source = "auto prefix %g" % pref
    return a[:, 0], a[:, 1], a[:, 2].astype(np.float32), {
        "format": "CASS DAT/TXT", "file": str(p), "points": int(len(a)),
        "discarded_lines": bad, "east_prefix": prefix_source,
        "column_order": "id,code,easting,northing,elevation"}


# ---------------------------------------------------------------------------
# 3D Tiles
# ---------------------------------------------------------------------------

def _mat_from_json(v: list[float]) -> np.ndarray:
    return np.asarray(v, dtype=np.float64).reshape(4, 4).T


def walk_tileset(ts_path: Path, parent_mat: np.ndarray | None = None
                 ) -> list[tuple[Path, np.ndarray]]:
    """Expand nested tileset.json / tile json files and accumulate transforms."""
    d = json.loads(ts_path.read_text(encoding="utf-8"))
    root = d.get("root")
    if root is None:
        return []
    base = ts_path.parent
    parent = np.eye(4) if parent_mat is None else parent_mat
    out: list[tuple[Path, np.ndarray]] = []
    seen: set[tuple[str, tuple[float, ...]]] = set()

    def rec(node: dict[str, Any], pmat: np.ndarray) -> None:
        mat = pmat @ _mat_from_json(node["transform"]) if node.get("transform") else pmat
        con = node.get("content")
        if con and con.get("uri"):
            uri = str(con["uri"])
            p = (base / uri).resolve()
            if p.suffix.lower() == ".json":
                rec_json(p, mat)
            elif p.suffix.lower() in (".pnts", ".b3dm"):
                key = (str(p), tuple(np.round(mat.ravel(), 8)))
                if key not in seen:
                    seen.add(key)
                    out.append((p, mat))
        for ch in node.get("children", []) or []:
            rec(ch, mat)

    def rec_json(p: Path, pmat: np.ndarray) -> None:
        nonlocal base
        if not p.is_file():
            return
        d2 = json.loads(p.read_text(encoding="utf-8"))
        r2 = d2.get("root")
        if r2 is None:
            return
        old = base
        base = p.parent
        try:
            rec(r2, pmat)
        finally:
            base = old

    try:
        rec(root, parent)
    except Exception as exc:
        raise RuntimeError("3D Tiles tileset 解析失败 %s: %s" % (ts_path, exc))
    return out


def _pnts_xyz(p: Path, mat: np.ndarray) -> tuple[np.ndarray, int]:
    b = p.read_bytes()
    if b[:4] != b"pnts":
        raise RuntimeError("不是 pnts: %s" % p)
    _, ver, bl, ftj, ftb, btj, btb = __import__("struct").unpack_from("<4s6I", b, 0)
    ft = json.loads(b[28:28 + ftj].decode("utf-8"))
    n = int(ft["POINTS_LENGTH"])
    pos_info = ft.get("POSITION")
    if not pos_info or "byteOffset" not in pos_info:
        raise RuntimeError("pnts 没有原始 POSITION（可能是量化位置，目前未实现）: %s" % p)
    off = 28 + ftj + int(pos_info["byteOffset"])
    pos = np.frombuffer(b, dtype="<f4", count=n * 3, offset=off).reshape(-1, 3).astype(np.float64)
    rtc = ft.get("RTC_CENTER")
    if rtc is not None:
        pos += np.asarray(rtc, dtype=np.float64)[None, :]
    w = pos @ mat[:3, :3].T + mat[:3, 3]
    return w, n


def _glb_from_b3dm(b: bytes) -> bytes:
    import struct
    _, ver, bl, ftj, ftb, btj, btb = struct.unpack_from("<4s6I", b, 0)
    off = 28 + ftj + ftb + btj + btb
    glb = b[off:]
    if glb[:4] != b"glTF":
        raise RuntimeError("b3dm 内未找到 GLB")
    return glb


def _b3dm_xyz(p: Path) -> tuple[np.ndarray, int]:
    import struct
    try:
        import DracoPy
    except Exception as exc:
        raise RuntimeError("读取 Draco b3dm 需要 DracoPy: %s" % exc)
    b = p.read_bytes()
    glb = _glb_from_b3dm(b)
    jlen, jtype = struct.unpack_from("<II", glb, 12)
    g = json.loads(glb[20:20 + jlen].decode("utf-8"))
    bin_start = 20 + jlen + 8
    binblob = glb[bin_start:bin_start + int(g["buffers"][0]["byteLength"])] if g.get("buffers") else b""
    out = []
    for me in g.get("meshes", []) or []:
        for prim in me.get("primitives", []) or []:
            ext = (prim.get("extensions") or {}).get("KHR_draco_mesh_compression")
            pts = None
            if ext is not None:
                bv = g["bufferViews"][int(ext["bufferView"])]
                off = int(bv.get("byteOffset", 0)); ln = int(bv["byteLength"])
                dm = DracoPy.decode(binblob[off:off + ln])
                pts = np.asarray(dm.points, dtype=np.float64)
                try:
                    faces = np.asarray(dm.faces)
                    if faces.size:
                        # add triangle centroids to fill vertex-grid holes
                        out.append(pts)
                        out.append(pts[faces].mean(axis=1))
                        continue
                except Exception:
                    pass
            else:
                pos_idx = (prim.get("attributes") or {}).get("POSITION")
                if pos_idx is not None:
                    acc = g["accessors"][pos_idx]; bv = g["bufferViews"][acc["bufferView"]]
                    off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
                    cnt = int(acc["count"])
                    pts = np.frombuffer(binblob, dtype="<f4", count=cnt * 3, offset=off).reshape(-1, 3).astype(np.float64)
            if pts is not None and len(pts):
                out.append(pts)
    if not out:
        return np.empty((0, 3), dtype=np.float64), 0
    r = np.vstack(out)
    return r, len(r)


def walk_b3dm_leaves(ts_path: Path, parent_mat: np.ndarray | None = None
                     ) -> list[tuple[Path, np.ndarray]]:
    """Walk the *actual* tileset hierarchy and return leaf b3dm contents.

    DJI's REPLACE-refined mesh tiles put a coarse b3dm on a node that also has
    children (which point to a different tileset.json).  Filename-prefix
    filtering is wrong for these names, so recurse the JSON references.
    """
    parent = np.eye(4) if parent_mat is None else parent_mat
    out: list[tuple[Path, np.ndarray]] = []
    seen: set[tuple[str, tuple[float, ...]]] = set()

    def rec_ts(ts: Path, mat: np.ndarray) -> None:
        d = json.loads(ts.read_text(encoding="utf-8"))
        root = d.get("root")
        if root is not None:
            rec_node(root, mat, ts.parent)

    def rec_node(node: dict[str, Any], pmat: np.ndarray, base: Path) -> None:
        mat = pmat @ _mat_from_json(node["transform"]) if node.get("transform") else pmat
        con = node.get("content") or {}
        uri = con.get("uri")
        p = (base / str(uri)).resolve() if uri else None
        if p is not None and p.suffix.lower() == ".json":
            rec_ts(p, mat)
            return
        children = node.get("children") or []
        if p is not None and p.suffix.lower() == ".b3dm" and not children:
            key = (str(p), tuple(np.round(mat.ravel(), 8)))
            if key not in seen:
                seen.add(key); out.append((p, mat))
            return
        for ch in children:
            rec_node(ch, mat, base)

    rec_ts(ts_path, parent)
    return out


def load_3dtiles(source: Path, crs_text: str = "EPSG:4548"
                 ) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    src = source
    if src.is_file():
        ts = src
        root_dir = src.parent
    else:
        ts = src / "tileset.json"
        root_dir = src
    if not ts.is_file():
        # maybe user passed a block subdirectory; find one tileset
        cand = list(src.rglob("tileset.json"))
        if len(cand) == 1:
            ts = cand[0]; root_dir = ts.parent
        else:
            raise RuntimeError("未找到 tileset.json: %s" % source)
    tiles = walk_tileset(ts)
    if not tiles:
        raise RuntimeError("tileset.json 下没有 pnts/b3dm 内容")
    pnts = [(p, m) for p, m in tiles if p.suffix.lower() == ".pnts"]
    b3 = [(p, m) for p, m in tiles if p.suffix.lower() == ".b3dm"]
    # For Terra mesh trees use leaf b3dm only; for pnts ADD refinement all
    # levels contain points and must be summed.
    if b3:
        b3 = walk_b3dm_leaves(ts)
    if not pnts and not b3:
        raise RuntimeError("tileset 中没有可读取的 pnts/b3dm")
    tr = Transformer.from_crs(4978, _crs_from_text(crs_text), always_xy=True)
    xs, ys, zs = [], [], []
    used = 0
    for p, m in pnts:
        w, n = _pnts_xyz(p, m)
        if n:
            x, y, z = tr.transform(w[:, 0], w[:, 1], w[:, 2])
            xs.append(np.asarray(x, np.float64)); ys.append(np.asarray(y, np.float64))
            zs.append(np.asarray(z, np.float32)); used += n
    for p, m in b3:
        q, n = _b3dm_xyz(p)
        if n:
            w = q @ m[:3, :3].T + m[:3, 3]
            x, y, z = tr.transform(w[:, 0], w[:, 1], w[:, 2])
            xs.append(np.asarray(x, np.float64)); ys.append(np.asarray(y, np.float64))
            zs.append(np.asarray(z, np.float32)); used += n
    if not xs:
        raise RuntimeError("3D Tiles 未解析到顶点")
    x = np.concatenate(xs); y = np.concatenate(ys); z = np.concatenate(zs)
    return x, y, z, {"format": "3D Tiles", "tileset": str(ts),
                     "pnts_files": len(pnts), "b3dm_files": len(b3),
                     "points": int(x.size), "used_vertices": int(used),
                     "ecef_to_crs": "EPSG:4978 → %s" % crs_text}


# ---------------------------------------------------------------------------
# OSGB via optional alosg
# ---------------------------------------------------------------------------

@contextmanager
def _quiet_native():
    """alosg/OSG writes verbose notices to stdout/stderr; silence fd 1/2."""
    dn = open(os.devnull, "w")
    try:
        old1 = os.dup(1); old2 = os.dup(2)
        os.dup2(dn.fileno(), 1); os.dup2(dn.fileno(), 2)
        try:
            yield
        finally:
            os.dup2(old1, 1); os.dup2(old2, 2)
            os.close(old1); os.close(old2)
    finally:
        dn.close()


def _import_alosg() -> Any:
    try:
        import alosg
        return alosg
    except Exception:
        # The alosg __init__ optionally imports geopandas; on this machine its
        # optional dependency stack is newer-numpy incompatible.  The compiled
        # core does not need it.  Make that optional import fail as ImportError.
        sys.modules["geopandas"] = None
        import alosg
        return alosg


def _collect_inline_geometry(node: Any) -> np.ndarray:
    """Recursively collect vertices **and triangle centroids** from OSGB nodes.

    Vertex sampling alone left holes when a mesh triangle was larger than the
    0.5 m grid cell.  Adding one centroid per triangle turns the mesh into a
    denser point set without needing a full triangle rasterizer.
    """
    arrays = []
    stack = [node]
    while stack:
        n = stack.pop()
        gg = n.as_geometry()
        if gg is not None:
            v = gg.vertices
            if v is not None:
                arrays.append(np.asarray(v))
                try:
                    faces = gg.faces
                    if faces is not None and len(faces):
                        for st in range(0, len(faces), 200000):
                            ff = faces[st:st + 200000]
                            arrays.append(np.asarray(v)[ff].mean(axis=1).astype(np.float32))
                except Exception:
                    pass
            continue
        geode = n.as_geode()
        if geode is not None:
            for gg2 in geode.get_drawables_as_geometry():
                v = gg2.vertices
                if v is not None:
                    arrays.append(np.asarray(v))
                    try:
                        faces = gg2.faces
                        if faces is not None and len(faces):
                            for st in range(0, len(faces), 200000):
                                ff = faces[st:st + 200000]
                                arrays.append(np.asarray(v)[ff].mean(axis=1).astype(np.float32))
                    except Exception:
                        pass
            continue
        grp = n.as_group()
        if grp is not None:
            try:
                stack.extend(grp.get_children())
            except Exception:
                pass
    return np.vstack(arrays) if arrays else np.empty((0, 3), np.float32)


def load_osgb(source: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    origin = _metadata_origin(source)
    if origin is None:
        raise RuntimeError("OSGB 缺少 metadata.xml SRSOrigin；无法把局部坐标转到工程坐标")
    with _quiet_native():
        alosg = _import_alosg()
        if source.is_file():
            root = source
        elif (source / "Block.osgb").is_file():
            root = source / "Block.osgb"
        else:
            # pick first top-level Block*.osgb if present
            cands = sorted(source.glob("Block*.osgb"))
            if not cands:
                raise RuntimeError("OSGB 目录没有 Block.osgb: %s" % source)
            root = cands[0]
        leaves = alosg.find_leaves(str(root))
        if not leaves:
            raise RuntimeError("OSGB find_leaves 没有返回叶节点: %s" % source)
        xs, ys, zs = [], [], []
        nverts = 0
        for i, lf in enumerate(leaves):
            try:
                node = alosg.load(lf)
                v = _collect_inline_geometry(node)
                if len(v) == 0:
                    continue
                v = np.asarray(v, dtype=np.float64)
                xs.append(v[:, 0] + origin[0]); ys.append(v[:, 1] + origin[1])
                zs.append(v[:, 2] + origin[2]); nverts += len(v)
            except Exception:
                continue
    if not xs:
        raise RuntimeError("OSGB 没有采到顶点")
    x = np.concatenate(xs); y = np.concatenate(ys); z = np.concatenate(zs)
    return x, y, z, {"format": "OSGB (alosg)", "root": str(root),
                     "leaves": len(leaves), "vertices": int(x.size),
                     "origin": list(origin)}


# ---------------------------------------------------------------------------
# raster sampling
# ---------------------------------------------------------------------------

def _aggregate_cells(x: np.ndarray, y: np.ndarray, z: np.ndarray, res: float,
                     agg: str) -> tuple[np.ndarray, Any]:
    xmin = float(np.nanmin(x)); ymax = float(np.nanmax(y))
    xmax = float(np.nanmax(x)); ymin = float(np.nanmin(y))
    W = int(math.floor((xmax - xmin) / res)) + 1
    H = int(math.floor((ymax - ymin) / res)) + 1
    ix = np.floor((x - xmin) / res).astype(np.int64)
    iy = np.floor((ymax - y) / res).astype(np.int64)
    good = (ix >= 0) & (ix < W) & (iy >= 0) & (iy < H) & np.isfinite(z)
    ix = ix[good]; iy = iy[good]; z = z[good]
    cid = iy * W + ix
    ncell = W * H
    counts = np.bincount(cid, minlength=ncell)
    out = np.full(ncell, np.nan, dtype=np.float64)
    if agg == "mean":
        sums = np.bincount(cid, weights=z.astype(np.float64), minlength=ncell)
        ok = counts > 0
        out[ok] = sums[ok] / counts[ok]
    elif agg == "max":
        out = np.full(ncell, -np.inf, dtype=np.float64)
        np.maximum.at(out, cid, z)
        out[counts == 0] = np.nan
    elif agg == "min":
        out = np.full(ncell, np.inf, dtype=np.float64)
        np.minimum.at(out, cid, z)
        out[counts == 0] = np.nan
    else:  # median
        order = np.lexsort((z, cid))
        cs = cid[order]; zs = z[order]
        starts = np.r_[0, np.flatnonzero(np.diff(cs)) + 1]
        cnt = np.diff(np.r_[starts, len(cs)])
        pos = starts + (cnt - 1) // 2
        out[cs[starts]] = zs[pos]
    return out.reshape(H, W).astype(np.float32), (xmin, ymax, W, H)


def write_dsm(out_path: Path, x: np.ndarray, y: np.ndarray, z: np.ndarray,
              res: float, crs_text: str, agg: str, kind: str,
              source_info: dict[str, Any]) -> dict[str, Any]:
    crs = _crs_from_text(crs_text)
    t0 = time.time()
    arr, (xmin, ymax, W, H) = _aggregate_cells(x, y, z, res, agg)
    valid = np.isfinite(arr)
    no = int(valid.sum())
    if no == 0:
        raise RuntimeError("栅格化后没有有效像元")
    r = rasterio.crs.CRS.from_wkt(crs.to_wkt())
    tr = from_origin(xmin, ymax, res, res)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(out_path, "w", driver="GTiff", height=H, width=W,
                       count=1, dtype="float32", crs=r, transform=tr,
                       nodata=-9999.0, compress="deflate", pred=2, tiled=True) as ds:
        ds.write(np.where(valid, arr, -9999.0).astype(np.float32), 1)
    # Sidecar .prj for two_period_volume.py's dataset CRS reader.
    try:
        out_path.with_suffix(".prj").write_text(
            crs.to_wkt(version="WKT1_ESRI") or crs.to_wkt(), encoding="utf-8")
    except Exception:
        out_path.with_suffix(".prj").write_text(crs.to_wkt(), encoding="utf-8")
    meta = {"schema": "autocad-com-bridge.source_to_dsm/1.0",
            "format": kind, "source": source_info,
            "grid": {"width": W, "height": H, "resolution_m": res,
                     "origin_top_left": [xmin, ymax],
                     "valid_pixels": no, "valid_area_km2": float(no * res * res / 1e6),
                     "aggregation": agg, "crs": crs_text},
            "z_range_m": [float(np.nanmin(z)), float(np.nanmax(z))],
            "method_note": "Per-cell %s of point/vertex elevations. No ground classification, "
                           "no semantic editing. Vertex/point derived DSM, not survey-grade DTM." % agg,
            "runtime_seconds": round(time.time() - t0, 2)}
    out_path.with_suffix(".source.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def write_dsm_tin(out_path: Path, x: np.ndarray, y: np.ndarray, z: np.ndarray,
                  res: float, crs_text: str, kind: str,
                  source_info: dict[str, Any]) -> dict[str, Any]:
    """Rasterize a sparse CASS point set through a Delaunay TIN.

    1230 / 488 / 443 survey points do not fill a raster by binning; linear
    interpolation inside the Delaunay triangles is the normal way to make a
    surface from such a CASS DAT.  No extrapolation outside the convex hull.
    """
    from scipy.spatial import Delaunay
    from scipy.interpolate import LinearNDInterpolator
    t0 = time.time()
    xy = np.c_[x, y]
    # average duplicate XY (CASS coordinates can repeat for soft/check shots)
    u, inv = np.unique(xy, axis=0, return_inverse=True)
    if len(u) < len(xy):
        sums = np.bincount(inv, weights=z.astype(np.float64))
        cnts = np.bincount(inv)
        z = (sums / np.maximum(cnts, 1)).astype(np.float32)
        x = u[:, 0]; y = u[:, 1]
    tri = Delaunay(np.c_[x, y])
    x0 = float(x.min()); x1 = float(x.max()); y0 = float(y.min()); y1 = float(y.max())
    W = int(math.ceil((x1 - x0) / res)); H = int(math.ceil((y1 - y0) / res))
    xs = x0 + (np.arange(W) + 0.5) * res
    # north-up GeoTIFF row 0 is the northern edge; sample rows north→south
    # so array row order agrees with from_origin(x0, y1, res, res).
    ys = y1 - (np.arange(H) + 0.5) * res
    X, Y = np.meshgrid(xs, ys)
    # scipy returns nan outside the triangulated convex hull, no extrapolation.
    vals = LinearNDInterpolator(tri, z.astype(np.float64))(X, Y).astype(np.float32)
    valid = np.isfinite(vals)
    if not valid.any():
        raise RuntimeError("CASS TIN 栅格没有有效像元")
    crs = _crs_from_text(crs_text)
    r = rasterio.crs.CRS.from_wkt(crs.to_wkt())
    tr = from_origin(x0, y1, res, res)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(out_path, "w", driver="GTiff", height=H, width=W,
                       count=1, dtype="float32", crs=r, transform=tr,
                       nodata=-9999.0, compress="deflate", pred=2, tiled=True) as ds:
        ds.write(np.where(valid, vals, -9999.0).astype(np.float32), 1)
    out_path.with_suffix(".prj").write_text(
        crs.to_wkt(version="WKT1_ESRI") or crs.to_wkt(), encoding="utf-8")
    meta = {"schema": "autocad-com-bridge.source_to_dsm/1.0",
            "format": kind, "source": source_info,
            "grid": {"width": W, "height": H, "resolution_m": res,
                     "origin_top_left": [x0, y1], "valid_pixels": int(valid.sum()),
                     "valid_area_km2": float(valid.sum() * res * res / 1e6),
                     "aggregation": "Delaunay TIN, linear interpolation (no extrapolation)",
                     "crs": crs_text},
            "unique_xy_points": int(len(x)), "triangles": int(len(tri.simplices)),
            "z_range_m": [float(np.nanmin(z)), float(np.nanmax(z))],
            "method_note": "CASS points → Delaunay TIN → linear interpolation inside hull. "
                           "No extrapolation; no ground classification.",
            "runtime_seconds": round(time.time() - t0, 2)}
    out_path.with_suffix(".source.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def detect_kind(source: Path) -> str:
    if source.is_file():
        suf = source.suffix.lower()
        if suf in (".las", ".laz"):
            return "las"
        if suf == ".ply":
            return "ply"
        if suf in (".dat", ".txt", ".csv"):
            return "cass"
        if suf in (".json",) and source.name.lower().endswith("tileset.json"):
            return "3dtiles"
        if suf == ".osgb":
            return "osgb"
        raise RuntimeError("无法从文件后缀判断数据源类型: %s" % source)
    if source.is_dir():
        if (source / "tileset.json").is_file() and any(source.rglob("*.pnts")) or (source / "tileset.json").is_file() and any(source.rglob("*.b3dm")):
            return "3dtiles"
        if any(source.rglob("*.las")):
            return "las"
        if any(source.rglob("*.ply")):
            return "ply"
        if (source / "Block.osgb").is_file():
            return "osgb"
        if any(source.glob("*.osgb")):
            return "osgb"
        if any(source.glob("*.txt")):
            return "cass"
        # Terra project path: inspect known subdirs; ambiguous → error
        pc = source / "models" / "pc" / "0"
        kinds = []
        if (pc / "terra_las").is_dir(): kinds.append(("las", pc / "terra_las"))
        if (pc / "terra_ply").is_dir(): kinds.append(("ply", pc / "terra_ply"))
        if (pc / "terra_point_ply").is_dir(): kinds.append(("ply", pc / "terra_point_ply"))
        if (pc / "terra_pnts").is_dir(): kinds.append(("3dtiles", pc / "terra_pnts"))
        if (pc / "terra_b3dms").is_dir(): kinds.append(("3dtiles", pc / "terra_b3dms"))
        if (pc / "terra_osgbs").is_dir(): kinds.append(("osgb", pc / "terra_osgbs"))
        if len(kinds) == 1:
            return kinds[0][0]
        if kinds:
            raise RuntimeError("项目中存在多种数据源，请把 --source 指到具体子目录: " +
                               ", ".join(k + "=" + str(p) for k, p in kinds))
    raise RuntimeError("无法识别数据源: %s" % source)


def _actual_source(source: Path, kind: str) -> Path:
    """For a Terra project dir, resolve to its unique matching subdir."""
    if source.is_dir() and not any(source.glob("*.las")) and not any(source.glob("*.ply")) \
            and not (source / "tileset.json").is_file() and not (source / "Block.osgb").is_file():
        pc = source / "models" / "pc" / "0"
        cand = {"las": pc / "terra_las", "ply": [pc / "terra_ply", pc / "terra_point_ply"],
                "3dtiles": [pc / "terra_pnts", pc / "terra_b3dms"], "osgb": pc / "terra_osgbs"}
        one = cand.get(kind)
        if isinstance(one, list):
            avail = [x for x in one if x.is_dir()]
            if len(avail) == 1:
                return avail[0]
        elif one and one.is_dir():
            return one
    return source


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="LAS/PLY/OSGB/3D Tiles/CASS DAT → DSM GeoTIFF")
    ap.add_argument("--source", required=True, help="file or directory")
    ap.add_argument("--out", required=True, help="output DSM .tif")
    ap.add_argument("--kind", choices=["auto", "las", "ply", "cass", "3dtiles", "osgb"], default="auto")
    ap.add_argument("--crs", default="EPSG:4548", help="projected CRS for output (dataset CRS)")
    ap.add_argument("--resolution", type=float, default=0.5, help="sampling grid, metres")
    ap.add_argument("--agg", choices=["median", "mean", "max", "min"], default="median")
    ap.add_argument("--east-prefix", type=float, default=None, help="CASS easting prefix to subtract (auto if omitted)")
    ap.add_argument("--origin", help="explicit local origin x,y,z for PLY/OSGB")
    ap.add_argument("--overwrite", action="store_true")
    a = ap.parse_args(argv)
    try:
        t0 = time.time()
        source = Path(a.source).expanduser()
        kind = a.kind if a.kind != "auto" else detect_kind(source)
        source = _actual_source(source, kind)
        out = Path(a.out).expanduser()
        if out.exists() and not a.overwrite:
            raise RuntimeError("输出已存在，加 --overwrite: %s" % out)
        origin = [float(x) for x in a.origin.split(",")] if a.origin else None
        print("SOURCE: %s  KIND: %s" % (source, kind), flush=True)
        if kind == "las":
            x, y, z, meta = load_las(source)
        elif kind == "ply":
            x, y, z, meta = load_ply(source, origin)
        elif kind == "cass":
            x, y, z, meta = load_cass(source, a.east_prefix)
        elif kind == "3dtiles":
            x, y, z, meta = load_3dtiles(source, a.crs)
        elif kind == "osgb":
            x, y, z, meta = load_osgb(source)
        else:
            raise RuntimeError(kind)
        print("POINTS: %d  xyz range: E %.2f..%.2f N %.2f..%.2f Z %.2f..%.2f  load %.1fs" % (
            len(x), float(x.min()), float(x.max()), float(y.min()), float(y.max()),
            float(z.min()), float(z.max()), time.time() - t0), flush=True)
        if kind == "cass":
            m = write_dsm_tin(out, x, y, z, a.resolution, a.crs, kind, meta)
        else:
            m = write_dsm(out, x, y, z, a.resolution, a.crs, a.agg, kind, meta)
        print("DSM: %s  %dx%d @ %.3fg  valid %.6f km2  z %.1f..%.1f" % (
            out, m["grid"]["width"], m["grid"]["height"], a.resolution,
            m["grid"]["valid_area_km2"], m["z_range_m"][0], m["z_range_m"][1]), flush=True)
        print("META: %s" % out.with_suffix(".source.json"), flush=True)
        return 0
    except Exception as exc:
        print("ERROR: %s" % exc, file=sys.stderr, flush=True)
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
