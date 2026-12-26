# Project Conventions for AI Assistants

> 本文件用于约束 Claude 等 AI 助手在本项目（`plugins/LGTBot_ElainaBot`）下的协作行为。
> 任何修改应优先遵守此处约定，与日常对话指令冲突时以本文件为准。

---

## 1. 修改边界

| 范围                                                     | 是否可改                       |
|--------------------------------------------------------|----------------------------|
| `plugins/LGTBot_ElainaBot/` 下所有 Python 文件              | ✅ 可改                       |
| `plugins/LGTBot_ElainaBot/LGTBot_ElainaBot.cc`         | ✅ 可改（这是本项目自己的桥接层）          |
| `plugins/LGTBot_ElainaBot/CMakeLists.txt` / `build.sh` | ✅ 可改                       |
| `plugins/LGTBot_ElainaBot/lgtbot/` （子模块）               | ❌ **不可改** —— 上游 C++ 引擎源码   |
| `core/` / `web/` / `main.py`（项目根）                      | ❌ **不可改** —— ElainaBot 主框架 |

如果用户的需求需要改主框架或 lgtbot 子模块，先**显式向用户说明**并征得同意。

---

## 2. Git 提交规范

### Commit Message

**标题英文，正文中文。**

```
<前缀>: <英文标题>

- <改动条目>
- <改动条目>

Co-Authored-By: <协作模型> <noreply@anthropic.com>
```

#### 标题
- **全英文**，冒号后**小写开头**（`move ...` / `add ...`，不要 `Move ...`），用祈使句说明这次改动做了什么
- 简短（≤60 字符），单行，不加句号
- **不写动作类前缀** `feat:` / `fix:` / `refactor:` / `chore:` 等约定式前缀；功能域前缀见下「功能域前缀规则」

#### 正文
- 用**中文**写，只说**改了什么、怎么改的**
- 可以逐条列点（`- ` 开头），也可以分成多个自然段；一条 / 一段只说一件事，顺带完成的次要改动（如 README / DETAILS / DEPLOY 同步）各占一条
- **每条、每段写成一行，不在句中换行**；内容多就拆成多条或多段，不要把一大段文字折成多行
- 以下内容一律不写：
  - **修改前的表现**：不出现「原先」「此前」「之前会」这类表述，也不描述旧的实现方式
  - **举例**：不放输入输出样例、前后对照、示意代码
  - **具体数据**：不写条数、字节数、行号、用户 ID 等实测数值

#### 结尾
保留 `Co-Authored-By` trailer，署名填本次实际使用的模型，不写死某个版本。

### 正文（body）使用规则

| 改动类型                            | 是否写正文                            |
|---------------------------------|----------------------------------|
| 单文件简单调整（修个 typo、调一行常量、调一个文案）    | **只写标题**，不要正文                    |
| 单文件改动但行为上有非平凡影响（修 bug、加配置项、加日志） | 视情况：行为变化能从 diff 一眼看懂就只写标题；否则补一两条 |
| 跨多文件、跨多模块、影响多种行为                | **必须写正文**：分点说明改了什么、怎么改的、有什么连带影响  |
| 复杂的设计取舍                         | 写清采用的做法和它依赖的约束（写约束本身，不复述修改前的表现）  |

✅ 简单改动只标题：
```
trim welcome menu text to focus on essentials
disable AddressSanitizer in build script
```

✅ 复杂改动有正文：
```
survive hot-reload with active games and improve quota logic

- @on_load 通过 C++ 扩展模块上的持久属性判断引擎是否仍在运行，有进行中的对局时跳过 LGTBot_ElainaBot.start()，复用现有引擎
- 需要跨重载共享的可变状态统一挂到同一个持久 dict
- 配额等待给每个等待者分配独立的 asyncio.Event

Co-Authored-By: <协作模型> <noreply@anthropic.com>
```

### 功能域前缀规则

