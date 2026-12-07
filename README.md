# 米壳 OCR 古籍智能整理系统

> 面向中国古典文献阅读、OCR 识别、校订与研读的工具，提供桌面版、电脑网页版和手机网页版。



[三种使用形态](#三种使用形态) · [功能概览](#功能概览) · [桌面版启动](#windows-快速开始) · [技术栈](#技术栈) · [常见问题](#常见问题) · [许可证](#许可证)

## 三种使用形态

| 形态 | 使用入口 | 适用场景 |
| --- | --- | --- |
| **桌面版** | Windows 桌面程序；源码运行方法见下文 | 持续整理文献，使用截图 OCR、资源管理器右键 OCR 等本机功能 |
| **网页版（电脑）** | 电脑浏览器打开 [ocr.gujimi.cn](https://ocr.gujimi.cn/) | 无需安装桌面程序，在大屏上对照图版与文字，进行识别、校订和研读 |
| **网页版（手机）** | 手机浏览器打开 [ocr.gujimi.cn](https://ocr.gujimi.cn/) | 随时打开材料，进行文字识别、查看结果和古文研读 |

### 桌面版

在 Windows 中以独立窗口运行，提供图文阅读、OCR、校订、研读和 PDF 处理。通过本机集成，还可使用全局截图快捷键、资源管理器右键 OCR、系统托盘及独立结果窗口。本文的 Windows 快速开始介绍本仓库源码的本地启动方法。

### 网页版（电脑）

通过浏览器访问网站，无需安装 Python 或 WebView2。利用电脑屏幕进行图文对照、文字编辑和 AI 研读，适合希望直接在线使用的用户。

### 网页版（手机）

与电脑网页版使用同一网址，界面按手机屏幕自适应：图版与文字区上下排列，工具栏可横向滑动。适合移动阅读、临时识别与随手查阅，长篇文字的精细校订可在电脑上进行。

**使用提示**：截图 OCR、资源管理器右键菜单及托盘属于桌面版的系统集成功能。网页版在浏览器中使用，具体能力以网站当前提供的入口为准。

## 功能概览

**识别原书 → 对照校订 → 整理研读 → 导出成果**

图版与文字结果可并排或上下显示，在同一工作区完成识别、修改和研读。

### 单页与整本 PDF 识别

- **识别本页**：处理当前图片或 PDF 页面；**识别本文档**：逐页识别当前打开的整份 PDF，支持跳过已有文字层的页面、查看进度及中途取消。两项操作可在图版右键菜单中选择。
- 支持配套扩展包提供的本地 PP-OCRv6，也可配置 Paddle OCR、百度 OCR、看典 OCR、MinerU 等在线服务，或将支持视觉输入的 AI 模型加入 OCR 引擎列表。PaddleOCR-Mix 由 VL1.8 识别文字、PP-OCRv6 提供坐标；坐标不完整时部分字框可能使用估算位置。

### 古籍版面处理

- **夹注后处理**：PP-OCRv6（在线或本地）、百度高精度含位置版和看典 v2 支持夹注合并、括号及颜色处理。
- **版心**：框选版心、眉批等区域，设置保留、排除或移至页末；标记可应用于本页、全书或奇偶页。
- **分栏**：用水平、竖直分栏线划分复杂页面，指定阅读顺序，并可将分栏设置应用到全文档。

### 图文对照与人工校订

- 对照原图编辑文字，使用查找替换、撤销重做、横竖排切换、逆列和合行整理结果。
- 结合引擎返回的坐标进行图文定位与高亮；朗读选区或全文，边听边核对图版。
- **选择复制模式**：双层 PDF 可直接复制内嵌文字；若当前页面没有内嵌文字层，该菜单项会置灰并给出提示。
- 提供多套界面主题，本版本首次启动默认使用“青简”；此后会记住用户选择的主题。

### 文字规范与 AI 校理

- **字形转换**：简转繁、繁转简、旧字形转新字形、异体字转正体字。
- **AI 辅助**：用 AI 标点补充句读、AI 理校提出校理建议，或借助视觉模型对照图像检查识别差异。

### 古文研读与 AI 助手

- **释读与翻译**：笺注、简释、详解、今译、古译和英译，也可辅助吟诗、作赋。
- **对话与自定义**：向 AI 助手继续提问，或为“万能 AI”设置名称和提示词。
- **研读与查询**：切换古文研读模式，将选中文字送往辞书、诗文及古籍网站查询。

### 截图 OCR

- 使用全局快捷键框选屏幕内容，调用选定引擎识别；可随时打开独立的截图 OCR 结果窗口。
- 结果窗口支持**图文对照**：左侧显示原截图，右侧识别结果工具栏固定在结果区上方；可选择文字、编辑、复制、朗读、导出和查看历史记录。图片默认适应窗口，可拖动平移，滚轮每格约缩放 5%；“识别图片”可用当前引擎重新识别。
- 桌面版截图 OCR 设置、识别结果窗口均可打开历史记录；朗读与停止朗读合并在同一菜单。

### 右键 OCR

- 为 Windows 资源管理器添加图片识别菜单，最多可设置 3 个不同配置的菜单，分别设置菜单名称、OCR 引擎和导出格式。
- 右键图片即可识别并保存为 TXT、Markdown、DOCX 或带近似文字层的 PDF；可保存到原文件同级目录或专用子文件夹。

### PDF 页面编辑

- 旋转、插入、删除和调整页面次序，统一页面尺寸，裁剪页面边缘。
- 拆分对开页，或将指定页面导出为独立 PDF。

### 结果导入与多格式导出

- **导入**：JSON、TXT、Markdown，继续整理已有文本。
- **导出**：TXT、Markdown、HTML、JSON、DOCX，以及可搜索、可复制的双层 PDF（PDF-S）。

> 双层 PDF 使用模型返回的坐标；未返回精确坐标时采用估算位置，导出时会提示。

## Windows 快速开始

以下步骤用于在 Windows 上运行桌面版源码；网页版可直接通过上方网址使用。

### 环境要求

- Windows 10/11
- Python 3.11 或更高版本
- Microsoft Edge WebView2 Runtime
- 使用在线 OCR/AI 时，需要可用的网络连接及对应服务凭据；本地 OCR 使用配套扩展包

### 安装并启动

在源码目录打开 PowerShell：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe launcher\mike_ocr_app_launcher.py
```

也可以双击 `start_mike_ocr.cmd`。脚本会优先使用项目内 `.venv`，启动时自动检测本地 OCR 扩展包。

### 安装本地 OCR 扩展包

本项目源码支持 **PP-OCRv6 本地 OCR**，提供精确、均衡和极速三种档位。本地识别无需云端 API Key。

1. 下载配套的本地 OCR 扩展包，将完整的 `OCR_extension` 文件夹解压到源码根目录（与 `launcher/` 文件夹同级）。
2. 保留扩展包内的运行时、依赖和模型目录结构，例如：

   ```text
   米壳OCR项目源码/
   ├── launcher/
   │   └── mike_ocr_app_launcher.py
   ├── start_mike_ocr.cmd
   └── OCR_extension/
       ├── mike_ocr_ocr_runtime.exe
       ├── model_packages/
       │   └── PP-OCRv6/
       └── …（扩展包附带的其他依赖）
   ```

3. 重新启动软件，等待本地 OCR 运行时就绪，在“OCR 引擎”中选择本地 PP-OCRv6 档位。

扩展包也可安装到 `%LOCALAPPDATA%\MikeOCR\OCR_extension`。如存放于其他目录，可通过环境变量 `MIKE_OCR_RUNTIME_DIR` 指定扩展包路径。

未安装扩展包或运行时启动失败时，阅读器仍可使用在线 OCR 和 AI 功能；安装好扩展包后重启即可自动检测。

## OCR 与数据说明

- **服务配置**：在应用内选择 OCR 或 AI 服务并填写凭据。API Key、令牌和个人配置文件应在本机保存，勿提交到 Git。
- **在线处理**：所选页面图像或文本会发送给对应服务，请根据材料性质确认服务商的数据处理政策。
- **本地识别**：安装配套扩展包后，PP-OCRv6 在本机运行，识别图像不发送至云端 OCR 接口。运行时与模型随扩展包提供，安装方法见上文。

## 技术栈

桌面端以 **Python + WebView2** 运行，使用 **HTML、CSS 和 JavaScript** 构建阅读与编辑界面。

| 层次 | 主要技术 | 用途 |
| --- | --- | --- |
| 桌面窗口 | pywebview、Edge WebView2 | 界面显示、JavaScript/Python 桥接 |
| 本机服务 | Python 3.11+、http.server、socketserver | 页面资源、本机接口、服务协调 |
| 界面交互 | 原生 JavaScript、Tailwind CSS、Font Awesome | 阅读器、编辑器、工具面板与图标 |
| PDF 处理 | PDF.js、PyMuPDF、pdf-lib | 页面渲染、文字层读取、页面编辑与 PDF 构建 |
| 图像处理 | Pillow、Canvas API | 图像处理、截图及识别图像准备 |
| 文档处理 | Mammoth、Marked、JSZip | DOCX 解析、Markdown 渲染、文档打包 |
| Windows 集成 | pythonnet、Windows Forms、Win32 API | 框选、快捷键、托盘、剪贴板、右键菜单 |
| 本机朗读 | .NET System.Speech | 语音合成与朗读控制 |
| 本地存储 | localStorage、IndexedDB、JSON 文件 | 配置、文档缓存、截图识别历史 |
| 在线服务 | Requests、urllib | OCR 与 AI 接口请求 |

**识别与模型接入**：Paddle OCR、百度 OCR、看典 OCR、MinerU，以及用户配置的多模态和文本 AI 模型。本地 PP-OCRv6 通过可选运行时提供。

## 项目结构

```text
.
├── start_mike_ocr.cmd          # 一键启动脚本（优先使用项目内 .venv）
├── requirements.txt             # Python 依赖
├── launcher/                    # 桌面启动层
│   ├── mike_ocr_app_launcher.py # Windows 桌面窗口与启动入口
│   ├── mike_ocr_launcher.py     # 本机 HTTP 服务及运行协调
│   ├── mike_ocr_ocr_runtime.py  # 可选本地 OCR 运行时入口
│   └── mike_logo.ico            # 应用图标
├── OCR_extension/               # 可选：本地 OCR 扩展包（运行时与模型）
└── guji_ocr/
    ├── reader/                  # 主阅读器（入口 HTML 已按模块拆分）
    │   ├── 米壳OCR古籍智能整理系统.html
    │   ├── reader.css           # 阅读器样式
    │   ├── reader-core.js       # 核心流程与初始化（启动后固定进入普通 OCR 模式）
    │   ├── reader-ocr.js        # OCR 引擎调用与识别流程
    │   └── reader-tools.js      # 工具面板、主题切换与导出功能
    ├── quick_ocr/               # 截图/右键 OCR：桌面服务与界面
    │   ├── quick_ocr.py         # 系统托盘、全局快捷键、右键菜单
    │   ├── quick_ocr.js / .css  # 截图 OCR 界面
    │   ├── quick_ocr_result.*   # 独立结果窗口（HTML / CSS / JS）
    │   ├── quick_ocr_history.js # 截图识别历史
    │   └── quick_ocr_sound.py   # 提示音
    ├── pdf_editor/              # PDF 页面编辑：服务与界面
    │   ├── pdf_page_editor.py   # 页面编辑服务
    │   └── pdf_page_editor.js / .css  # 页面编辑界面
    ├── services/                # 本机服务、账号、反馈与 Windows 集成
    │   ├── server.py            # 主 HTTP 服务
    │   ├── ocr_server.py        # OCR 请求调度
    │   ├── remote_proxy.py      # 在线服务代理
    │   ├── ppocr_worker_pool.py # 本地 PP-OCRv6 工作进程池
    │   ├── cloud_auth_webview.py # 云端账号登录
    │   ├── desktop_feedback.py / .js # 桌面反馈通道
    │   ├── windows_speech.py    # .NET 语音朗读
    │   └── open_main_window.py  # 唤起主窗口
    ├── shared/                  # 前端共享数据
    │   └── dict.js              # 繁简异旧字形转换字词表
    └── assets/                  # 静态资源
        ├── 咪薖logo.jpg
        ├── libs/                # 本地第三方库：PDF.js、Font Awesome、Tailwind 编译产物及各库许可证文本
        └── styles/              # Tailwind 样式源（tailwind.input.css）
```

阅读器主程序位于 `reader/`，运行时以 `guji_ocr` 作为 HTTP 根目录，加载 `/reader/米壳OCR古籍智能整理系统.html`；三个 `reader-*.js` 按 OCR → Tools → Core 顺序延迟加载。DOCX 等功能所需的部分外部库（JSZip、PDFLib、opentype.js 等）在首次使用对应功能时按需加载。

## 常见问题

### 启动时提示缺少 WebView2 Runtime

安装 Microsoft Edge WebView2 Runtime 后再启动阅读器。桌面窗口依赖该运行时显示界面。

### 为什么 OCR/AI 提示需要 API Key？

所选服务需要自己的账号或 API 凭据。请在应用配置界面填写，并确认服务商的收费和数据政策；源码仓库不提供他人的密钥。

### 能否直接识别整本 PDF？

支持。打开 PDF 后，在主页点击“识别文档”即可逐页识别整份 PDF；识别完成后可在结果区校订。

### 截图 OCR 没有响应怎么办？

在设置中启用截图 OCR、选择可用引擎并确认快捷键没有与其他软件冲突。默认快捷键是 `Alt+Z`。

## 许可证

本项目采用 [PolyForm Noncommercial License 1.0.0](LICENSE)，属于源码可用许可，不是 OSI 定义的开源许可证。

- **非商业用途**：个人学习、研究及其他许可允许的用途，可按许可证使用。
- **商业用途**：商业使用、部署、集成或再分发，须事先取得作者书面授权或另行购买商业许可。
- **授权联系**：`ccc.1@qq.com`。

许可证仅适用于作者拥有或有权授权的部分。第三方组件遵循各自许可证，相关文本见 `guji_ocr/assets/libs/licenses/`。
