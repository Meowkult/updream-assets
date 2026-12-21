# updream-assets

一个在 Codex 中管理 Updream 素材的非官方 Skill。用中文找素材、追溯画布引用，或借助本机同步中心预览改名和分类调整。无需打开网页操作素材。

| 你现在有的环境 | 可以做什么 | 需要联网吗 |
| --- | --- | --- |
| Python 3.13 | 用虚构的素材和项目体验查询 | 不需要 |
| Python 和已配置的 Updream CLI | 查询自己的项目素材和画布引用 | CLI 读取项目时需要 |
| 另有兼容的本机同步中心 | 检索本地快照、查重、同步，预览或提交云端改名、移动与撤销 | 核对云端、同步和提交时需要 |

此仓库只分发 Skill、测试及说明，未附带同步中心、真实素材、账号配置或数据库。前两种用法仅使用 Python 标准库。

## 1. 在一分钟内试用

下载仓库 ZIP 并解压，或克隆到本地。在含 `SKILL.md` 的目录中打开 PowerShell，运行以下命令。

```powershell
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
python -I -B .\scripts\assets.py --demo search '日落'
python -I -B .\scripts\assets.py --demo show 101
```

第一条会找到一张虚构的「日落海岸.png」。第二条显示它在「示例短片」里被「开场参考」节点引用。结果包含 `"demo":true`。演示不会加载本机资产库、联网或提交修改。也可尝试 `--demo folders` 和 `--demo projects`。

## 2. 安装到 Codex

已有可用的本机版本时，可以直接跳到「在 Codex 里怎么说」。下列命令仅用于新安装。它会在用户的 Codex 技能目录下创建 `updream-assets`，发现同名目录时停止，以免覆盖本机配置。

```powershell
$dest = Join-Path $HOME '.codex\skills\updream-assets'
if (Test-Path -LiteralPath $dest) { throw '发现已有安装，请保留原目录。' }
New-Item -ItemType Directory -Path $dest -ErrorAction Stop | Out-Null
foreach ($file in @('SKILL.md','README.md','LICENSE','agents\openai.yaml','scripts\assets.py')) {
    $target = Join-Path $dest $file
    New-Item -ItemType Directory -Path (Split-Path $target -Parent) -Force | Out-Null
    Copy-Item -LiteralPath $file -Destination $target -ErrorAction Stop
}
```

重新打开 Codex，在新会话里输入下面这句话。

```text
使用 $updream-assets 跑离线演示，查找“日落”，告诉我它被哪个画布节点引用。不要读取我的真实资产库。
```

## 3. 只用 Updream CLI 查询真实项目

先在本机按 CLI 的说明完成配置。请勿在聊天里粘贴密钥。在 Codex 里可以说下面这句话。

```text
使用 $updream-assets 的 --from-cli 模式，在我指定的项目中找“日落”，列出画布里的引用关系。允许读取完整画布，不展示提示词或生成历史，不修改任何文件。
```

也可在 PowerShell 手动运行。先通过 `updream project list` 确认自己的项目 ID。以下命令使用 Updream CLI 0.2.0 的 JSON 输出，每条管道只处理一个项目的一页素材或一份画布。

```powershell
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$tool = Join-Path $HOME '.codex\skills\updream-assets\scripts\assets.py'
$projectId = Read-Host '要查询的项目 ID'
updream --project $projectId asset list --limit 100 --offset 0 | python -I -B $tool --from-cli search '日落'
updream canvas inspect $projectId --full | python -I -B $tool --from-cli search '日落'
$nodeId = Read-Host '要核对的节点 ID 或上一步返回的 node- 开头编号'
updream canvas inspect $projectId --full | python -I -B $tool --from-cli show $nodeId
```

- 上游 CLI 会向 Updream 请求数据。`--full` 可能返回提示词、临时链接和生成历史。原始 JSON 通过管道传给脚本，脚本不保存原始响应、不展示素材链接或历史，也不调用同步中心。只有显式指定 `--in-text` 或 `--prompts` 才会使用节点当前的提示词。返回的文件名和节点名仍可能含私密信息。
- `cli.partial` 为真表示目前只读到部分素材。增加上游 `--offset` 继续查询，直到覆盖 `cli.reported_total`。`more` 仅表示当前输入里还有匹配项，使用脚本的 `--offset` 翻页。单次输入上限为 32 MiB。
- 画布结果中 `inputs` 是当前节点引用的来源，`usedBy` 是引用当前节点的目标。只统计标记为引用的连线。素材列表本身没有画布连线，不能据此判定素材未被引用。管道模式不支持全局目录、查重、写入或跨项目关联。

## 4. 接入现有同步中心

使用 Windows、Python 3.13、Pillow 和已配置的 Updream CLI。兼容的同步中心应有 `sync_app` 目录，包含 `engine.py`、`storage.py`、`cloud_api.py`、`render.py`、`library.html`、`catalog.sqlite3` 及其依赖。存储模块需要支持只读访问和 `single_writer` 写入锁。同步中心的程序会在本机执行，务必使用可信的安装目录。

在 PowerShell 输入包含 `sync_app` 的**上一级目录**，不要选择素材文件夹。下列设置只作用于当前终端及其子进程。