**前缀 = 本次改动的主要功能域,与动了哪些文件无关。** 一个功能横跨多少文件都用
同一个前缀(如配置校验特性同时改了 pages/config.py / webui/main.py / config.js /
README,前缀仍是 `config`)。功能域名字常与 `mod/` 模块名重合(quota / backup /
uploader…),但判定依据始终是"这次改的是什么功能",不是"动了哪个文件"。

| 改动主要功能                                       | 前缀                            | 示例                                                            |
|----------------------------------------------|-------------------------------|---------------------------------------------------------------|
| CI / 测试基建（workflows、`tests/`）                | `ci`                          | `ci: add real-bridge smoke test to cmake ci`                  |
| 配置体系（字段 / 校验 / 热重载）                          | `config`                      | `config: validate config.yaml and lgtbot.json before saving`  |
| 消息派发 / 指令处理行为                                | `dispatcher`                  | `dispatcher: stop exclusive commands leaking into catch-alls` |
| 引擎回调 / 发送链路                                  | `callbacks`                   | `callbacks: simplify refresh tip for full access group`       |
| Web 面板界面与交互                                  | `webui`                       | `webui: lock tabs nav to horizontal-only scrolling on mobile` |
| 其他清晰功能域（配额 / 备份 / 图床 / 启动加载 …）               | `quota` / `backup` / `boot` … | `quota: fix race in shared Event causing dead wait`           |
| 构建脚本 / 编译选项（`build.sh` / `CMakeLists.txt`）   | `build`                       | `build: default glog off, flip flag to --glog`                |
| 顶层文档单独改动（README / DETAILS / DEPLOY / CLAUDE） | `doc`                         | `doc: trim key features table to the essentials`              |
| 跨功能域的大型新特性（以特性本身命名最清楚）/ 版本 bump              | **无前缀**                       | `add owner planned-restart mode blocking only new games`      |

**关键约束 ①：前缀是功能域短词,不带路径、不带 .py。** 功能域比文件路径稳定
（文件会重构搬家,功能不会）;同一功能的后续演进沿用同一前缀,便于
`git log --grep '^config:'` 按功能追溯。

**关键约束 ②：README / DETAILS / DEPLOY 同步不改变前缀。** 它们是 §4 同步规则强制要求的
副作用,前缀跟功能走。仅当特性大到没有单一主导功能域时才用"无前缀 + 特性描述"。

✅ 好：
```
ci: add real-bridge smoke test to cmake ci
config: match blocked_commands slash strictly
doc: trim key features table to the essentials
add owner planned-restart mode blocking only new games
```

❌ 差：
```
fix: Preload shared libs                       # 动作前缀 + 大写
page_config: validate config.yaml              # 文件名当前缀(应按功能用 config)
mod/quota: fix race                            # 不要带路径
修复 lgtbot.json 位置                            # 中文
```

### Commit 范围

- **永远不要**把 `lgtbot/` 子模块的工作区改动纳入 commit。`git status` 出现 `m lgtbot`（小写 m）时是**正常**的——子模块仅工作区脏，gitlink 未变，本来就不应该跟随父仓库一起提交。
- 用 `git add <具体文件>` 显式暂存，**禁用** `git add .` 或 `git add -A`，避免误把 `lgtbot/` 或 `data/` 临时文件混进 commit。
- amend 已 push 的 commit 之前先确认是否需要 `-f` push。

### 版本号

版本号在 `main.py` 的 `__plugin_meta__['version']`，格式 `主.大.小`（如 `2.12.10`）。

