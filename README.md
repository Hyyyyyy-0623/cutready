# 剪前 CutReady · 影视素材自动命名

**给一个本地视频素材文件夹地址，让素材在进剪辑前就变得可检索、可交接。** 脚本会抽取每个视频的代表帧，由视觉模型——或者能直接读图的 Agent——识别场景、主体、动作、景别、视角和运镜，再按统一的后期素材命名规则生成新文件名。

它不是一上来就覆盖文件名：先 **预演（plan）**，你核对 HTML/CSV 报告后，再 **执行（apply）**；每次执行都有可撤销日志，可一键 **恢复（undo）**。

![CutReady 完成后的素材表（截取画面、源/现文件名、景别、影调）](docs/assets/materials-table.png)

> 通过安装脚本或 Release 完整包可获得 Windows 版 FFmpeg/FFprobe，也可安装为 DeepSeek Harness 的 `cutready` skill。  
> 识别有两条路：**API 模式**（配置一个支持图像输入的模型接口及 API Key）或 **读图代理模式**（不配置 API，由能调用 `read_image` 的 Agent 逐张看联系表）。

## 从 GitHub 获取

```powershell
git clone git@github.com:Hyyyyy-0623/cutready.git
cd cutready
python scripts/install_ffmpeg.py
.\cutready.cmd doctor
```

