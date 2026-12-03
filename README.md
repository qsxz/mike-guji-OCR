# 米壳 OCR 古籍智能整理系统

这是米壳 OCR 古籍智能整理系统的公开源码版，面向中国古典文献的文字识别、古籍整理、文献研读与文档处理。



## 功能包含

- 单页图片/PDF 阅读与 OCR 结果编辑
- 在线 OCR 引擎与 AI 助手配置
- 截图 OCR、右键 OCR、OCR 历史记录
- 朗读辅校、夹注与分栏后处理
- PDF 页面编辑（旋转、插入、删除、尺寸、裁剪、拆分和导出）
- 反馈、下载中心、托盘与桌面窗口启动支持



## Windows 快速开始

要求：Windows 10/11、Python 3.11+、Microsoft Edge WebView2 Runtime。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
python mike_ocr_app_launcher.py
```

也可以运行 `start_open_source.cmd`。该启动脚本默认关闭本地模型依赖，只启动单页阅读器和在线服务。

API 密钥、令牌、邮箱和其他账号信息只能在本机配置，禁止提交到 Git。`.gitignore` 已覆盖常见的密钥、配置、缓存和运行数据文件。



## 许可证

本项目采用 [PolyForm Noncommercial License 1.0.0](LICENSE)。它是“源码可用”许可，不是 OSI 定义的开源许可证：

> 本项目公开源代码，允许个人及非商业用户免费使用和修改；商业使用需事先取得作者授权或购买商业许可证（ccc.1@qq.com）。

- 个人学习、研究、测试、兴趣项目可以免费使用、修改和分享；
- 教育机构、公共科研机构、公益组织和政府机构可按许可证规定使用；
- 商业使用、商业部署、商业集成、收费服务、商业再分发或将本项目用于营利性业务，必须事先取得作者书面授权或另行购买商业许可证。

本仓库的商业授权方式请通过 GitHub 仓库联系作者。未取得商业授权前，不得将本项目用于商业目的。

许可证只覆盖本项目作者拥有或有权授权的代码；Font Awesome、PDF.js 等第三方组件仍受其各自许可证约束。