- **小版本**：提交涉及桥接层主逻辑时，除非用户明确说不动版本号，**把小版本 +1**（`2.12.10` → `2.12.11`），和改动放在同一个 commit 里，不单独提交；有正文时最后一条写 `- 更新版本至 v2.12.11`（只写标题的提交不为它单独加正文）
- **主逻辑**：插件运行时加载或执行的代码 —— `main.py`、`mod/`（含面板模板）、`LGTBot_ElainaBot.cc`，以及本地编译入口 `build.sh` / `CMakeLists.txt`；一个提交里只要有一处主逻辑改动就照常 +1
- **不动版本号**：不进入插件运行与本地编译的改动 —— CI 工作流（`.github/`）、CI 专用脚本（`tools/`）、测试（`tests/`）、文档（README / DETAILS / DEPLOY / CLAUDE.md 等）与注释；修正提交（amend）也不再重复 +1
- **大版本**：用户要求时才升（`2.12.x` → `2.13.0`，小版本归零），**单独一个 commit**，只改版本号，标题 `bump version to 2.13.0`；同时按下方格式写 release 文本
- **不打 tag**：tag 一律由用户手动添加

### 大版本 release 文本

升大版本时重读上一个大版本 tag 以来的 git 历史（如 `git log v2.12.0..HEAD`），整理成 release 文本，**放在代码块里**给用户。

风格：

- 只写**用户能看到的变更**（玩家、部署者、面板使用者能感知的指令 / 配置 / 面板 / 行为变化）；实现方式、模块与函数名、重构、测试、CI 一律不写，纯内部改动整条省略
- 固定三段，顺序为 新功能 / 优化 / 修复，某段没有内容就整段省略
- 每条一行：加粗短标题 + 全角冒号「：」+ 一两句说明；涉及的指令、配置项用反引号写出，新配置带上默认值
- 修复条目的标题写用户遇到的**问题现象**，说明补充问题细节或修好后的表现
- 同一功能在多个 commit 里反复调整的，合并成一条，只写最终效果

格式样例（节选自 v2.12.0）：

```markdown
## 新功能
- **粘贴的 @ 也能唤起机器人：** 全量群里复制粘贴出来的「@机器人名称」是一段纯文本，现在开头的「@机器人名称」也会被识别为 @ 机器人。新增配置 `text_at_as_mention`（默认开启），关闭后只认真实 @
- **仪表盘显示等待中的房间：** 「进行中的对局」标题栏新增开关，展开后列出已建房、尚未开局的房间（默认收起）

## 优化
- **计划重启默认自动：** 面板弹窗与 `计划重启 [原因]` 指令默认走自动模式，不拦新游戏，对局全部结束后自动重启；`计划重启 手动 [原因]` 才拦新游戏并由管理员手动重启（API 行为不变）
- **更新后刷新控制台：** 更新桥接层成功后，按钮就地变成「刷新控制台」，点一下即载入新版面板

## 修复
- **文案编辑器保存失败：** 重要更新 / 更新公告 / 紧急公告 / 疑难解答 / 赞助鸣谢五个窗口保存时提示「不支持的配置文件类型」
- **主动推送权限要重启才生效：** 群主授权后无需重启即可生效
```

---

## 3. 代码风格

### 入口文件 `main.py`

保持精简，**只负责四件事**：
1. 声明 `__plugin_meta__`
2. 在 module top-level 捕获 `_ctx_mod.ctx` → `state.plugin_ctx`
3. 顺序触发 `mod/` 子模块加载（`boot` 必须最先）
4. 实现 `@on_load` / `@on_unload` 生命周期

入口文件超过 ~150 行就该考虑把逻辑下沉到 `mod/`。