GitHub 仓库保存源码、文档和测试，不保存 100 MB+ 的 FFmpeg 可执行文件。`scripts/install_ffmpeg.py` 会从 Gyan.dev 下载 Windows essentials 构建并放入 `bin/`；macOS/Linux 请用系统包管理器安装 `ffmpeg` 和 `ffprobe`。完整 Windows 压缩包在 [Releases](https://github.com/Hyyyyy-0623/cutready/releases) 中。

## 1. 三分钟开始

在工具包目录 `cutready` 打开 PowerShell。**API 模式**：

```powershell
# 1) 检查本机环境；缺少模型配置时会明确列出
.\cutready.cmd doctor

# 2) 配置 DeepSeek 官方视觉模型（API Key 只放环境变量，不要放进命令或文件）
$env:CUTREADY_AI_BASE_URL = "https://api.deepseek.com"
$env:CUTREADY_AI_MODEL = "deepseek-flash"
$env:DEEPSEEK_API_KEY = "你的密钥"

# 3) 先生成命名预演，不改任何视频
.\cutready.cmd plan "D:\素材\项目A"

# 4) 浏览器打开输出里的 review.html 核对
# 5) 确认后执行预演（只改状态为“可改名”的条目）
.\cutready.cmd apply "D:\素材\项目A\.cutready\plans\<run_id>\plan.json"

# 6) 打开同一目录下的 materials.html 查看完成后的素材表
# 需要时一键撤销最近一次改名
.\cutready.cmd undo "D:\素材\项目A"
```

只想先试 3 个素材、把命名前缀改成项目代号：

```powershell
.\cutready.cmd plan "D:\素材\项目A" --project PROMO --limit 3
```

需要持久配置时，把 [config.example.json](config.example.json) 复制到 `%USERPROFILE%\.cutready\config.json`，填入接口地址和模型名。`api_key_env` 是保存密钥的环境变量名，建议仍由系统环境变量提供密钥，不要直接写入配置文件。

更完整的接口配置见 [docs/SETUP.md](docs/SETUP.md)。

只想看最短上手版：见 [使用说明.md](使用说明.md)。

### 不配置 API：读图代理模式

当调用本工具的 Agent 具备图像读取能力时（DeepSeek Harness 的编码 Agent 通常具备），脚本只负责抽帧和排版，Agent 逐张读联系表并写出分析结果，不需要 API Key：

```powershell
# 1) 只生成联系表 + manifest.json（不调用模型、不改视频）
.\cutready.cmd sheets "D:\素材\项目A"

# 2) Agent 按 manifest 的 media_key 逐张读图，写出 analyses.json
# 3) 用预写分析生成同样的命名预演
.\cutready.cmd plan "D:\素材\项目A" --analysis-file "D:\分析\analyses.json"
```

`analyses.json` 的结构：

```json
{
  "schema_version": 1,
  "model": "agent-vision",
  "analyses": {
    "<manifest里的 media_key>": {
      "scene": "咖啡馆", "subject": "女子", "action": "推门",
      "shot_size": "中景", "angle": "平视", "movement": "固定",
      "tone": "暖黄明亮",
      "confidence": 0.86, "notes": "画面说明", "tags": ["暖光"], "multi_shot": false
    }
  }
}
```

`media_key` 由素材大小、修改时间和联系表内容计算，能用它准确对应回素材。读图代理模式同样进入 `plan → review → apply → undo` 流程，并遵循同样的置信度阈值、冲突检查和回滚。完整字段枚举见 [docs/SETUP.md](docs/SETUP.md)。

## 2. 默认会得到什么名字

默认模板：

```text
{project}_{date}_{scene}-{subject}-{action}_{shot}-{angle}-{movement}_{seq}
```

示例：

```text
SPRING_20260418_咖啡馆-女子-推门_中景-平视-手持_0001.mp4
SPRING_20260418_地铁站台-列车-进站_全景-平视-固定_0002.mp4
```

命名逻辑：

- `_` 分隔固定字段，`-` 连接同一组内的语义信息，字段顺序不会随素材变化。
- 同一批素材按顺序分配四位零填充序号 `0001`、`0002`…；默认按相对路径自然排序，也可以用 `--sort modified` / `created`。
- 扩展名大小写和原文件保持一致；视频不转码、不修改内容，也不改变所在目录。
- 日期 `YYYYMMDD` 默认只采用视频内嵌的 `creation_time`。取不到就不写日期，不拿“今天”冒充拍摄日；可用 `--date-mode created|modified|none` 调整。
- 项目前缀默认使用素材文件夹名，可用 `--project` 指定。
- 景别、视角、运镜使用受控词表；模型不确定时会落到“无法判断”。

为什么不是 `SC03_SH02_TK01_CAMA`？因为“第几场、第几镜、第几条、哪台机位”属于场记/摄影报告信息，单看画面无法可靠得出。本工具把可观测内容写成检索字段，序号只代表本工具分配的顺序；它不伪造不存在于素材中的制作信息。真实影视项目的元数据规则和本方案的对应关系见 [docs/NAMING.md](docs/NAMING.md)。

### 可用模板字段

| 字段 | 含义 |
|---|---|
| `{project}` | 项目前缀 |
| `{date}` | 日期（可能为空，空字段会自动省略） |
| `{scene}` | 场景/地点 |
| `{subject}` | 主要人物、物体或群体 |
| `{action}` | 可见动作或状态 |
| `{tone}` | 影调（如暖黄明亮、冷灰低饱和、低照度暗调；默认模板不使用） |
| `{shot}` | 景别 |
| `{angle}` | 视角/机位 |
| `{movement}` | 运镜 |
| `{seq}` | 四位顺序号 |
| `{original_stem}` | 原文件名（不含扩展名） |
| `{camera}` | 文件内嵌的相机型号（没有则为空） |
| `{width}` / `{height}` / `{fps}` / `{duration}` | 技术参数 |

短模板示例：

```powershell
.\cutready.cmd plan "D:\素材\项目A" --template "{project}_{date}_{scene}-{subject}-{action}_{seq}"
```

`{seq}` 强烈建议保留，否则内容相近的素材很容易发生同名冲突。模板只能生成文件名，不允许生成路径分隔符或移动目录。

## 3. 安全设计

1. **默认只预演**：`plan` 只读取素材、写缓存和报告，不改任何视频文件名。
2. **逐项预检**：`apply` 只在以下条件全部成立时开始：状态为 `ready`、源文件自预演后未变化、目标不存在、没有重名、目标仍在原目录、路径合法且长度安全。任一条不满足，整批不改。
3. **同目录两阶段改名 + 失败回滚**：避免半途中断留下的混乱；每一步都更新撤销日志。
4. **一键撤销**：`undo` 依据日志恢复到原名。若原路径被新文件占用、文件丢失或出现歧义，它拒绝乱搬，并指出具体问题。
5. **低置信度不自动改**：低于阈值（默认 0.6）进入“待确认”；多镜头/场景突变只标记提醒，不擅自拆分视频。
6. **不覆盖、不删除、不移动目录、不转码**。缓存、报告、日志都放在 `<素材目录>\.cutready`。
7. **已处理文件不重复改**：成功执行后会记入历史；再次 `plan` 同一目录只看新增素材，序号接着历史最大值递增。撤销会撤销对应历史，所以撤销后可以重新规划。
8. **密钥不落盘**：报告、计划、缓存、日志只记录接口地址和模型名，不记录 API Key。

### 报告状态

| 状态 | 含义 |
|---|---|
| `ready` | 可执行改名 |
| `review` | 待确认：置信度不足，或现有文件名已等于生成名 |
| `conflict` | 目标冲突、命名非法或超长，不执行 |
| `error` | 单个素材抽帧/分析失败，不执行 |
| `already_managed` | 已由本工具命名，自动跳过 |

`apply` 只处理 `ready`。低置信度项目经人工确认确实合适后，可在 `plan.json` 中把对应条目的 `"status": "review"` 改为 `"status": "ready"`，再执行；冲突项应先解决根因，不要只改状态。

## 4. 费用、隐私与限制

- API 模式下，每个未命中缓存的视频会向配置的模型接口发送 **1 张联系表**（默认 9 帧，拼成一张 JPEG），通常只产生一次视觉模型调用。用量取决于服务商定价；重跑会优先使用本地分析缓存。读图代理模式不调用该接口，但联系表会进入调用 Agent 的模型上下文，仍应按素材敏感级别选择环境。
- 联系表会经网络发送给所选服务商，可能包含敏感画面。处理未公开素材前请确认服务商的数据条款；需要离线时切换到本机 OpenAI 兼容视觉模型（`localhost`/`127.0.0.1` 允许不设 Key）。
- 模型识别可能出现错误，尤其是运镜、景别和模糊主体。默认置信度是模型自评，不是经过校准的统计概率；请以预演报告为准。
- 只处理视频文件，不处理图片、音频或代理文件的自动配对。支持常见封装：`.mp4 .mov .m4v .mkv .avi .mts .m2ts .mxf .webm .wmv .flv .mpg .mpeg .ts .3gp`。
- 单个文件包含多个独立镜头时仍按一个文件命名，并标记 `multi_shot` 供人工判断；工具不会自动剪辑或拆分。
- 只使用标准 OpenAI 兼容 Chat Completions 的 `image_url`（Base64 data URL）格式。服务商的“兼容”若只支持文本而不支持图像，不能使用；不支持的服务商需要适配 `ai.py`。

## 5. 目录与开发

```text
cutready/
├─ SKILL.md                 # DeepSeek Harness / Agent 使用说明
├─ cutready.cmd / cutready.sh   # Windows / Unix 启动器
├─ cutready/                    # 纯 Python 标准库实现
├─ 使用说明.md                  # 一页快速上手
├─ config.example.json
├─ docs/NAMING.md           # 命名规则与调研依据
├─ docs/SETUP.md            # 模型接口配置和故障排查
├─ tests/                   # 单元测试 + 端到端测试
└─ bin/                     # 随包 FFmpeg/FFprobe 及许可证说明
```

只要求 Python 3.10+；无第三方 Python 依赖。自带 FFmpeg 来自 Gyan.dev 的 release essentials 构建，详见 [bin/FFMPEG_BUILD_INFO.md](bin/FFMPEG_BUILD_INFO.md)。

运行测试（当前机器用 Harness 自带 Python 示例）：

```powershell
& "$env:USERPROFILE\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe" -m unittest discover -s tests -v
```

## 6. 完成后的素材表（自动生成）

`apply` 成功改名后，会在 `plan.json` 所在目录自动生成一份适合直接浏览的素材表：

- **`materials.html`**：简洁的 UI 表格，浏览器打开即可，不需要 WPS 或其他表格软件。
- **`materials.csv`**：与界面同数据的 CSV；原有的 `review.csv` 继续保留，文件名对照关系不变。
- **`thumbs/*.jpg`**：每个素材从联系表裁出的代表帧，用作表格缩略图；点击可打开完整联系表。

表格逐行显示：**截取画面、源文件名、现文件名、景别、影调**。状态以标签标出（已改名 / 待确认），支持搜索和“全部 / 已改名 / 待确认”筛选；窄屏自动切换为纵向卡片。景别和影调是两个独立列。

**直接打开文件**：在 HTML 表格中点击源文件名或现文件名会在当前标签页打开对应的本地视频，已改名的源文件名会自动指向现文件（原名已不存在）。页面顶部的 **“打开素材文件夹”** 按钮会在当前标签页打开本地素材目录索引。点击截取画面也会在当前标签页打开完整联系表；用浏览器“后退”即可返回素材表。若使用无痕或受限浏览器拦截本地 `file://` 链接，请改用普通本地 Chrome / Edge 窗口打开素材表。

**CSV 也可点击**：`materials.csv` 的 `source_filename`、`current_filename` 两列使用 `=HYPERLINK("file:///…","文件名")` 公式，用 Excel / WPS 打开时点击单元格里的文件名即可打开文件。为兼容脚本和其他表格工具，CSV 同时保留 `source_filename_plain`、`current_filename_plain`、`source_url`、`current_url`、`preview_url` 纯文本列。原有 `review.csv` 仍是不含公式的纯文件名对照表。

如果已执行过计划、后来补了影调或修改了分析，可以只重做素材表，不会再次动文件：

```powershell
.\cutready.cmd materials "D:\素材\项目A\.cutready\plans\<run_id>\plan.json"
.\cutready.cmd materials "...\plan.json" --analysis-file "...\analyses-camera01-v4-tone.json"
```

`影调` 是独立于场景、主体、动作、景别的新语义字段，AI 分析会直接返回，例如“暖黄明亮”“冷灰低饱和”“低照度暗调”“自然平实”；历史分析没有该字段时表格显示“—”，可用 `--analysis-file` 填入，不会阻塞改名或 `apply`。

## 7. 调研依据

- [Frame.io — File Naming](https://workflow.frame.io/guide/file-naming)：拍摄日、项目、场景、来源摄影机、镜号、条号、格式等是影视素材命名的常见维度；大小写、分隔符和字段顺序应始终一致。
- [Frame.io — Speed Up Your Workflow with Good File Naming Conventions](https://blog.frame.io/2018/10/22/file-naming-conventions/)：文件名应服务于检索、排序、协作和重链接，而不仅是“看起来整齐”。
- [RedShark News — Top tips for workflow management on Adobe Premiere Pro](https://www.redsharknews.com/top-tips-for-workflow-management-on-adobe-premiere-pro)：用 `ProjectName_Scene_Day_CameraA_Clip1` 这类一致结构表达项目、场景、日期、机位和片段，代理/版本应有可辨识标记。
- [Blender Studio — File Naming](https://studio.blender.org/tools/pipeline/file-and-naming-conventions/file-types)：使用一致的字段和分隔符、版本/任务等固定位置、小写和保序编号，避免空格。

这些来源支持的是“固定字段 + 统一分隔 + 可排序/可检索 + 保留版本信息”的原则。本工具把无法从画面验证的场/镜/条编号替换为可观察的语义字段，并且不声称生成的名称等同于场记单。