```powershell
$env:UPDREAM_ASSETS_HOME = Read-Host '同步中心所在目录的绝对路径'
$tool = Join-Path $HOME '.codex\skills\updream-assets\scripts\assets.py'
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
python -I -B $tool status
```

看到 `"ok":true` 后，检查 `snapshot`、`last_complete` 和 `warnings`。如果 Codex 已经打开，它不会自动继承另一个终端的新变量。可从已设置变量的终端启动 Codex，或在本机 Codex 会话中指定可信目录，让它在调用脚本时设置同名变量。不要把路径、密钥或登录配置写进仓库。

## 5. 在 Codex 里怎么说

每次复制一句。示例中的文件和目录均为虚构，真实操作请使用自己库中的目标。

| 需求 | 可以直接发送给 Codex 的话 |
| --- | --- |
| 看本地状态 | 使用 `$updream-assets` 检查最近一次完整同步时间、索引数量和警告。不要联网。 |
| 找素材和引用 | 使用 `$updream-assets` 查找日落海岸，列出所有来源、云端目录和直接引用的画布节点。只读。 |
| 查重 | 使用 `$updream-assets` 列出个人云端库里同一内容的多份文件，保留各自编号和位置，不删除。 |
| 比对差异 | 使用 `$updream-assets` 只读核对云端和本地快照的差异，不刷新本地索引。 |
| 刷新索引 | 使用 `$updream-assets` 同步一次本地索引，报告新增项目、变化和警告，保持云端只读。 |
| 先看整理方案 | 使用 `$updream-assets` 预览把“日落海岸.png”改成“海岸晚霞.png”并移到已有的“示例图库/风景”。同名时先列出候选，暂不提交。 |
| 确认后执行 | 使用 `$updream-assets` 只提交我刚确认的那一项预览，核对写入结果。若版本变化就停止。 |
| 撤销 | 使用 `$updream-assets` 查看上一次成功写入的文件，先预览撤销范围，等我确认。 |

## 6. 同步中心的命令与写入边界

| 命令 | 影响 |
| --- | --- |
| `status`、`folders`、`projects`、`history`、`search`、`show` | 离线读取本地快照。`show --prompts` 还会返回提示词和草稿。 |
| `preview ID` | 把已有缩略图复制到系统临时目录。 |
| `check [文件ID]` | 联网读取个人云端库，对比快照，不更新索引。 |
| `sync` | 读取云端并刷新本地索引、缩略图和页面。 |
| `edit`、`batch`、`undo` | 默认只生成本地预览，`writes` 为零。仅追加匹配的 `--apply PLAN` 才会尝试写入云端。 |

先运行 `python -I -B $tool folders` 和 `python -I -B $tool search --scope global '日落'`。核对 `global_files` 中每份文件的目录和编号，不能用合并卡片 ID 或节点 ID 代替。以下是单项及批量**预览**的写法，二者任选其一。

```powershell
$fileId = Read-Host '目标全局文件 ID'
$newName = Read-Host '新文件名，保留扩展名'
$folder = Read-Host '已存在的云端文件夹完整路径'
python -I -B $tool edit $fileId --name $newName --folder $folder

$json = ConvertTo-Json -InputObject @(@{id=$fileId; name=$newName; folder=$folder}) -Compress
$json | python -I -B $tool batch
```

批量预览时可向数组添加更多对象。逐项检查 `changes`，确认后复用同一命令及输入，在末尾追加 `--apply` 和刚才返回的 `plan` 值。核对 `verified`、`writes`。遇到冲突或超时先用 `check` 核实，勿重复提交。

**撤销范围有限。** 批量任务逐项执行，失败时此前的改动可能已保存。`history` 可查看最近保存，`undo` 只预览最后一次仍匹配的单个文件，实际撤销也要提供对应的预览码。此 Skill 不自动监控硬盘目录，不上传原件，不删除文件，也不修改画布。

## 常见问题与隐私

- `LOCATION` 通常表示未配置可信的绝对路径、选错了目录层级，或本机缺少已初始化的同步中心。未部署时仍可运行 `--demo`。
- `VERSION` 或 `SETUP` 表示需核对同步中心版本、Python 环境和 Pillow。`PLAN_CHANGED` 表示参数或素材版本发生变化，需要重新预览。
- 查询结果可能含私人文件名、项目名、提示词和临时路径。分享诊断信息时仅保留命令名与错误代码。不要上传输出、截图、凭据、数据库、同步记录或缓存。仓库的 `.gitignore` 默认只允许跟踪指定发布文件，仍应在每次提交前检查差异。
- 更多检索参数、引用解释和操作规则见 [SKILL.md](SKILL.md)。脚本参数可用 `python -I -B $tool --help` 查看。

## 测试与许可

在仓库根目录执行 `python -I -B tests/test_portable.py` 即可运行离线测试。测试只用虚构数据，无需账号、CLI、Pillow 或同步中心。

本项目采用 [MIT 许可证](LICENSE)。许可仅覆盖本仓库的代码和文档。Updream 服务、CLI、用户素材与独立同步中心未包含在本仓库中。
