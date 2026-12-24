# LGTBot 对外 API

供其他插件或外部程序调用的 HTTP 接口：编译、重启与计划重启、@全体成员、外部消息。

- [通用约定](#通用约定)
  - [地址](#地址)
  - [认证](#认证)
  - [openid](#openid)
  - [请求与响应](#请求与响应)
- [编译](#编译)
  - [编译目标](#编译目标)
  - [中断编译](#中断编译)
  - [编译服务状态](#编译服务状态)
- [重启](#重启)
  - [立即重启](#立即重启)
  - [计划重启](#计划重启)
- [@全体成员](#全体成员)
  - [发送 @全体成员](#发送-全体成员)
  - [查询预约](#查询预约)
  - [取消预约](#取消预约)
- [外部消息](#外部消息)

| 接口                   | 方法与路径                                  | token     |
|----------------------|----------------------------------------|-----------|
| [编译目标](#编译目标)        | `POST /api/ext/lgtbot/build/compile`   | 自动化 token |
| [中断编译](#中断编译)        | `POST /api/ext/lgtbot/build/terminate` | 自动化 token |
| [编译服务状态](#编译服务状态)    | `GET /api/ext/lgtbot/build/status`     | 自动化 token |
| [立即重启](#立即重启)        | `POST /api/ext/lgtbot/restart`         | 自动化 token |
| [计划重启](#计划重启)        | `POST /api/ext/lgtbot/planned-restart` | 自动化 token |
| [发送 @全体成员](#发送-全体成员) | `POST /api/ext/lgtbot/at-all`          | 自动化 token |
| [查询预约](#查询预约)        | `GET /api/ext/lgtbot/at-all/list`      | 自动化 token |
| [取消预约](#取消预约)        | `POST /api/ext/lgtbot/at-all/cancel`   | 自动化 token |
| [外部消息](#外部消息)        | `POST /api/ext/lgtbot/message`         | 用户 token  |

---

## 通用约定

### 地址

接口与 Web 面板、QQ webhook 共用主框架的 HTTP 端口（主框架默认 5200）。完整地址为 `http://<服务器地址>:<端口>` 加上接口路径，如 `http://127.0.0.1:5200/api/ext/lgtbot/build/status`。主框架端口对外网开放时，这些接口同样可以从外网访问。

### 认证

接口不走面板登录，各自用 token 认证。共有两类 token，互不通用：

| token     | 适用接口                               | 获取与管理                                                                                             |
|-----------|------------------------------------|---------------------------------------------------------------------------------------------------|
| 自动化 token | [编译](#编译)、[重启](#重启)、[@全体成员](#全体成员) | 面板「引擎编译」→「复制 API Token」；存于 `data/build/api_token`，首次读取时随机生成，删除该文件后下次读取时重新生成                       |
| 用户 token  | [外部消息](#外部消息)                      | 面板「消息日志」→「API 管理」新建用户时随机生成，每枚只绑定一名玩家，调用时以该玩家的身份发送；重新生成或删除后旧 token 立即失效；存于 `data/message_api.json` |

请求头二选一，只认请求头，不接受 URL 参数：

```
Authorization: Bearer <token>
X-API-Token: <token>
```

token 缺失或错误时一律返回 401 `unauthorized`。两个 token 文件都不进数据备份。

### openid

接口里的 openid 都是 32 位字母或数字。仪表盘「机器人绑定」按统一 ID 绑定时，`group_openid` 填绑定机器人自己的群 openid 或统一 ID 都可以，返回的一律是统一 ID。

### 请求与响应

- 请求体为 JSON（建议带 `Content-Type: application/json`），没有请求体的接口可以省略
- 响应体一律为 JSON，成功时 `"success": true`
- 失败时一律为 `{"success": false, "error": "错误说明", "code": "错误码"}`，部分失败另带其他字段，见各接口的错误码表
- `message` / `error` 是响应说明文字，程序判断请以 `success`、HTTP 状态码、`code` 与其他字段为准

各接口通用的错误码：

| HTTP | `code`         | 说明                       |
|------|----------------|--------------------------|
| 400  | `bad_request`  | 请求体不是 JSON 对象，或参数缺失、格式无效 |
| 401  | `unauthorized` | token 缺失或错误              |

---

## 编译

本地编译服务，与面板「引擎编译」共用同一套编译进程：API 发起的编译可以在面板查看实时日志，面板正在编译时编译接口返回 409。编译与中断都记入操作审计（来源「API」）。引擎使用预编译包时本地编译服务不可用。

### 编译目标

`POST /api/ext/lgtbot/build/compile` · 自动化 token

编译单个目标，等编译结束后再响应，最长等待 600 秒。只开放单目标编译，完整编译不开放。

**请求体**

| 字段       | 类型     | 必填 | 说明                                                              |
|----------|--------|----|-----------------------------------------------------------------|
| `target` | string | 是  | 编译目标名，桥接层为 `LGTBot_ElainaBot`；仅限字母、数字、下划线与连字符，1～63 位，首字符为字母或下划线 |
| `new`    | bool   | 否  | 默认 `false`，增量编译；`true` 表示新增的目标（如新加入的游戏），先重新执行 CMake 配置再编译       |

**示例**

```bash
curl -X POST http://127.0.0.1:5200/api/ext/lgtbot/build/compile \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"target": "LGTBot_ElainaBot"}'
```

**成功响应**（200）

```json
{"success": true, "target": "LGTBot_ElainaBot", "message": "编译成功", "elapsed_sec": 96, "active_matches": 0}
```

| 字段               | 说明                                |
|------------------|-----------------------------------|
| `elapsed_sec`    | 编译用时（秒）                           |
| `active_matches` | 进行中的对局数；新的编译产物要等重启后才加载，有对局时重启会被拒绝 |

**错误码**

| HTTP | `code`            | 说明                                                                                                   |
|------|-------------------|------------------------------------------------------------------------------------------------------|
| 400  | `bad_request`     | 缺少 `target`，或目标名非法                                                                                   |
| 401  | `unauthorized`    | token 缺失或错误                                                                                          |
| 409  | `build_running`   | 已有编译在进行中                                                                                             |
| 409  | `no_build_dir`    | `build/` 目录不存在，需先在面板完成一次完整编译                                                                         |
| 500  | `start_failed`    | 编译启动失败                                                                                               |
| 500  | `build_failed`    | 编译失败（退出码非 0，或进程被中断），另带 `target`、`returncode`（被中断时为 `null`）、`elapsed_sec` 与 `log_tail`（编译日志末尾最多 40 行） |
| 503  | `prebuilt_mode`   | 引擎正在使用预编译包                                                                                           |
| 503  | `no_build_script` | `build.sh` 不存在                                                                                       |
| 504  | `build_timeout`   | 超过 600 秒仍未结束，另带 `target`；编译进程继续运行，可在面板查看日志或调用[中断编译](#中断编译)                                           |

### 中断编译

`POST /api/ext/lgtbot/build/terminate` · 自动化 token

强制中断当前编译，面板发起的编译同样会被中断。没有请求体。

**示例**

```bash
curl -X POST http://127.0.0.1:5200/api/ext/lgtbot/build/terminate \
  -H "Authorization: Bearer <token>"
```

**成功响应**（200）

```json
{"success": true, "message": "已终止编译进程 (PID 12345)"}
```

**错误码**

| HTTP | `code`             | 说明          |
|------|--------------------|-------------|
| 401  | `unauthorized`     | token 缺失或错误 |
| 409  | `not_building`     | 当前没有编译在进行   |
| 500  | `terminate_failed` | 中断失败        |

### 编译服务状态

`GET /api/ext/lgtbot/build/status` · 自动化 token

只读探测编译服务此刻是否可用，不触发任何操作，也不记审计。探测成功即返回 200，服务是否可用看 `available`；token 缺失或错误时返回 401 `unauthorized`。

**示例**

```bash
curl http://127.0.0.1:5200/api/ext/lgtbot/build/status \
  -H "Authorization: Bearer <token>"
```

**成功响应**（200）

```json
{
  "success": true,
  "available": false,
  "reason": "已有编译在进行中，请稍后重试或调用 terminate 中断",
  "compile_status": 409,
  "compile_code": "build_running",
  "building": true,
  "build": {
    "cmd_display": "增量编译目标 LGTBot_ElainaBot",
    "kind": "build",
    "started_iso": "2026-12-05T20:00:00",
    "finished": false,
    "returncode": null,
    "elapsed_sec": null
  },
  "mode": {"running": "local", "selected": "local", "prebuilt_installed": false, "pending_install": false},
  "active_matches": 0
}
```

| 字段               | 说明                                                                                                                                   |
|------------------|--------------------------------------------------------------------------------------------------------------------------------------|
| `available`      | 此刻能否发起编译                                                                                                                             |
| `reason`         | 不可用的原因，可用时为 `null`                                                                                                                   |
| `compile_status` | 此刻调用[编译目标](#编译目标)会得到的状态码：200 / 409 / 503                                                                                             |
| `compile_code`   | 此刻调用[编译目标](#编译目标)会得到的错误码，可用时为 `null`                                                                                                 |
| `building`       | 是否正在编译                                                                                                                               |
| `build`          | 最近一次编译任务：`cmd_display` 命令说明、`started_iso` 开始时间、`finished` 是否结束、`returncode` 退出码、`elapsed_sec` 用时；`kind` 为任务类型，面板删除构建目录这类即时操作为 `meta` |
| `mode`           | 构建来源：`running` 为本进程实际加载的、`selected` 为最新选择，取值 `local` / `prebuilt`；`prebuilt_installed` 预编译包是否已下载，`pending_install` 是否有待重启换入的新版本      |
| `active_matches` | 进行中的对局数                                                                                                                              |

---

## 重启

两个接口的操作都记入操作审计（来源「API」）；自动重启触发时另记一条（来源「自动」）。

### 立即重启

`POST /api/ext/lgtbot/restart` · 自动化 token

立即整进程重启 LGTBot，与面板「重启 LGTBot」按钮和 `/重启` 指令相同：有进行中的对局时拒绝。与手动重启一样不推送通知群；已建房、尚未开局的房间会收到重启提示（房间将被清空）。

**请求体**（可省略）

| 字段       | 类型     | 必填 | 说明                            |
|----------|--------|----|-------------------------------|
| `reason` | string | 否  | 更新内容，最多 200 字，附在发给等待中房间的重启提示里 |

**示例**

```bash
curl -X POST http://127.0.0.1:5200/api/ext/lgtbot/restart \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"reason": "新增游戏"}'
```

**成功响应**（200）

```json
{"success": true, "message": "🔁 LGTBot 正在重启...\n重新加载全部 C++ 引擎与游戏插件", "restarting_in_sec": 0.5}
```

响应送达约 0.5 秒后进程重启。

**错误码**

| HTTP | `code`           | 说明                               |
|------|------------------|----------------------------------|
| 401  | `unauthorized`   | token 缺失或错误                      |
| 409  | `active_matches` | 有进行中的对局，拒绝重启；另带 `active_matches` |

### 计划重启

`POST /api/ext/lgtbot/planned-restart` · 自动化 token

开启或关闭计划重启维护模式，即面板「计划重启」与 `计划重启` 指令的同一功能。面板与指令默认自动模式，本接口不传 `auto` 时为手动模式。

- 手动模式（`auto: false`）：禁止创建新游戏，进行中的对局不受影响，由管理员手动重启（面板、`/重启` 指令或[立即重启](#立即重启)）
- 自动模式（`auto: true`）：不限制创建新游戏；每 20 秒检查一次，全部对局结束并静默 30 秒后自动重启，静默期内出现新对局则顺延；开启时已经没有进行中的对局，则约 3 秒后重启

**请求体**

| 字段       | 类型     | 必填 | 说明                            |
|----------|--------|----|-------------------------------|
| `enable` | bool   | 是  | `true` 开启维护模式，`false` 关闭      |
| `auto`   | bool   | 否  | 默认 `false`（手动模式），`true` 为自动模式 |
| `reason` | string | 否  | 维护原因，最多 200 字，显示在玩家收到的维护提示里   |

`auto` 与 `reason` 只在开启时生效，关闭时一并清除。

**示例**

```bash
curl -X POST http://127.0.0.1:5200/api/ext/lgtbot/planned-restart \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"enable": true, "auto": true, "reason": "更新游戏"}'
```

**成功响应**（200）

```json
{
  "success": true,
  "enabled": true,
  "auto": true,
  "reason": "更新游戏",
  "active_matches": 2,
  "message": "🚧 计划重启已启用（自动模式）：不限制新游戏创建（剩余进行中对局 2 局）。\n📌 维护原因：更新游戏\n🤖 自动重启：在无人进行对局时自动执行重启。"
}
```

| 字段               | 说明         |
|------------------|------------|
| `enabled`        | 维护模式是否开启   |
| `auto`           | 是否为自动模式    |
| `reason`         | 维护原因，关闭时为空 |
| `active_matches` | 进行中的对局数    |

**错误码**

| HTTP | `code`         | 说明                               |
|------|----------------|----------------------------------|
| 400  | `bad_request`  | 请求体不是合法 JSON 对象，或缺少布尔参数 `enable` |
| 401  | `unauthorized` | token 缺失或错误                      |

---

## @全体成员

向群发送 @全体成员，可以立即发送或预约，预约可以查询与取消。

### 发送 @全体成员

`POST /api/ext/lgtbot/at-all` · 自动化 token

向一个群发送 @全体成员，带 `send_at` 时改为定时发送。

- 机器人须为该群管理员，且该群已开启主动消息权限
- 每群每天 1 次，计入该群的主动消息额度
- 预约当天就占掉次数：同一天的其他 @全体成员（包括预约时刻之前的立即发送）按次数用完拒绝
- 到点发送前再校验一次身份与权限；机器人不在线、错过发送时刻超过 10 分钟不补发
- 预约记入操作审计，可以通过[查询预约](#查询预约)与[取消预约](#取消预约)接口或面板「定时任务」查看与取消

**请求体**

| 字段             | 类型              | 必填 | 说明                                                                             |
|----------------|-----------------|----|--------------------------------------------------------------------------------|
| `group_openid` | string          | 是  | 群 openid，32 位字母或数字                                                             |
| `content`      | string          | 是  | 消息内容，跟在 @全体成员 后面发出                                                             |
| `send_at`      | number / string | 否  | 定时发送时间：Unix 秒，或 `YYYY-MM-DD HH:MM[:SS]`（也接受 ISO 8601 写法与时区后缀），最多提前 7 天；不传则立即发送 |
| `keyboard`     | object          | 否  | 消息按钮，QQ 官方的完整按钮 JSON，格式见下方「按钮」；不传则不带按钮                                         |

**示例**

```bash
curl -X POST http://127.0.0.1:5200/api/ext/lgtbot/at-all \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"group_openid": "<群 openid>", "content": "今晚 8 点开始比赛", "send_at": "2026-12-06 19:30"}'
```

**按钮**

`keyboard` 为 QQ 官方的完整按钮 JSON，原样随消息发出。最多 5 行，每行最多 5 个按钮：

```json
{
  "content": {
    "rows": [
      {
        "buttons": [
          {
            "id": "1",
            "render_data": {"label": "报名", "visited_label": "报名", "style": 1},
            "action": {"type": 2, "permission": {"type": 2}, "data": "/加入"}
          },
          {
            "id": "2",
            "render_data": {"label": "赛事说明", "visited_label": "赛事说明", "style": 0},
            "action": {"type": 0, "permission": {"type": 2}, "data": "https://example.com"}
          }
        ]
      }
    ]
  }
}
```

每个按钮的字段：

| 字段                          | 类型     | 必填 | 说明                                                        |
|-----------------------------|--------|----|-----------------------------------------------------------|
| `id`                        | string | 否  | 按钮 ID，数字字符串，同一条消息内不能重复                                    |
| `render_data.label`         | string | 是  | 按钮文字，官方限 10 字以内                                           |
| `render_data.visited_label` | string | 否  | 点击后的文字，不传则不变                                              |
| `render_data.style`         | number | 否  | 样式：`0` 灰色线框，`1` 蓝色线框，`3` 白底红字，`4` 蓝底白字                    |
| `action.type`               | number | 是  | 点击效果：`0` 打开链接，`1` 相当于点击者把 `data` 发给机器人，`2` 把 `data` 填入输入框 |
| `action.data`               | string | 是  | 链接地址或指令文字                                                 |
| `action.permission.type`    | number | 是  | 可点击的人：`0` 指定用户（另需 `specify_user_ids`），`1` 群主与管理员，`2` 所有人  |

`modal`、`group_id` 等其他字段可以照常使用，见 [QQ 官方文档](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_messages.post.html)。本接口只检查上表的必填字段、数量上限与 `id`，其他字段写错时由 QQ 拒绝整条消息（`send_failed`）。

**成功响应**（200）

立即发送：

```json
{"success": true, "message": "已发送 @全体成员", "group_openid": "<群 openid>", "used_today": 1, "daily_limit": 1}
```

定时发送：

```json
{"success": true, "scheduled": true, "message": "已预约 @全体成员", "group_openid": "<群 openid>", "task_id": "<预约 ID>", "send_at": "2026-12-06 19:30:00", "daily_limit": 1}
```

| 字段            | 说明               |
|---------------|------------------|
| `used_today`  | 该群当天已用的 @全体成员 次数 |
| `daily_limit` | 每群每天的次数上限        |
| `scheduled`   | 定时发送时为 `true`    |
| `task_id`     | 预约 ID            |
| `send_at`     | 预约的发送时间（服务器本地时间） |

**错误码**

| HTTP | `code`               | 说明                                                                 |
|------|----------------------|--------------------------------------------------------------------|
| 400  | `bad_request`        | 请求体不是 JSON 对象，或缺少 `group_openid` / `content`，或 `group_openid` 格式无效 |
| 400  | `bad_send_at`        | `send_at` 格式无效、已经过去，或超过最多提前的天数                                     |
| 400  | `bad_keyboard`       | `keyboard` 缺少必填字段、超过数量上限，或按钮 `id` 不是数字字符串、有重复；`error` 写明是哪个按钮的哪个字段 |
| 401  | `unauthorized`       | token 缺失或错误                                                        |
| 403  | `not_admin`          | 机器人不是该群管理员                                                         |
| 403  | `no_push_permission` | 该群未开启主动消息权限                                                        |
| 404  | `group_unknown`      | 按统一 ID 绑定时，机器人还没有该群的记录，群里有人发过消息后才能发送                               |
| 409  | `busy`               | 该群上一条 @全体成员 还在处理                                                   |
| 429  | `at_all_limit`       | 该群当天的 @全体成员 次数已用完（含已有的预约）                                          |
| 429  | `push_limit`         | 该群今日的主动消息已达上限（`active_push_daily_limit`）                           |
| 502  | `bot_state_failed`   | 查询机器人在该群的状态失败                                                      |
| 502  | `send_failed`        | 发送失败，或 QQ 拒绝了这条消息                                                  |
| 503  | `bot_unavailable`    | 没有可用的机器人                                                           |

### 查询预约

`GET /api/ext/lgtbot/at-all/list` · 自动化 token

查询待发送的预约与最近结束的预约，只读，不记审计。

**URL 参数**（可省略）

| 参数             | 必填 | 说明                          |
|----------------|----|-----------------------------|
| `group_openid` | 否  | 只查询该群的预约，32 位字母或数字；不传则查询全部群 |

**示例**

```bash
curl "http://127.0.0.1:5200/api/ext/lgtbot/at-all/list?group_openid=<群 openid>" \
  -H "Authorization: Bearer <token>"
```

**成功响应**（200）

```json
{
  "success": true,
  "reservations": [
    {
      "task_id": "<预约 ID>",
      "group_openid": "<群 openid>",
      "content": "今晚 8 点开始比赛",
      "send_at": "2026-12-06 19:30:00",
      "keyboard": null,
      "created_at": "2026-12-05 20:15:30"
    }
  ],
  "history": [
    {
      "task_id": "<预约 ID>",
      "group_openid": "<群 openid>",
      "content": "周末锦标赛开始报名",
      "send_at": "2026-12-05 12:00:00",
      "finished_at": "2026-12-05 12:00:18",
      "sent": true,
      "detail": "已发送（当日 1/1）"
    }
  ]
}
```

| 字段             | 说明                                 |
|----------------|------------------------------------|
| `reservations` | 待发送的预约，按发送时间从早到晚                   |
| `history`      | 最近结束的预约，从新到旧，全部群合计保留 20 条；已取消的不在其中 |
| `task_id`      | 预约 ID                              |
| `send_at`      | 预约的发送时间（服务器本地时间，下同）                |
| `keyboard`     | 预约时提供的按钮 JSON，没有按钮时为 `null`        |
| `created_at`   | 提交预约的时间                            |
| `finished_at`  | 实际结束的时间                            |
| `sent`         | 是否发送成功                             |
| `detail`       | 结果说明，没有发送成功时为原因                    |

**错误码**

| HTTP | `code`         | 说明                  |
|------|----------------|---------------------|
| 400  | `bad_request`  | `group_openid` 格式无效 |
| 401  | `unauthorized` | token 缺失或错误         |

### 取消预约

`POST /api/ext/lgtbot/at-all/cancel` · 自动化 token

取消一条待发送的预约，该群当天的次数随之释放。取消记入操作审计。

**请求体**

| 字段        | 类型     | 必填 | 说明                                 |
|-----------|--------|----|------------------------------------|
| `task_id` | string | 是  | 预约 ID，预约成功时返回，也可以通过[查询预约](#查询预约)获取 |

**示例**

```bash
curl -X POST http://127.0.0.1:5200/api/ext/lgtbot/at-all/cancel \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"task_id": "<预约 ID>"}'
```

**成功响应**（200）

```json
{"success": true, "message": "已取消预约", "task_id": "<预约 ID>", "group_openid": "<群 openid>", "send_at": "2026-12-06 19:30:00"}
```

**错误码**

| HTTP | `code`         | 说明                          |
|------|----------------|-----------------------------|
| 400  | `bad_request`  | 请求体不是 JSON 对象，或缺少 `task_id` |
| 401  | `unauthorized` | token 缺失或错误                 |
| 404  | `not_found`    | 预约不存在，或已发出（含正在发送）、已取消       |

---

## 外部消息

`POST /api/ext/lgtbot/message` · 用户 token

以 token 绑定的玩家身份向机器人发私信或群消息，引擎当作该玩家在该群或私信里真实发送的消息处理。需在面板「消息日志」→「API 管理」中启用（默认开启）。

每枚用户 token 只绑定一名玩家，由管理员在「API 管理」新建用户时随机生成，调用方只能以绑定玩家的身份发送，不能冒用其他玩家。

**请求体**

| 字段             | 类型     | 必填 | 说明                           |
|----------------|--------|----|------------------------------|
| `group_openid` | string | 否  | 群 openid，32 位字母或数字；空或不传为私信   |
| `content`      | string | 是  | 消息内容，与玩家发给机器人的文字相同，最多 2000 字 |

**示例**

```bash
curl -X POST http://127.0.0.1:5200/api/ext/lgtbot/message \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"group_openid": "<群 openid>", "content": "/新游戏 五子棋"}'
```

**成功响应**（200）

```json
{"success": true, "message": "已转发给引擎", "scene": "group"}
```

`scene` 为 `group`（群消息）或 `private`（私信）。成功只表示消息已转给引擎，引擎的处理结果以回复为准。

**错误码**

| HTTP | `code`               | 说明                                          |
|------|----------------------|---------------------------------------------|
| 400  | `bad_request`        | 请求体不是 JSON 对象，或 `group_openid` 格式无效、内容为空或超长 |
| 400  | `not_engine_command` | 插件指令或已屏蔽的指令，引擎不处理                           |
| 401  | `unauthorized`       | token 缺失，或不属于任何用户                           |
| 403  | `disabled`           | 消息 API 已停用                                  |
| 409  | `maintenance`        | 计划重启（手动模式）维护中，暂停创建新游戏                       |
| 409  | `game_disabled`      | 该游戏已被管理员停用                                  |
| 409  | `random_paused`      | 停用游戏后引擎还没重启，暂停随机游戏                          |
| 500  | `dispatch_failed`    | 转发给引擎失败                                     |
| 503  | `engine_unavailable` | 引擎未运行                                       |

**说明**

- 外部消息没有真实消息 ID：引擎的回复走该会话已有的被动回复额度（60 分钟内的真实消息），没有时看主动消息权限，都没有则丢弃
- 插件自己回复的指令与已屏蔽的指令不转发；`/关于`、`%中断`，以及赞助功能关闭时的 `/赞助支持` 照常交给引擎
- 外部消息没有群身份：群主 / 群管理员代理 `%中断` 不生效；`%` 管理指令由引擎按绑定玩家判断权限，绑定超级管理员的 token 可以执行全部 `%` 管理指令
- 调用只记框架日志（`📨 [API消息]`）与消息日志（标「API」），不写操作审计；新建、删除用户与重新生成 token 记入操作审计
- 面板「消息日志」→「模拟发送」在面板里以任意玩家的身份发送：另需填写发送者 openid（32 位字母或数字），走面板登录，不受启用开关影响，每次发送记入操作审计，消息日志里标「模拟」