| 模块 / 子包       | 职责                                                                                                                                                                                  |
|---------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `state`       | 共享可变全局状态容器（`pending_buttons` / `event_loop` / `started` 等）                                                                                                                          |
| `boot`        | C++ 扩展加载（顺序敏感：`chdir` + `RTLD_GLOBAL` + `ctypes.CDLL` 预加载）                                                                                                                          |
| `config`      | `data/config.yaml` 读写                                                                                                                                                               |
| `identity`    | 各机器人的 ID 映射记录 + 绑定统一 ID 时的转换。插件内部一律用内部 ID，凡是收事件、发消息、直接调主框架接口、查主框架的库、接收外部填写的 ID，都要经它换算（用法见模块 docstring）                                                                              |
| `helpers`     | 通用工具（sender / mention / target_key / 主动推送权限）                                                                                                                                        |
| `callbacks`   | C++ 引擎回调实现（`cb_*` 入口 + 异步发送）；模块路径被 `.cc` 崩溃恢复按名 import，不能挪                                                                                                                          |
| `dispatcher`  | `@handler` 注册（消息派发 + INTERACTION）                                                                                                                                                   |
| `game_switch` | 游戏开关（启动前拼出只含启用游戏的视图目录 + 开局拦截）                                                                                                                                                       |
| `messaging/`  | 发送链路：`quota`（被动消息引用配额）/ `buttons`（按钮模板）/ `suggestions`（私信自动建议）/ `uploader`（图床上传）/ `log_attribution`（类级 monkey-patch `MessageSender`，push 归类为「LGTBot 消息派发」+ 发送失败计数）/ `at_all`（@全体成员） |
| `users/`      | `userinfo`（主框架用户数据只读门面；昵称缓存 + 变化时写回）/ `nickname_review`（昵称审核）/ `titles`（玩家头衔）/ `titles_image`（头衔图片）/ `points`（玩家胜点）                                                                 |
| `stats/`      | `metrics`（运行指标 + lgtbot.db 统计查询）/ `stats_image`（统计卡片渲染）                                                                                                                             |
| `announce/`   | `notice`（更新公告分段）/ `urgent`（紧急公告）                                                                                                                                                    |
| `ops/`        | `audit`（操作审计）/ `backup`（数据备份）/ `prebuilt` + `_prebuilt_swap`（预编译包）/ `corefile`（游戏 core 文件解析）                                                                                        |
| `webui/`      | Web 面板：`main`（页面注册 + 路由）/ `accounts`（子账号、公开页面与 /sub/ /public/ 入口）/ `api/`（对外 HTTP API）/ `pages/`（各标签页）/ `templates/`                                                                |

新增功能时优先选最契合的现有模块，**只有职责明显独立时才新建文件**；新文件放进最契合的子包，`mod/` 根目录只放引擎桥接与共享基础模块。

### 引擎回调（`cb_*`）

- 引擎 → Python 的回调（`cb_match_event` / `cb_send_text_message` / `cb_send_image_message` 等）都在引擎持有 `Match::mutex_` 的 C++ 栈内同步触发，例如 `Match::GameStart` 全程持锁直到发出开局广播
- 回调里**不能**调用任何会再次获取该锁的引擎方法（枚举 `MatchManager::Matches()` 后读 `HostUserId()` / `UserNum()` 等），否则同一把非递归锁自锁，整个引擎卡死
- 需要「进行中对局」这类引擎状态时，在 `cb_match_event` 里用纯 Python 事件流维护（`game_started` 加入，`game_over` / `all_left` / `terminate` 移除；私信退出者收不到之后的广播，靠发给本人的「退出成功」移除），不回引擎查询；dispatcher 用 fire-and-forget 线程派发引擎，没有能在回调之后安全查询引擎的栈外钩子

### 注释与 docstring

- 每个 `.py` 顶部必须有简明 docstring 说明职责
- 注释只写代码本身看不出来的原因（non-obvious reason）；关键设计决策（特别是绕过 QQ 协议限制 / C++ 副作用顺序）必须写清 *why*
- 描述只写最终行为；不保留中间尝试（试过又放弃的写法、排查过程），diff 里看不出来的取舍一律不提
- 不提老版本的行为，只有老版本的重要改动或踩过的坑可以提
- 中文注释 OK，与现有风格一致即可

### 面板界面

