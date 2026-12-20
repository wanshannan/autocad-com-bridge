# autocad-com-bridge 安装说明

## 1. 依赖

- Windows + AutoCAD（在 AutoCAD 2022，`24.1s (LMS Tech)` 上验证；其他版本多数兼容）
- Python 3.10+，需要 `pywin32`（`pythoncom`、`win32com.client`）
- 可选：PyMuPDF（`fitz`）用于把 PDF 预览渲染为 PNG；shapely 只用于可选的齿廓干涉校验
- 两期算量 `two_period_volume.py` 不需要 AutoCAD：`pip install -r requirements-volume.txt`
  （rasterio、scipy、shapely、pyproj、opencv、matplotlib、pyshp、ezdxf、
  python-docx；多源转换另需 laspy、plyfile、DracoPy、alosg）

```powershell
pip install pywin32
pip install pymupdf shapely
```

## 2. 安装技能

把 `autocad-com-bridge` 整个目录复制到所用客户端的技能目录：

- **DeepSeek Harness（DSH）**：`%USERPROFILE%\.dsh\skills\autocad-com-bridge\`
- Trae CN：`%USERPROFILE%\.trae-cn\skills\autocad-com-bridge\`
- Trae International：`%USERPROFILE%\.trae\skills\autocad-com-bridge\`

DSH 会监听用户技能目录，复制后技能列表/下一轮模型上下文会自动刷新，无需重启；如果列表还没变化，新开一轮对话或重启即可。

目录里应保留：

```
autocad-com-bridge/
├── SKILL.md
├── INSTALL.md
├── CHANGELOG.md
├── references/
│   ├── hard-won-quirks.md
│   ├── drawing-workflow.md
│   ├── cass-contours.md
│   ├── mine-cadastre-bridge.md
│   ├── two-period-volume.md
│   └── source-to-dsm.md
├── requirements-mine.txt
├── requirements-volume.txt
└── scripts/
    ├── acad.py
    ├── progress.py
    ├── gear.py
    ├── contour.py
    ├── mine_boundary_sheet.py
    ├── mine_cadastre/              # vendored v1.1.0: build_mine_shp.py, _core.py, LICENSE
    ├── two_period_volume.py
    ├── two_period_report.py
    ├── source_to_dsm.py
    └── validate_drawing.py
```

## 3. 验证

先启动 AutoCAD（任意图纸都行），然后：

```powershell
python "%USERPROFILE%\.dsh\skills\autocad-com-bridge\scripts\acad.py" --check
```

正常输出类似：

```
AutoCAD: 24.1s (LMS Tech)
document: Drawing1.dwg
modelspace entities: 0
INSUNITS: 4
```

再检查辅助模块能否导入（不会改动图纸）：

```powershell
python -c "import sys; sys.path.insert(0, r'%USERPROFILE%\.dsh\skills\autocad-com-bridge\scripts'); import acad, progress, gear, contour, validate_drawing; print('OK')"
```

两期算量模块不依赖 AutoCAD，可以只验证 CLI：

```powershell
python "%USERPROFILE%\.dsh\skills\autocad-com-bridge\scripts\two_period_volume.py" --help
```

## 4. 实时进度（v2 新增）

- `progress.CadProgress` 会在 AutoCAD 画布上方写绿色 TEXT HUD，同时写状态栏 `MODEMACRO`，并向标准输出打印 `PROGRESS ...` 行。
- 在 DSH 中用后台作业运行脚本，再定时读 `job_output`，可把进度同时回传给对话。
- HUD 必须在最终保存前用 `finish()` 删除；失败时用 `fail(stage, exc)` 留下可见的阶段/错误，再 `close()`。
- 要看到画布 HUD，AutoCAD 窗口必须可见、不要最小化；仅用 COM 的远程机器看不到 HUD。

## 5. 常见连接失败的处理

| 报错 | 原因 | 处理 |
|---|---|---|
| `ELEVATION_REQUIRED` / `请求的操作需要提升` | AutoCAD 以管理员身份运行，调用方不是 | 让调用方以与 AutoCAD 相同权限运行；本机 DSH 非提升进程也成功连接过，不要默认必须管理员 |
| `invalid class string` / `无效的类字符串`（提权进程） | 提权进程忽略用户级 COM 注册 | 注册机器级 ProgID（见下） |
| `操作无法使用`（MK_E_UNAVAILABLE） | AutoCAD 没在运行，或还在启动 | 先手动启动 AutoCAD，等界面就绪再试；或 `connect(autostart=True)`（会启动 AutoCAD） |
| `被呼叫方拒绝接收呼叫`（RPC_E_CALL_REJECTED） | AutoCAD 忙 | `acad.com_retry(...)` 包住完整的幂等操作，等待 1–2 s 重试；刚 `Documents.Add` 后也可能忙 |
| `AddDimRotated` 得出 122 / 31.5 而不是 244 / 63 | `SetVariable("DIMLFAC",2)` 没有作用于新建标注 | 对每个标注用 `acad.style_dimension(dim, linear_scale=2.0)`，它会设置 `LinearScaleFactor` 等属性 |
| 新图纸 `Documents.Add` 后图层设置失败 | 新文档还在初始化 | 用 `acad.new_document()` 等就绪，剩余设置用 `acad.com_retry` 重试 |

注册机器级 ProgID（需管理员 CMD）：

```cmd
reg add "HKLM\SOFTWARE\Classes\AutoCAD.Application\CLSID" /ve /t REG_SZ /d "{8B4929F8-076F-4AEC-AFEE-8928747B7AE3}" /f
reg add "HKLM\SOFTWARE\Classes\AutoCAD.Application.24\CLSID" /ve /t REG_SZ /d "{8B4929F8-076F-4AEC-AFEE-8928747B7AE3}" /f
```

注意：CLSID 随 AutoCAD 版本不同而不同。查询方法：

```cmd
reg query "HKCU\Software\Classes\AutoCAD.Application\CLSID" /ve
```

## 6. 已知版本差异（AutoCAD 2022、24.1s LMS Tech）

- `Documents.Add()` 返回方法代理，必须改用 `ActiveDocument`
- 没有 `AddDimLinear`，用 `AddDimRotated`
- 新建标注不会继承当前 `DIMTXT/DIMLFAC` 变量 → 用 `acad.style_dimension()`
- TrueType 字体声明失败，中文用 `txt.shx` + `gbcbig.shx`
- 出 PDF 必须显式指定 `DWG To PDF.pc3` 和 `monochrome.ctb`，否则 PDF 空白或缺失
- 1:1000、500×500 m 图幅需要 A1 纸面，A3 会被裁掉
- 米制模型 1:2000 不能用 `standard_scale=32`（类型库中 32 是 100:1）；
  用 `layout.UseStandardScale=False; layout.SetCustomScale(1,2)`，并检查页面
  与图框的实际尺寸
- 更完整的坑与验证记录见 `references/hard-won-quirks.md`
- CASS 原生与 CAD 自算等高线的测试流程见 `references/cass-contours.md`
