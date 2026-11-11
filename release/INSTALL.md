# Windows 安装与日常启停

本说明对应 2026-11-11 默认分支的待验收候选源码。Gemini-4-Carbon 及此前 Claude-Fable-5.2 更新需取得当前分支源码；rc.6 及更早 Release 压缩包保持原快照，未包含这两次更新。当前源码的模型能力和卡片交互见 [README](README.md)。同机升级须保留原数据、配置及扩展身份，不重新初始化。

当前可供新用户配置的是常规 Chrome 入口。需要 Windows x64、CPython 3.12 x64、已安装的 Chrome 132 或更高版本，以及可人工登录的 Poe 账号。现场使用 Chrome 153；其他版本的网页契约仍由实际检查决定。安装使用普通 Windows 用户权限。将源码解压到固定本地目录，后续不要移动已注册的项目目录。

## 1. 创建环境

在解压后的源码根目录打开 PowerShell：

```powershell
py -3.12 -m venv .venv
.\scripts\install-feishu-sdk.ps1
```

SDK 脚本使用锁定的官方 PyPI wheel 和依赖校验；其他平台需另行验证依赖。日常运行不需要 Node、Codex 或旧 `bootstrap.ps1` 的完整开发回归。若 PowerShell 组织策略阻止脚本，请按组织规定处理，不全局关闭策略。

## 2. 配置飞书应用