- 提示类文字（字段说明、弹窗与区块里的提示）在电脑端最好显示在一行内：文案尽量精简，放不下时适当加宽弹窗或容器
- 状态颜色按含义区分，括号内为 `statusHtml` 的类型与 `main.css` 的主题变量：
  - **绿色**（`ok`，`--in`）：执行成功
  - **黄色**（`caution`，`--caution`）：已经执行、结果成功但带警告，与操作审计的「警告」对应；底色与描边用 `--caution-fill`
  - **深橙色**（`partial`，`--partial`）：部分成功，几项里有成有败
  - **橙色**（`warn`，`--img` / `--warn`）：尚未执行的警告，包括按钮、确认弹窗、未保存 / 待重启等状态提示
  - **红色**（`err`，`#dc3545`）：执行失败，以及危险操作的按钮与弹窗
- 子账号权限分级单独用红 / 黄 / 蓝（最高风险 / 高风险 / 只读），不受上面的规则约束；群聊 / 私信标签统一用 `.chat-tag`
- 颜色优先用 `main.css` 的主题变量，新增或调整时深色、浅色主题都要确认能看清

### 测试

- 测试必须执行被测代码，断言它的实际行为（返回值、状态变化、发出的消息、落盘内容等）
- **不写不执行逻辑、只判断代码本身的测试**：用 `inspect.getsource` / 读源码文件检查是否包含某段代码、调用次数或先后顺序，检查 HTML / CSS / JS 模板是否包含某个片段、类名或样式值，检查函数是否带某个装饰器，都属于这一类
- 渲染函数按输入断言输出（转义、按开关裁剪、占位符替换）属于测试逻辑，不在此列

---

## 4. 文档分工

| 文件                     | 用途     | 包含什么                                   |
|------------------------|--------|----------------------------------------|
| `README.md`            | 项目展示   | 简介、快速开始、关键特性摘要、工作原理图、开发计划、致谢、赞助、许可证、链接 |
| `DETAILS.md`           | 详细说明   | 关键特性完整说明、QQ 协议限制、文件结构                  |
| `DEPLOY.md`            | 部署专用   | **仅** 安装依赖、编译、启动、配置、卸载、故障排查            |
| `mod/webui/api/API.md` | 对外 API | **仅** 全部对外 API 的调用参数、示例、返回码（上方目录）      |

`README.md` 的关键特性只写摘要，完整说明写进 DETAILS。

对外 API 的调用细节只写进 `API.md`；README / DETAILS / DEPLOY 与 `api/` 模块 docstring 提到时只写简要说明，并链接（或指明）`API.md` 的对应章节。

`DEPLOY.md` **不放**：架构说明、目录结构、模块职责、协议限制、Web UI 介绍。这些进 DETAILS。

### 同步规则（强制）

**每次实质性改动都要检查并按需更新 README / DETAILS / DEPLOY，且应在同一个 commit 内完成**，避免文档与代码漂移。

特别需要同步的场景：

| 改动类型                                             | 同步位置                                            |
|--------------------------------------------------|-------------------------------------------------|
| 新增 / 删除 / 移动文件                                   | DETAILS「文件结构」节                                  |
| 改动路径常量（`DATA_DIR` / `BUILD_DIR` / `CONF_PATH` …） | DEPLOY 配置 / 数据目录章节                              |
| 新增依赖 / 编译选项                                      | DEPLOY「系统依赖」「一键编译」章节                            |
| 新增功能特性                                           | DETAILS「关键特性」；摘要有变化时同步 README「关键特性」             |
| 新增 / 修改协议限制 / 已知问题                               | DETAILS「QQ 协议相关限制」表                             |
| 新增 / 修改 Web UI 页面                                | DETAILS「关键特性」+ DEPLOY「Web UI」相关说明（若有）           |
| 新增 / 修改启动日志 / 故障现象                               | DEPLOY「故障排查」表                                   |
| 新增 / 修改对外 API（路径 / 参数 / 返回 / 错误码）                | `mod/webui/api/API.md`；DETAILS「自动化 API」的简要说明与链接 |

---

## 5. 跨插件热重载

