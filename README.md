# 米壳 OCR 古籍智能整理系统（开源版）

这是米壳 OCR 古籍智能整理系统的单页阅读器开源副本，面向中国古典文献的文字识别、古籍整理、文献研读与文档处理。

## 本副本包含

- 单页图片/PDF 阅读与 OCR 结果编辑
- 在线 OCR 引擎与 AI 助手配置
- 截图 OCR、右键 OCR、OCR 历史记录
- 朗读辅校、夹注与分栏后处理
- PDF 页面编辑（旋转、插入、删除、尺寸、裁剪、拆分和导出）
- 反馈、下载中心、托盘与桌面窗口启动支持

## 明确排除的内容

本目录暂不包含批量 OCR、OCR 测评/多模型互校模块及其后端 `batch_ocr`，也不包含模型权重、构建产物、发布包、测试数据、个人配置或账号信息。整本 PDF 批量 OCR 在开源版中会提示使用单页识别。

本副本也没有捆绑 PP-OCRv6/PaddleOCR 模型。若要使用本地 OCR，请在本机另行部署兼容的 OCR 服务；在线 OCR 可直接在软件设置中配置服务商地址和密钥。

## Windows 快速开始

要求：Windows 10/11、Python 3.11+、Microsoft Edge WebView2 Runtime。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
python mike_ocr_app_launcher.py
```

也可以运行 `start_open_source.cmd`。该启动脚本默认关闭本地模型依赖，只启动单页阅读器和在线服务。

API 密钥、令牌、邮箱和其他账号信息只能在本机配置，禁止提交到 Git。`.gitignore` 已覆盖常见的密钥、配置、缓存和运行数据文件。

## 隐私与启动统计

源码未包含个人 API 密钥、令牌、账号或个人路径。启动统计功能默认关闭，只有用户明确配置并同意后才会发送时间信息；服务端如需记录来源 IP，应由后台按其隐私政策处理。请在部署前审查并配置自己的后台地址与隐私告知。

## 许可证

本副本未擅自指定开源许可证。上传 GitHub 前，请根据项目方意愿补充 `LICENSE`（例如 MIT 或 Apache-2.0）及第三方依赖声明。