在[飞书开发者后台](https://open.feishu.cn/app)创建或使用企业自建应用，启用机器人能力。接收事件选择长连接，订阅 `im.message.receive_v1` 和卡片回调 `card.action.trigger`。消息读取需要 `im:message.p2p_msg:readonly` 或已有等效权限，回复需要 `im:message:send_as_bot`，文件资源需要相关资源读取权限；图片或视频原文件上传另需 `im:resource`。按控制台要求发布应用，并设置实际使用成员的可用范围。

准备自己的 App ID、企业 `tenant_key` 和 App Secret。企业标识必须来自该应用所属企业的实际信息，不能把用户 ID、聊天 ID 或示例值当作企业标识。不要把 Secret 放进命令参数、截图、聊天或源码。

## 3. 安装常规扩展

在自己已登录 Poe 的 Chrome Profile 中打开 `chrome://extensions/`，开启开发者模式，选择“加载已解压的扩展程序”，加载**源码根目录的 `extension` 文件夹**。记录 Chrome 显示的扩展 ID。解压后的附加扩展 zip 只用于检查同一组件，不要另建重复实例。操作位置参见 [Chrome 官方安装说明](https://developer.chrome.com/docs/extensions/get-started/tutorial/hello-world#load-unpacked)。

打开 Poe，在扩展弹窗点击“首次允许访问 Poe”，核对权限仅覆盖 `https://poe.com/*`。普通安装包只提供日常服务启用、停用和状态入口；历史调试工作流保留在源码及测试中，不随生产扩展包安装。在同一 Profile 人工完成登录，关闭 Poe 的跨话题 Memory/个性化记忆；该设置不构成共享账号的隐私隔离。

以下三个值全部替换为自己的真实值，再执行：

```powershell
$bridgeExtensionId = 'Chrome显示的32位扩展ID'
$bridgeAppId = '自己的AppID'
$bridgeTenantKey = '自己的企业tenant_key'
.\scripts\register-native-host.ps1 -ExtensionId $bridgeExtensionId -Browser Chrome
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_entry configure --app-id $bridgeAppId --tenant-key $bridgeTenantKey --extension-id $bridgeExtensionId
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_entry initialize
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_entry migrate
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_entry save-secret
```

Native 注册只绑定当前 Windows 用户及该扩展 ID。如已存在注册，先核对原项目，不覆盖另一实例。`initialize` 仅在数据库不存在时创建空库；已有库会明确拒绝，不重置数据。`migrate` 随后备份并建立日常服务结构。`save-secret` 在本机隐藏输入，使用当前用户 DPAPI 加密保存。已有配置不要重复运行 `configure`、`initialize` 或配对命令。

### 可选：启用 Sunburst 图片生成

`config/models.example.json` 默认启用七个文字模型；Sunburst 2.6、Omni 1.2 和 Seedance 默认关闭。加载顺序为自己的 `.local/models.json` 优先，否则读取此示例目录；升级不会覆盖已有本地目录。已有用户须合并当前模型的参数契约、隐藏字段及退役状态，保留其他本地配置，不能只改模型名或覆盖运行数据库。历史冻结话题和任务保持原配置。

首次启用 Sunburst 前，在配置和日常迁移完成、网关停止且执行器空闲时，依次执行：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_entry migrate-images
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_entry migrate-image-browser
if (-not (Test-Path -LiteralPath '.\.local\models.json')) {
    Copy-Item -LiteralPath '.\config\models.example.json' -Destination '.\.local\models.json'
}
```

两步分别备份并建立图片结果/本题交付结构和浏览器图片读取结构，已完成的迁移不会重置数据。随后编辑自己的 `.local/models.json`，把 `GPT-Image-2.6-Sunburst` 条目的 `enabled` 改为 `true`，旧2.5保持禁用；首次建议保留默认正方形 `1024x1024`、质量 `low`、复杂度 `low`。管理员须有图片生成费用安排和上述文件权限，软件不购买或充值。若仅使用文字，可保留关闭并跳过这两步。

接着按下一节正常启动。新话题卡片选择 Sunburst，默认回传链接；需要原文件时在开始前选择“本次回传原图”，该选择只作用于本题。已生成的结果可在原话题用 `发送原图 <已收到的完整原图链接>` 取原文件，使用图片结果消息中的完整资源链接，不使用飞书“复制消息链接”。开始或提交后不要重复点击。

### 可选：启用视频及 Seedance 草稿

在服务停止且执行器空闲时，为视频执行备份迁移；使用 Seedance 草稿还需第二条命令：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_entry migrate-video
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_entry migrate-seedance-drafts
```

随后在自己的模型目录启用所需的 `Gemini-Omni-1.2-Flash` / `Seedance-2.5-EL`，保留旧模型的禁用状态和历史记录。Carbon 更新需从示例目录合并 `Gemini-4-Carbon` 的 `gemini-carbon-v1` 条目，并将 Argon 的 `enabled` 设为 `false`。此前 Fable 更新需合并 `Claude-Fable-5.2` 的 `claude-fable-52-v1` 条目，并将5.1的 `enabled` 设为 `false`；保留其他模型的本地配置及全部历史绑定。这两项模型替换本身不需要数据库迁移。须同步当前服务与扩展，确认实际 `daily-models-20261111-v1` 模型能力及 `daily-carbon-20261111-v1` worker；文件复制不等于已经加载。生成和完成草稿会消耗共享账号点数，确认前请核对配置与准确 Draft ID。非草稿模式不显示草稿交互，切换后点击“更新配置卡”。

## 4. 首次启动

后台运行依赖当前用户的 Windows 计划任务。完成前述应用、扩展和秘密配置后，先注册一次；`Profile` 填实际 Chrome Profile 目录名（例如 `Default` 或 `Profile 1`），不是显示昵称。已有专用无头实例沿用原登记，不能用这条常规安装命令覆盖它。

```powershell
.\scripts\start-daily.ps1 -Mode InstallAutostart -Profile 'Default'
.\scripts\start-daily.ps1 -Mode AutostartStatus
.\scripts\start-daily.ps1 -Mode Background
.\scripts\start-daily.ps1 -Mode Status
```

任务使用当前用户、最低权限和单实例，包含登录触发及每分钟存活检查，不保存 Windows 密码；由它持有后台进程的生命周期。每分钟检查不会取消明确的 Stop/Disable，也不会无限重启。安装登记及实际父进程链已核对，真正 Windows 登录触发仍待验收。

在 Poe 页面打开扩展，点击一次“启用日常服务”。状态应显示网关和飞书已连接、扩展已连接；每题还会核对实际登录及页面。`START_PENDING` 代表仍在初始化，先查看状态，不连续启动。现场冷启动曾需要约三至四分钟。`DAILY_STARTUP_OBSERVATION_UNAVAILABLE` 表示状态文件暂时无法读取，不代表启动没有发生；也应先用 Status 核对，不能直接再次启动。

用飞书机器人主聊天建立一条新话题，发送最小问题，核对答案确实回到原话题。真实付费、登录或验证提示应由账号拥有者按实际情况处理。收到暂停/未知提交时不要重复发送。

## 5. 日常启停与后台任务管理

```powershell
.\scripts\start-daily.ps1 -Mode Status
# 空闲时正常停止，保存暂停状态
.\scripts\start-daily.ps1 -Mode Stop
# 明确恢复
.\scripts\start-daily.ps1 -Mode Background
```

常规模式的执行页在独立最小化窗口中，不应混入工作标签或删除正在使用的 Poe 话题。删除 Poe 原对话后，对应飞书旧话题不会自动绑定替代对话。

首次启动前已完成后台任务注册，日常无需重复安装。查看或停用：

```powershell
.\scripts\start-daily.ps1 -Mode AutostartStatus
# 停用后台任务；这会保留暂停状态
.\scripts\start-daily.ps1 -Mode DisableAutostart
```

任务要求当前 Windows 用户已登录。整台 owner 电脑或服务离线时，机器人不能实时发送离线通知。普通 Stop 使用 Background 显式恢复；DisableAutostart 会阻止 Background，需管理员按原模式核对并重新启用登记。不要通过收到普通消息解除停止。

## 专用无头模式与升级边界

无头 1.0.26 已在一个完成首次配置的专用 Profile 中实测。公开快照不带该机器的 key、扩展 ID、Native 注册、登录资料、探测证明或数据库。历史 `bridge.daily_headless_setup stage/revise/activate` 是已有实例的受控迁移工具，依赖旧安装和真实检查记录；**不适用于全新解压目录**。本版没有通用无头首次安装向导。

源码快照与 Chrome 组件版本分开：常规仍为1.0.24、专用仍为1.0.26，不能仅凭版本号判断后台新代码已经生效。已有实例升级前，在网关在线且执行器空闲时，通过既有 `bridge.daily_headless_setup quiesce` 请求正常退出，确认专用进程为0及正常退出后，再 Stop、备份原库和配置，保留未知提交与原媒体。仅替换经核对的组件，保留本地扩展身份、路径和所属 Profile；本版同时包含后台、客户端及静态依赖变更，不能只复制某个页面文件。本版在停止后的备份/组件更新完成后，需运行 `bridge.daily_entry migrate` 为旧日常库安装三个热点索引；该入口先备份且保留原数据。输入下载和输出上传后端必须随新网关重新加载，再按下文resume/Background恢复及核对扩展。新双方协商后Native状态报告 `transfer_chunk_bytes=65536`，旧组件仍16KiB。图片链路要求实际 `daily-image-browser-v3`，准备失败恢复和结果关闭还分别要求 `daily-prebind-cleanup-v1`、`daily-result-close-v1`。磁盘复制不代替真实连接确认。

### 已有专用实例首次加载维护能力

旧 worker 尚无新维护能力时不能自行调用新协议。使用该实例原有的设置快捷方式打开同一个专用配置，准确重载它自己的扩展，等待约10秒后正常关闭整个专用窗口。不要改用个人 Chrome 中的另一份扩展或新 Profile。核对进程为0、正常退出后，在原项目根目录登记一次恢复请求：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_headless_setup resume
# 网关已停止时再启动一次；网关仍在线则无需重复 Background
.\scripts\start-daily.ps1 -Mode Background
.\scripts\start-daily.ps1 -Mode Status
```

resume 只登记原配置和原实例对应的请求，由在线且未暂停的网关核对后启动 Chrome；命令本身不创建后台浏览器。记录恢复请求后再执行 Stop/Disable 会取消未消费请求。必须取得新的同实例 Native 连接、Poe READY，以及 `daily-extension-maintenance-v1` / `daily-parameters-20261106-v1`，才算新能力生效；版本号和用户口头确认不能替代实际检查。

### 用户已正常关窗但仍保留旧READY记录

网关停止并已暂停、原专用实例及子进程均退出、Profile确认为Normal、执行器空闲且没有未决维护时，可显式登记受限恢复：

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m bridge.daily_headless_setup recover-closed
# 仅在上一条成功登记后恢复
.\scripts\start-daily.ps1 -Mode Background
.\scripts\start-daily.ps1 -Mode Status
```

此入口备份数据库，保留旧Native/浏览器记录，由新网关核对并只消费一次意图；不修改Profile字段、不清除未知提交，不替代登录失效或在途任务恢复。正常quiesce后的恢复仍用resume。任何错误先定位，不连续重启。

### 后续同版本组件的自动重载

当前 Python Host 与扩展须同步更新。旧 worker 尚不会清理问答后遗留的执行窗口；从 rc.4 升级时先按上面的正常退出、停止、备份、后端及扩展更新流程恢复空白实例，再核对新 build。不能先进入维护 hold 后停止网关，也不能把磁盘复制当作实际加载。

只适用于已加载上述能力、空闲且所有浏览器窗口均可确认归属的专用实例。维护不允许任意脚本、URL、Profile 或扩展 ID；改 manifest/权限仍走原显式升级流程。先备份，再准备维护；`prepare` 返回本次唯一 request_id，新收件仍由服务持久保存、浏览器暂不领取。仅在准备成功后替换已审查的组件，并使用对应的实际构建标记：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_extension_maintenance prepare
$bridgeMaintenanceRequest = '本次prepare返回的request_id'
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_extension_maintenance finish --request-id $bridgeMaintenanceRequest --expect-build daily-parameters-20261106-v1 --wait-seconds 60
.\.venv\Scripts\python.exe -X utf8 -m bridge.daily_extension_maintenance status
```

`finish` 仅按同一请求发出一次重载许可，随后观察实际 update、新 worker/build、同实例 Native 和 Poe READY，实时核对后完成维护并恢复领取。已有 ARMED/RELOAD_REQUESTED 不再次发许可；等待超时报告阶段并保留 hold，可针对同一 request/build 继续观察。历史 COMPLETE 回执的 `live_rechecked=false` 不表示本次重新验收。后续组件改版必须更新实际 build 标记。

新增清理只允许已核实归属、单一标签、同一文档及空草稿/附件的自有执行窗口；关闭回执不明时仅观察，不再次关闭。update 证明限同次扩展加载，不跨浏览器退出继承。若原 worker 能证明根本未进入 `runtime.reload()`，记录 NOT_CALLED 并保留原意图及 hold，只能显式取消；已经调用或证据未知不能变成“未调用”。

如本次完成后还需正常退出，在首次 `finish` 增加 `--quiesce`，确认退出/0进程/正常状态后按前节 resume；不要再执行另一种完成方式。原分步 `reload/status/complete` 接口保留。`status` 只查看持久记录，历史 VERIFIED 不代表当前在线。跨网关或原浏览器已退出且缺少更新证明时仍保留暂停核对，没有自动核销未知记录的通用流程。部分自动重载尝试曾在调用前中止；出现该情况须按实际维护记录安全取消，再走原专用窗口的手动重载，不能反复发许可。维护期间真实新文字/附件及部分故障恢复仍待实机验证。

已有图片实例也按上述 `migrate-images`→`migrate-image-browser` 顺序检查兼容结构，再合并自己的模型目录，正常恢复服务。不能整目录覆盖 `.local`，不能用源码 zip 重置运行数据或将原未知任务重新排队。新用户先使用常规入口，专用模式的完整引导及真实重登恢复留待后续版本。

## 回退

先按原模式空闲停止并确认专用浏览器正常退出，再恢复与目标源码匹配的已保存组件、数据库备份和本地配置。新旧数据库与源码必须成套核对；不直接删除新增表、清空任务或用旧发行包覆盖 `.local`。回退前保留当前数据，避免丢失升级后新任务；存在未知提交/回执时先处理原绑定核对，不能借回退重发。旧标签和下载包仅作来源参考，不包含自己的运行数据。
