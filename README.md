# 问题收集台

在 Windows 上随手截图、标注、写说明，攒够一批后一次核对。可以把正文和多张独立的图片分别粘贴到同一次对话，也可以导出包含说明和附件的 ZIP。

## 开始使用

完整解压 Windows 包，打开名称为「问题收集台 V版本号」的程序。保留旁边的 `app` 和 `runtime` 文件夹。

1. 用操作台管理问题，用紧凑模式对照图片写说明，用小窗快速截图。可按 F1 截图，也可右键粘贴图片或文件。
2. 可只保存图片。组图说明与每张图片的说明独立，标注支持撤销、重做、移动和拉伸。
3. 在棋盘格工具中选「实心遮挡」，再画框。普通像素块和半透明填充不适合隐藏敏感文字。PDF 支持按页标注，Word 分页需要本机安装 Microsoft Word。
4. 按批次勾选问题，查看「预览提交」，核对目标对话、正文、图片和其他附件。复制后在目标对话手动粘贴并发送。

**不要把私人备份发给别人。** 私人备份保留未遮挡的图片、文档、提示词和草稿。只有提交图会合成遮挡效果。含实心遮挡的备份需用支持该功能的版本恢复。

更多操作见[使用说明](使用说明.txt)，当前版本见 [VERSION](VERSION)，更新记录见 [CHANGELOG.md](CHANGELOG.md)。

## 从源码启动

使用 Windows x64、标准 Python 3.12（含 Tcl/Tk）。以下命令在仓库根目录用 PowerShell 执行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.pyw
```

默认工作区为 `%LOCALAPPDATA%\问题收集台`。可在启动前设置环境变量 `ISSUE_DESK_DATA` 指向独立测试目录。真实工作区不应放入版本库。

## 测试与打包

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python -B tests/v12_store_qa.py .
& $python -B tests/v12_backup_qa.py .
& $python -B tests/v12_submission_qa.py .
& $python -B tests/v12_quality_qa.py .
& $python -B tests/v121_solid_qa.py .
& $python -B tests/v121_solid_qa.py . --ui
& $python -B package_trial.py
```

测试使用合成数据。需要跨版恢复验证时，将 `ISSUE_DESK_V12_APP` 指向可信的旧版 v1.2 的 app 目录。未提供时会跳过跨版部分。界面测试模拟剪贴板，真实聊天客户端粘贴需单独验收。

打包会使用 .NET Framework 的 64 位 C# 编译器，产物在 `dist/` 下。保持程序名不变，创建新版本时用 `python app_version.py --bump patch` 提升修订号。功能版和大版本可分别用 minor、major。重复构建同一版本无需升级版本号。版本文件同时决定窗口、关于页、Windows 文件属性、程序名和压缩包名。Git 标签由大写 V 和该版本号组成。
