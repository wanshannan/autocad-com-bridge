# autocad-com-bridge

AutoCAD 2022 / CASS11 自动制图 + 测绘数据质检 + 两期土石方算量技能。
在 Windows 上通过 COM 驱动已安装的 AutoCAD，纯 Python 负责几何、数据校验和算量。

> 面向自动化与复核的工程工具：所有输出仍需按项目规则由专业人员确认，不替代正式测绘、
> 设计、结构或结算审签。

## 主要能力

### 1. AutoCAD COM 桥接与制图

- 连接/启动 AutoCAD、新建/打开/保存/另存 DWG、图层、文字样式、标注
- `CadProgress`：AutoCAD 画布 HUD + 状态栏 + 控制台实时进度
- A2 图纸、标题栏、图例、比例尺、指北针、BOM/参数表
- 已生成并验证：行星齿轮装配图、可升降桌三视图
- `validate_drawing.py`：文字越界、点坐标一致性、PDF→PNG 预览

### 2. 测量数据与 CASS11

- CASS `.dat` 点读取、自动展点/展高程点
- CASS11 原生命令：`ZHDM`、`ZHKZD`、`LINKSJX`、`DZX`
- `contour.py`：Delaunay TIN、等高线提取、去毛刺、Chaikin 圆滑、索引注记
- 已用 582 点数据验证，CAD 自算三角网与 CASS 结果一致
- A2 等高线图：图框、等高线高程注记、比例尺、指北针、图例

### 3. 矿权范围图

- `mine.json` → 严格坐标/面积/带号校验 → A2 矿权范围图 DWG + PDF
- 单区块/多区块、米制坐标/经纬度自动带号
- 原 `mine-cadastre-shp-export` v1.1.0 以 MIT 许可内置为 `mine_cadastre/`
- 真实采矿许可证 15 个拐点已实测通过

### 4. 两期算量（`two_period_volume.py`）

```powershell
# 给定边界：按给定范围算，但会核验（不替换给定边界）
python scripts\two_period_volume.py `
  --a "E:\...\期次A" --b "E:\...\期次B" `
  --outdir D:\out\given --boundary 范围.geojson

# 没有边界：自动从两期 DOM 提取裸露采场候选边界（trial_only）
python scripts\two_period_volume.py `
  --a "E:\...\期次A" --b "E:\...\期次B" `
  --outdir D:\out\auto --export-shp
```

- 公共格网：两期有效范围交集；默认取较小源分辨率并向 3 位小数取整
- 输出：net / lowering / raising / gross、面积、均值/中位/分位数
- **给定边界模式**：支持 GeoJSON、SHP、KML、DXF、3DMine 文本 `.3ds`；
  核验几何有效性、坐标系转换、共同有效数据覆盖率、与自动边界 IoU；
  无效几何会修复并标 warn，低于阈值仍按给定范围但标 warn
- **自动边界模式**：DOM ExG 裸地分割 → 开运算 → 最大连通域 → 填孔 →
  两期并集 → 多边形；无 DOM 时会报错，不静默替代
- 输出 JSON 报告、摘要、Δz 叠加图、采用边界 GeoJSON，可选 SHP/差值 GeoTIFF
- 每次运行默认生成 8 页 A4 **两期算量报告 DOCX**（封面、摘要、数据质量、
  边界核验、公式、结果、图件、限制、结论、附录、签署栏）

### 5. 多源接入（`source_to_dsm.py`）

先把点云/网格/文本点转换成派生 DSM GeoTIFF，再交给 `two_period_volume.py`：

```powershell
python scripts\source_to_dsm.py --source <LAS/PLY/OSGB/3D Tiles/目录> `
  --out D:\derived\a.tif --crs EPSG:4548 --resolution 0.5 --agg median
```

| 源 | 支持 |
|---|---|
| LAS | `.las` / `terra_las`，laspy 流式读，0.5m 实测 |
| PLY | `.ply` / `terra_ply` / `terra_point_ply`，局部坐标自动加 `SRSOrigin` |
| OSGB | `terra_osgbs`（可选 alosg，叶节点顶点+三角形形心，2m 实测） |
| 3D Tiles pnts | `terra_pnts`，tileset 层级/Transform、ECEF→EPSG:4548，0.5m |
| 3D Tiles b3dm | `terra_b3dms`，叶节点 Draco 网格 + 三角形形心，2m |
| CASS DAT/TXT | `点号,编码,东,北,高程`，自动去 39 带前缀；Delaunay TIN 线性内插 |

点云/网格适配器不做地面分类，结果只作格式支持与交叉校验；原始点云/网格才是权威。

## 验证结果（2026-12-20）

| 检查 | 结果 |
|---|---:|
| Python 语法编译 | 通过 |
| 全部模块导入 | 通过 |
| SKILL.md YAML / 引用路径 | 通过 |
| 原矿权技能 25 项 selftest | 25 通过 / 0 失败 |
| 2607→2608 自动边界 | 0.053279 km²，净 −12,601.70 m³（trial_only） |
| 2607→2608 给定边界 | 同值，verification pass |
| 2603→2609 给定 3DMine 边界 | 0.026014 km²，净 −47,047.76 m³ |
| 2603→2609 自动边界 | 0.057944 km²，净 −73,665.18 m³；与给定边界 IoU 0.443→warn，仍用给定 |
| LAS 2603→2609（给定边界） | −46,944.33 m³，差 DSM 0.22% |
| 3D Tiles pnts | −46,944.46 m³，差 0.22% |
| OSGB（2m） | −46,875.97 m³，差 0.37% |
| 3D Tiles b3dm（2m） | −46,812.38 m³，差 0.50% |
| PLY 2607→2609（2m） | −19,439.34 m³，差 DSM 1.91% |
| CASS 29期坐标1→2（TIN） | 0.024198 km²，净 −36,751.02 m³ |

详细数字、边界核验与限制见 [references/two-period-volume.md](references/two-period-volume.md)
和 [references/source-to-dsm.md](references/source-to-dsm.md)。

## 安装

见 [INSTALL.md](INSTALL.md)。最小依赖：

```powershell
pip install pywin32 pymupdf shapely
pip install -r requirements-volume.txt
```

`requirements-volume.txt` 包含 rasterio、scipy、pyproj、opencv、matplotlib、
pyshp、ezdxf、python-docx、laspy、plyfile、DracoPy、alosg（OSGB 可选）。
AutoCAD/CASS 需本地安装；两期算量的 raster/DOM 路径不需要 AutoCAD。

## 使用约定

- 完整说明在 [SKILL.md](SKILL.md)；各主题参考见 `references/`。
- 本技能在 DSH 中通过 `skill` 激活；也适合安装到其他支持 SKILL.md 的客户端。
- 生成 DWG/DOCX 等文件前先检查目标路径；`two_period_volume.py` 默认不覆盖已有产物。
- **测绘成果不是测量级/法定交付物**：DSM 未滤波、自动边界是试算、算量不是矿石储量。
- **矿权、坐标系统等以证照/主管部门为准**；请核对输入与最终核验状态。

## License

MIT — see [LICENSE](LICENSE). 内置的 `scripts/mine_cadastre/` 保留其原始 MIT 许可证。