PluginManager 文件保存触发热重载时：
- C++ 扩展 `LGTBot_ElainaBot` 常驻进程，`sys.modules['LGTBot_ElainaBot']` 跨重载保留
- Python 子模块（`plugins.LGTBot_ElainaBot.mod.*`）会被销毁重建
- 要跨重载共享的可变状态都挂在 C++ 扩展属性上（`boot._get_persistent()`）
- 检测到引擎已运行 + 有进行中的游戏时，**不要再调 `LGTBot_ElainaBot.start()`**（会覆盖 `g_bot_core`，所有活跃 match 失联）
- 复用引擎时回调不会重新注册：C++ 继续调用**旧模块**的 `cb_*`，旧 callbacks 连同它 import 时绑定的旧 quota / metrics 等模块一直运行到引擎下次真正重启，与新代码共用 `_get_persistent()` 里的同一份 dict
- 旧模块能一直活着，靠的是桥接层 `Start()` 对这 5 个回调持有强引用（`SetCallback`）。框架卸载时只把旧模块从 `sys.modules` 摘掉，存裸指针的话旧模块一被 GC 回收，下一次引擎回调就是 use-after-free —— 线上崩溃转储表现为 `si_addr` 很小、栈顶 `PyEval_CallFunction`

任何新增的需要跨重载持久的状态，都要走 `_get_persistent()` 路径。

改动持久 dict 里值的**形状**（不只是新增 key）时，新形状必须让旧代码照原样读写也不出错，并补一条按旧代码原样逻辑读写新数据的测试。新加的行为在新旧代码混跑期间不生效，要等引擎重启。

---

## 6. QQ 官方机器人协议限制（已知）

修改消息发送相关代码时记住这些硬限制：

| 限制                                                           | 应对                                                                                                          |
|--------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------|
| 被动回复按场景限量：群聊同一 `msg_id` 5 条 / 60 分钟，单聊 4 条 / 60 分钟           | 倒数第 2 条起挂「🔄 刷新会话」按钮，最后一条改「⚠️ 最终刷新」；超量阻塞等待 ≤15s（`quota.ref_quota/ref_ttl/refresh_threshold` 按 key 前缀取值）     |
| INTERACTION 事件的 `event_id` 独立计一轮配额（群聊私信都是 5 条），5 分钟过期        | 用户点按钮 → 新 event_id → 新一轮额度                                                                                  |
| 群消息 `msg_id` 可私聊回复发送者：需好友关系，有效期与次数按群聊算、与群内回复共用               | 私信无可用引用时 `quota.borrow_group_ref` 借本人 60 分钟内的群消息 msg_id；非好友 / 越权被拒时 `release_ref` 退回、`block_borrow` 暂停 1 小时 |
| 统一 ID（`union_openid`）只有消息、入群、加好友等事件带，按钮回调与 `mentions` 不带     | `identity` 在后台为每个机器人记下 ID 映射，按钮靠映射认人；认不出时拦下提示，绝不拿原生 ID 顶替                                                   |
| 媒体消息（`msg_type=7`）不解析 `<@openid>`                            | 在 `helpers.humanize_mentions` 中转 `@昵称`                                                                      |
| 媒体消息无法挂按钮（QQ 协议）                                             | 仅文本回复附按钮                                                                                                    |
| Markdown 图片 URL 必须 QQ 开放平台报备的域名                              | 直发本地图片无法内嵌 markdown                                                                                         |
| `button_enter_to_send=true` 配置会把 `type=2 + enter` 转 `type=1` | 本项目按钮一律不带 `enter` 字段                                                                                        |
| 不能以任何形式回显用户消息                                                | 报错 / 提示不复述用户的输入（参数、游戏名、日期都算），只说明哪一类输入有误并给出正确用法；能展示的只有可控白名单里的内容（如 lgtbot.db 里出现过的游戏名候选）                      |

---

## 7. 沟通与确认

