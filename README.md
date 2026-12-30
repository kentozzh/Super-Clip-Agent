# Super Clip 1.1.3

1.1.3 修复了下载完成后将缓存目录误识别为另一部剧的问题。下载记录增加任务平均速度和断连重试次数。Mac 版同步了 MP4 起始集号识别和高光审核临时目录优化。

1.1.2 在 Windows 上缩短高光审核的临时目录路径，避免预览文件因超过系统路径长度限制而写入失败。

1.1.1 修正了 MP4 文件预览时的起始集号。旧版未确认的剪辑计划请取消后重新生成。

中文短剧会话剪辑应用。下载、混剪、独立高光和高光接原片在当前电脑上执行。桌面包内含 Electron、Python、FFmpeg、FFprobe、两个剪辑引擎、下载脚本、PyMySQL、语音识别和语音检测模型。运行时不需要 Codex、工作台、MCP、SSH 或另一台电脑。

## 使用

1. Windows x64 请完整解压 SuperClip-1.1.3-Windows-x64.zip 到短路径，打开 SuperClip 内的 Super Clip.exe。请保留 resources 和其他随附文件。
2. Mac 支持 macOS 14 及以上版本。Apple 芯片使用 SuperClip-1.1.3-macOS-arm64.zip，Intel 使用 SuperClip-1.1.3-macOS-x64.zip。在 Mac 上用系统归档实用工具解压，将 Super Clip.app 移入“应用程序”后打开。应用未经 Apple 开发者签名和公证，系统可能限制首次打开。
3. 在“设置”填写调度模型和密钥。默认使用百炼 qwen-plus，支持兼容 OpenAI Chat Completions 的 JSON 调度模型。剪辑引擎使用百炼。使用默认百炼地址时可以共用调度密钥，也可单独填写剪辑密钥。两者可读取 DASHSCOPE_API_KEY。输入框中的密钥和密码仅在本次运行期间使用，关闭后需重新填写。
4. 需要 YC 时，先按下文配置本机映射，再在“本地存储与 YC 片源”中填入只读连接。也可设置 YC_HOST、YC_PORT、YC_DATABASE、YC_USER、YC_PASSWORD。Windows 可沿用当前账户已有的 YC 受保护配置。保存后点击“检测当前配置”检查内核和配置，自检不验证余额或远端登录。使用本地分集文件夹无需配置 YC。
5. 输入“下载《完整剧名》前 5 集，制作 1 条混剪”，或者选择已有分集文件夹，输入“只做一条高光接原片”。也可以仅下载或要求多种模式。一次处理一部剧，支持 1 至 200 集。MP4 或 MOV 文件名末尾须带连续集号。混剪至少需要两集。选片后确认制作费用才开始剪辑。
6. 程序默认将原片副本和成片放到系统视频目录下的 Super Clip/原片 和 Super Clip/成片。可在设置中改为其他可写的绝对路径。成片按剧名和批次分开保存，文件列表可打开或定位。请保留足够的磁盘空间，剪辑会生成工作文件。处理期间请保持应用开启。

## YC 本机映射

将 [示例文件](config/yc-schema.example.json) 复制到用户主目录下的 `.super-clip/yc-schema.local.json`，或用环境变量 `YC_SCHEMA_FILE` 指定映射文件的绝对路径。开发版和打包版均按此规则读取。更换电脑时需单独迁移该文件。

示例中的值均为虚构名称。保留 JSON 键，将值替换为自己有权读取的表名和列名。名称以英文字母或下划线开头，只含英文字母、数字和下划线，最长 64 个字符。

- `catalog` 的 `table`、`pk`、`name`、`total`、`language` 分别对应剧目表、主键、剧名、总集数和语言。
- `parts` 的 `table`、`parent`、`position`、`file`、`stream` 分别对应分集表、剧目外键、集序、文件链接和播放列表链接。

填写只读连接时，可在界面覆盖两张表名。若留空，优先采用 `YC_TITLE_TABLE` 和 `YC_EPISODE_TABLE`，再使用映射文件中的值。请将真实映射保存在仓库外，不要在其中填写密码。

## 模式和限制

- 混剪按原工作台算法选择连续 2 到 4 集的组合。Windows 使用原有增强流程和独立 Paddle OCR，Mac 使用同一混剪引擎的 original 流程。两个平台均使用本地 CPU 进行转码和语音识别，速度取决于硬件。模型配置面向英文对白。
- 独立高光只输出精选片段。高光接原片从实际起始集第 15 秒以后选择起点，再拼接该集完整内容。双版使用同一组选片。若候选不足，实际交付数可能小于计划数。
- 自然语言调度和剧情分析需要联网调用模型。会话和所选目录名会提交给调度模型，剪辑模型会按需接收素材片段及剧情信息。调度单独计费，剪辑显示内核可提供的费用估算。仅处理有使用授权的素材。
- 新版独立保存下载台账、剪辑任务和本地回执。不会自动导入旧工作台或外部下载工具的台账。已有分集请直接选本地文件夹，避免重复下载。新版内的历史下载会触发重下确认。旧版已保存的本地文件不会被覆盖。旧版未结束的工作台任务仍须在原工作台核对。
- 关闭应用可能中断任务。再次打开时先核对批次，程序不会自动重新提交付费请求。

## 开发和打包

内置源码位于 kernels。download/scripts 来自 short-download-skill，auto_clip、clipper、phasezero 和 workbench 来自 Multi-Auto-Clip。保留原生任务存储、模型调用、选片和发布逻辑。worker.py 以子进程方式对接两个剪辑引擎。src/local.cjs 负责计划、凭据隔离、任务队列和本地回执。下载台账存放在用户数据目录下的 download，工作文件在 local-jobs。

源码开发使用 Node 22+、Electron 45.8.3。已准备好 .build/runtime 时用 npm start 启动。也可直接使用成品包运行。执行 node --test tests/*.test.cjs 和 node --test kernels/download/tests/offline.mjs 进行离线测试。tools/check_native.py 用内置解释器执行，工作目录设为 resources/runtime，PYTHONPATH 指向 resources/app/kernels，测试时清空 DASHSCOPE_API_KEY。tools/check_macos.py 在构建主机上核对 Mach-O 架构和依赖名。

制作发行包使用 Windows 构建主机、Python 3.11+、Pillow 和 tools/fetch.ps1 准备的 Electron 压缩包。tools/runtime_assets.py 按 tools/runtime-lock.json 下载校验平台依赖。tools/assemble.py 从构建机的 MAAC_HOST 和 SHORT_SKILL 复制本地解释器、依赖和模型到 .build/runtime，不读取原有用户历史或密钥。执行 python tools/package.py --fresh 重新生成基础包，后续只改应用代码可执行 python tools/package.py 复用基础包。产物和 SHA256SUMS.txt 在 dist。运行发行包不需要这些构建工具或源目录。
