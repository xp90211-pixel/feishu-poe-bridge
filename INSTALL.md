# Windows 安装与日常启停

当前可供新用户配置的是常规 Chrome 入口。需要 Windows x64、CPython 3.12 x64、已安装的 Chrome 132 或更高版本，以及可人工登录的 Poe 账号。现场使用 Chrome 153；其他版本的网页契约仍由实际检查决定。安装使用普通 Windows 用户权限。将源码解压到固定本地目录，后续不要移动已注册的项目目录。

## 1. 创建环境

在解压后的源码根目录打开 PowerShell：

```powershell
py -3.12 -m venv .venv
.\scripts\install-feishu-sdk.ps1
```

SDK 脚本使用锁定的官方 PyPI wheel 和依赖校验；其他平台需另行验证依赖。日常运行不需要 Node、Codex 或旧 `bootstrap.ps1` 的完整开发回归。若 PowerShell 组织策略阻止脚本，请按组织规定处理，不全局关闭策略。

## 2. 配置飞书应用

在[飞书开发者后台](https://open.feishu.cn/app)创建或使用企业自建应用，启用机器人能力。接收事件选择长连接，订阅 `im.message.receive_v1` 和卡片回调 `card.action.trigger`。消息读取需要 `im:message.p2p_msg:readonly` 或已有等效权限，回复需要 `im:message:send_as_bot`，文件资源需要相关资源读取权限；视频原文件上传另需 `im:resource`。按控制台要求发布应用，并设置实际使用成员的可用范围。

准备自己的 App ID、企业 `tenant_key` 和 App Secret。企业标识必须来自该应用所属企业的实际信息，不能把用户 ID、聊天 ID 或示例值当作企业标识。不要把 Secret 放进命令参数、截图、聊天或源码。

## 3. 安装常规扩展

在自己已登录 Poe 的 Chrome Profile 中打开 `chrome://extensions/`，开启开发者模式，选择“加载已解压的扩展程序”，加载**源码根目录的 `extension` 文件夹**。记录 Chrome 显示的扩展 ID。解压后的附加扩展 zip 只用于检查同一组件，不要另建重复实例。操作位置参见 [Chrome 官方安装说明](https://developer.chrome.com/docs/extensions/get-started/tutorial/hello-world#load-unpacked)。

打开 Poe，在扩展弹窗展开“本项目自动调试（首次配置）”，点击“允许自动连接 Poe（首次设置）”。核对权限仅覆盖 `https://poe.com/*`；无需启用旧自动调试消费者。在同一 Profile 人工完成登录，关闭 Poe 的跨话题 Memory/个性化记忆；该设置不构成共享账号的隐私隔离。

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

## 4. 首次启动

```powershell
.\scripts\start-daily.ps1 -Mode Background
.\scripts\start-daily.ps1 -Mode Status
```

在 Poe 页面打开扩展，点击一次“启用日常服务”。状态应显示网关和飞书已连接、扩展已连接；每题还会核对实际登录及页面。`START_PENDING` 代表仍在初始化，先查看状态，不连续启动。现场冷启动曾需要约三分钟。

用飞书机器人主聊天建立一条新话题，发送最小问题，核对答案确实回到原话题。真实付费、登录或验证提示应由账号拥有者按实际情况处理。收到暂停/未知提交时不要重复发送。

## 5. 日常启停与可选登录启动

```powershell
.\scripts\start-daily.ps1 -Mode Status
# 空闲时正常停止，保存暂停状态
.\scripts\start-daily.ps1 -Mode Stop
# 明确恢复
.\scripts\start-daily.ps1 -Mode Background
```

常规模式的执行页在独立最小化窗口中，不应混入工作标签或删除正在使用的 Poe 话题。删除 Poe 原对话后，对应飞书旧话题不会自动绑定替代对话。

确认一次普通问答后，可选择安装当前用户 Windows 登录任务。`Profile` 应填写实际 Chrome Profile 目录名（例如 `Default` 或 `Profile 1`），不是显示昵称：

```powershell
.\scripts\start-daily.ps1 -Mode InstallAutostart -Profile 'Default'
.\scripts\start-daily.ps1 -Mode AutostartStatus
# 停用登录任务
.\scripts\start-daily.ps1 -Mode DisableAutostart
```

该任务要求当前用户登录，不需要保存 Windows 密码。真实登录触发仍属于本候选的待验收项，不能把“任务已安装”视为重启验收通过。

## 专用无头模式与升级边界

无头 1.0.26 已在一个完成首次配置的专用 Profile 中实测。公开快照不带该机器的 key、扩展 ID、Native 注册、登录资料、探测证明或数据库。历史 `bridge.daily_headless_setup stage/revise/activate` 是已有实例的受控迁移工具，依赖旧安装和真实检查记录；**不适用于全新解压目录**。本版没有通用无头首次安装向导。

已有实例升级前先空闲停止、备份原库和配置，保留未知提交与原视频。仅替换经核对的组件，保留本地扩展身份、路径和所属 Profile；不能整目录覆盖 `.local`，不能用源码 zip 重置运行数据。新用户先使用常规入口，专用模式的完整引导及真实重登恢复留待后续版本。