- 用户说"不能改 X" / "不要做 Y" 后，**整个会话内**保持该约束
- 改动可能影响生产数据（`data/lgtbot.db` / 已编译 `build/`）时，**先确认**再动
- 涉及编译重启（修改 `LGTBot_ElainaBot.cc` / `CMakeLists.txt`）的改动，明确告诉用户需要 `bash build.sh --clean`
- 长篇技术分析可以输出在对话里，但**不要**默默写到代码注释里 —— 注释要简洁可维护
- 用户常在 IDE 里同时编辑工作区文件：动手前先看 `git diff`，用户的删改一律保留，不要覆盖回去
- 变异测试这类需要临时改源码的实验，在工作区之外的副本上做，不要原地改工作区再还原（用户并发保存会把临时改动存回磁盘）

---

## 8. Markdown 里的 KaTeX

**只在用户明确提到时参考这里实现，不要自行在消息里使用 KaTeX 格式。**

本项目消息按原生 markdown 发送，可用 KaTeX 给文字上色、加框、调字号：`$$…$$` 独占一行居中显示，`$…$` 嵌在行内；普通文字（含中文）包在 `\text{}` 里。

### 文字颜色（居中）

```
$$\textcolor{#E74C3C}{\text{红色文字}}$$
$$\textcolor{#FF8C00}{\text{橙色文字}}$$
$$\textcolor{#FFD700}{\text{金色文字}}$$
$$\textcolor{#27AE60}{\text{绿色文字}}$$
$$\textcolor{#2980B9}{\text{蓝色文字}}$$
$$\textcolor{#8E44AD}{\text{紫色文字}}$$
$$\textcolor{#2C3E50}{\text{深蓝色文字}}$$
$$\textcolor{white}{\text{白色文字}}$$
$$\textcolor{black}{\text{黑色文字}}$$
$$\textcolor{gray}{\text{灰色文字}}$$
```

### 文字颜色（行内）

```
$\textcolor{#E74C3C}{\text{红色文字}}$
$\textcolor{#FF8C00}{\text{橙色文字}}$
$\textcolor{#FFD700}{\text{金色文字}}$
$\textcolor{#27AE60}{\text{绿色文字}}$
$\textcolor{#2980B9}{\text{蓝色文字}}$
$\textcolor{#8E44AD}{\text{紫色文字}}$
$\textcolor{#2C3E50}{\text{深蓝色文字}}$
$\textcolor{white}{\text{白色文字}}$
$\textcolor{black}{\text{黑色文字}}$
$\textcolor{gray}{\text{灰色文字}}$
```

### 加框高亮（居中）

```
$$\boxed{\text{重点内容加框}}$$
$$\boxed{\text{这是另一个框}}$$
$$\boxed{E=mc^2}$$
```

### 加框高亮（行内）

```
$\boxed{\text{重点内容加框}}$
$\boxed{\text{这是另一个框}}$
$\boxed{E=mc^2}$
```

### 字体大小控制（居中）

```
$$\tiny{\text{迷你文字}}$$
$$\scriptsize{\text{很小文字}}$$
$$\footnotesize{\text{较小文字}}$$
$$\small{\text{小文字}}$$
$$\normalsize{\text{正常文字}}$$
$$\large{\text{较大文字}}$$
$$\Large{\text{大文字}}$$
$$\LARGE{\text{很大文字}}$$
$$\huge{\text{巨大文字}}$$
$$\Huge{\text{超大文字}}$$
```

### 字体大小控制（行内）

```
$\tiny{\text{迷你文字}}$
$\scriptsize{\text{很小文字}}$
$\footnotesize{\text{较小文字}}$
$\small{\text{小文字}}$
$\normalsize{\text{正常文字}}$
$\large{\text{较大文字}}$
$\Large{\text{大文字}}$
$\LARGE{\text{很大文字}}$
$\huge{\text{巨大文字}}$
$\Huge{\text{超大文字}}$
```
