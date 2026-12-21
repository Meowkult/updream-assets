# Updream Assets

**用 Codex 检索素材，用 Windows 同步中心管理个人资产库。** 这个非官方项目包含一个可独立演示的 Skill、一套桌面同步中心和可离线检索的本地资产库页面。你可以检查素材被哪些节点引用、按内容去重，并在硬盘与 Updream 官网「素材管理 → 资产」之间同步原文件。

[下载 v0.2.0 完整版](https://github.com/Meowkult/updream-assets/releases/download/v0.2.0/updream-assets-v0.2.0.zip) · [版本记录](CHANGELOG.md) · [Skill 操作指引](SKILL.md) · [MIT 许可](LICENSE)

> **首次使用默认只刷新索引。** 「原文件双向同步」和「允许从本机资产库网页编辑」均默认关闭。启动同步中心会读取已登录账号的项目、画布和个人目录，并在本机保存索引与预览。先用专门的素材目录试用，再决定是否开启原文件传输。

| 想做的事 | 需要的环境 | 入口 |
| --- | --- | --- |
| 用虚构素材练习查询 | Python 3.13，标准库即可 | `--demo` |
| 查询单个项目的素材或画布引用 | Python 3.13 和已配置的 Updream CLI | `--from-cli` |
| 检索本机索引、预览改名、按目录双向同步 | Windows、Python 3.13、Tk、Pillow、Updream CLI、FFmpeg | `Start.cmd` 或 `$updream-assets` |

## 1. 一分钟离线试用

下载并完整解压 ZIP，在含 `SKILL.md` 的目录中打开 PowerShell。

```powershell
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
python -I -B .\scripts\assets.py --demo search '日落'
python -I -B .\scripts\assets.py --demo show 101
```

第一条会找到虚构的「日落海岸.png」，第二条显示它被「示例短片」的「开场参考」节点引用。输出包含 `"demo":true`。演示不会联网、打开真实资产库或执行修改。

## 2. 安装 Skill 和同步中心

### 安装到 Codex

首次安装时，把**包含 `SKILL.md` 的整层目录**放到用户目录的 `.codex\skills\updream-assets`。也可以在解压目录中执行下列命令。已有安装会停止，请先看下方的升级步骤。

```powershell
$dest = Join-Path $HOME '.codex\skills\updream-assets'
if (Test-Path -LiteralPath $dest) { throw '已有安装，请先看升级步骤。' }
New-Item -ItemType Directory -Path $dest -ErrorAction Stop | Out-Null
foreach ($entry in @('SKILL.md','README.md','CHANGELOG.md','LICENSE','requirements.txt','Start.cmd','agents','scripts','sync_app','tests')) {
    Copy-Item -LiteralPath $entry -Destination $dest -Recurse -ErrorAction Stop
}
Set-Location -LiteralPath $dest
```

重新打开 Codex，在新会话中试试下一句。只需要桌面同步中心时，可以直接在解压目录启动，不必安装到 Codex。

```text
使用 $updream-assets 做离线演示，找出“日落”素材及其画布引用，不要读取我的真实资产库。
```

### 第一次打开同步中心

1. 准备 Python 3.13 和 Tk，并按照 Updream CLI 的说明在本机完成登录。确保 `updream.exe`、`ffmpeg.exe` 来自可信来源。程序可从 PATH 查找，也能在首次启动时选择文件。
2. 在程序目录运行 `python -I -m pip install -r .\requirements.txt`。依赖中仅包含 Pillow。确保使用与启动器相同的 Python 3.13 环境。
3. 双击 `Start.cmd`。选择一个只放可同步素材的文件夹，核对路径和工具位置后确认。程序会核对 CLI 账号，再打开桌面窗口和本地网页。等待首轮索引刷新完成。
4. 点击 **传输详情 → 只读预览下次同步**。可以搜索文件名、目录和处理结果。核对整批操作后，再勾选 **原文件双向同步**，确认范围并点 **立即同步**。
5. 默认启动时检查一次，之后每 30 分钟检查。可选 15、30、60 分钟或仅启动时。最小化继续运行，关闭窗口停止。取消勾选后只刷新索引，手动保存的云端改名和移动仍会生效。

首次初始化也可以使用命令行。`init` 创建空索引并验证 CLI 登录。`sync` 刷新素材和项目索引，不上传原文件。`check` 在这里是桌面组件的离线自检。

```powershell
$library = Read-Host '专用素材目录的绝对路径'
$cli = Read-Host 'updream.exe 的绝对路径'
$ff = Read-Host 'ffmpeg.exe 的绝对路径'
python -I -B .\scripts\center.py init --library $library --cli $cli --ffmpeg $ff
python -I -B .\scripts\assets.py sync
python -I -B .\scripts\center.py check
python -I -B .\scripts\center.py run
```

### 从 v0.1.0 升级

关闭同步中心，先备份现有程序和个人数据，浏览器标注请单独导出。解压新版到新目录进行试用。旧版纯查询命令可以继续使用。要在 Codex 完成升级，请将旧程序目录移到技能目录之外备份，再按上面的步骤安装完整包。

- v0.1.0 未分发个人数据库。新版也无需复制别人的索引。首次使用自带同步中心时，重新选择自己的素材目录并预览配对结果。不要同时运行两套程序同步同一目录。
- 已有外部同步中心时，`UPDREAM_ASSETS_HOME` 可以指向可信的程序根目录，其下应有 `sync_app`。该变量只为 Skill 选择程序代码。旧程序若没有原文件模块，仍可使用原有查询功能。要使用随包提供的同步中心，请在启动 Codex 的环境中取消此变量。
- 新版的个人数据默认保存在 `%LOCALAPPDATA%\UpdreamAssets`，与安装目录分开。可在首次启动前将 `UPDREAM_ASSETS_DATA` 指向其他空的本机绝对目录。要在桌面端和 Codex 中共享同一份数据，请确保二者继承相同的设置。每个账号使用独立数据目录和素材根目录。

## 3. 在 Codex 里怎么说

下面每条都可以单独使用。

```text
使用 $updream-assets 查找“日落”，列出官网目录、本地来源和被哪些画布节点引用。只查本地快照。
```

```text
使用 $updream-assets 预览双向同步，按上传、下载、改名、冲突和超限分组，先不提交。
```

```text
使用 $updream-assets 重新核对完整预览。若没有冲突，执行这一次全库双向同步并验证结果，保持自动同步设置不变。
```

```text
使用 $updream-assets 查看原文件传输详情，列出重复文件、只留本地的素材和未确认的提交，不重试上传。
```

```text
使用 $updream-assets 将我选中的个人全局素材移到“示例图库/风景”，保留扩展名，先给我看修改前后的位置。
```

## 4. 双向同步会怎样处理素材

| 操作或状态 | 处理方式 |
| --- | --- |
| 本地新增 `示例图库\风景\日落.png` | 保留相对目录，上传到官网「示例图库 / 风景」，缺少时创建目录。根目录文件归入「待整理」 |
| 官网个人全局库新增 | 使用官方 CLI 下载到本地素材根目录中的 `Updream云端`，按官网目录保存。再次上传时会去掉这一层前缀 |
| 两端已有相同内容 | 用 SHA-256 和云端文件身份配对。保留现有记录及额外副本，不重复传相同的本地内容 |
| 已配对文件改名或移动 | 在下一轮跟进另一端。优先识别原文件的身份，单纯复制后删除原件可能需要复核 |
| 单端内容更新 | 另存新版本，尽可能保留可取回的旧版本。双方同时变更、目标被占用或身份不明时暂停该项 |
| 单端删除 | 保留另一端并标为待核对，不自动传播删除 |
| 超限或格式不支持 | 跳过原件上传并显示原因，不切分、不转码 |
| 只改浏览器收藏、别名、备注 | 仅保存在当前浏览器，可手动导出和恢复 |
| 项目素材、节点、提示词、连线 | 只用于索引和检索，不修改画布，不启动生成 |

上传检查按单份图片 20 MiB、音频 100 MiB、视频 500 MiB 执行。支持 PNG、JPEG、WebP、GIF、MP4、MOV、WebM、M4V、MP3、WAV、AAC、M4A、FLAC、OGG，仍受平台的实际限制与审核约束。目录最多五层，空目录不单独镜像。隐藏、系统或链接路径不参与自动传输。上传后回读比对内容，官方下载版可能带有平台标识，字节数可以与存储版本不同。

**请留意剪辑工程引用的磁盘路径。** 官网改名、分类调整可能导致配对的本地原件改名或移动。正式批量处理前，先备份素材和引用这些文件的工程。

## 5. PowerShell 常用命令

在程序目录运行。脚本以 UTF-8 输出 JSON。下列检查不会提交变更。`status` 和 `file-status` 使用本地记录，`check`、`mirror` 和 `reconcile` 需要联网核对。

```powershell
$tool = Join-Path (Get-Location) 'scripts\assets.py'
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
python -I -B $tool status
python -I -B $tool file-status --details --limit 30
python -I -B $tool check
python -I -B $tool mirror --limit 100
python -I -B $tool reconcile
```

| 需要修改时才执行 | 作用 |
| --- | --- |
| `sync` | 更新本地索引、缩略图和 HTML，云端只读 |
| `mirror --apply 本轮预览码` | 执行本轮完整双向同步并刷新索引。即使自动传输关闭，也会执行这一次 |
| `sync-mode two-way` 或 `sync-mode metadata` | 开启或暂停桌面中心的自动原文件传输，设置本身不立即传输 |
| `reconcile --apply 本轮预览码` | 只修复已核实的本机传输记录，未决项继续保留，不直接重放上传 |
| `edit`、`batch`、`undo` | 默认预览。核对后在原命令后追加 `--apply` 和相应预览码执行 |

`mirror` 返回 `plan`、`actions`、`items` 以及 `conflicts`、`skipped` 和 `duplicates`。用 `--limit 100 --offset 100` 继续翻页，逐组检查 `more`。**分页只控制显示，预览码对应整批。** 只想同步其中几项时不要提交整批。两端内容已变化或返回 `PLAN_CHANGED` 时重新预览。执行后检查 `complete`、`files.last.counts`、`issues`、`pending`，再用 `mirror` 和 `check` 复核。

### 预览单个文件的改名和移动

```powershell
python -I -B $tool folders
python -I -B $tool search '日落' --scope global
$fileId = Read-Host '目标全局文件 ID'
$newName = Read-Host '新文件名，保留扩展名'
$folder = Read-Host '已存在的云端文件夹完整路径'
python -I -B $tool edit $fileId --name $newName --folder $folder
$json = ConvertTo-Json -InputObject @(@{id=$fileId; name=$newName; folder=$folder}) -Compress
$json | python -I -B $tool batch
```

同一张检索卡片可能包含多条来源。选择准确的个人全局文件编号。手动保存会立即更新官网，已配对的本地文件将在原文件同步时跟进。批量提交逐条生效，失败时此前的操作可能已经完成。`undo` 仅支持最近一次仍匹配的单文件改名或移动，无法撤销原文件传输。

## 6. 只用 CLI 读取指定项目

在本机配置 Updream CLI 后，选择自己有权限的项目。下列示例适配 CLI 0.2.0 的 JSON 输出，`--from-cli` 只接收管道输入。

```powershell
$tool = Join-Path (Get-Location) 'scripts\assets.py'
$projectId = Read-Host '要查询的项目 ID'
updream --project $projectId asset list --limit 100 --offset 0 | python -I -B $tool --from-cli search '日落'
updream canvas inspect $projectId --full | python -I -B $tool --from-cli search '日落'
$nodeId = Read-Host '画布查询结果里的节点 ID'
updream canvas inspect $projectId --full | python -I -B $tool --from-cli show $nodeId
```

每次处理一页素材或一份画布，输入上限 32 MiB。`cli.partial` 为真时继续调整上游 CLI 的 `--offset`。画布中的 `inputs` 和 `usedBy` 分别表示引用来源和使用去向。素材列表本身没有连线信息。`--full` 可能包含提示词、历史和临时链接，脚本不会原样保存响应或展示链接。仅在需要时使用 `--in-text` 或 `--prompts`。

## 7. 隐私、备份和排查

- 程序沿用本机 Updream CLI 配置或 `UPDREAM_API_KEY`。不要向聊天、Issue、仓库或日志粘贴密钥。个人目录、改名和上传使用 Updream 的网页资产接口。平台接口、权限或审核规则变化时，相关操作可能需要更新。
- 开启传输后，所选目录中符合条件的原文件及其文件名会发给 Updream 和平台指定的存储服务。视频按平台流程提交预检首帧和封面。对象存储请求不附带 Updream API 密钥。预览和去重也可能读取平台媒体，消耗流量。
- 本机数据目录含 `settings.json`、`创作资产库.html`、`sync_app/catalog.sqlite3`、`sync_app/file-sync.json` 等私有文件。它们可能包含本地路径、云端标识、素材缩略图和提示词。请在关闭同步中心后备份整个数据目录，另行备份媒体原件。缺失配对表时先核对两端，不要直接重建后批量提交。
- 网页编辑是可选功能。启用时会在 `127.0.0.1` 的临时端口接收带会话凭据的本机编辑请求。关闭窗口后连接失效。不要转发端口或分享 `live.js`。
- `UNCONFIGURED` 表示需要先初始化。`WRONG_OWNER` 表示 CLI 账号与当前索引不符。`UNSAFE_ROOT` 表示素材目录或配对信息不符。请恢复原设置，或为另一套资料新建独立数据目录。
- 同步中断时先查看「传输详情」或 `file-status --details`，再运行 `reconcile` 核对平台是否已登记。确认结果前不要重复上传。只读预览不会改变自动同步设置，若需要避免定时写入，请先取消勾选原文件同步。

## 测试与许可

只运行便携模式测试可用 `python -I -B tests/test_portable.py`。在已安装依赖的 Windows 环境运行 `python -I -B -m unittest discover -s tests` 验证初始化、路径隔离、重复文件、冲突和中断恢复。测试使用临时目录和虚构账号，不需要真实 Updream 数据。

代码和文档使用 [MIT 许可证](LICENSE)。Updream 平台、CLI、FFmpeg、Python 及第三方软件和素材遵循各自的许可与服务规则。
