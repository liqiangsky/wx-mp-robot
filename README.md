# wx-mp-robot

通用**节点式对话机器人**，专为微信公众号被动回复场景做的：后台拖节点拼流程，机器人在微信里按流程走——多级菜单下钻、接口分页查询、条件分流、追问采集，全部配置出来，不改代码。

零构建：一个 Flask 进程 + 一个 SQLite 文件 + 三个静态页，`git clone` 装完依赖就能跑。

## 它长什么样

四条链路：

```
微信服务器 → adapters/wechat.py（验签、解密、去重）
           → engine/core.py（选流程、跑节点、存会话）
           → db/models.py（SQLite 五张表）
           → static/（流程列表 / 编排器 / 记录轨迹 三个页面）
```

一次用户消息的生命周期：

1. 收到消息，先判是不是全局命令（`退出` / `返回` / `菜单` / `帮助`）。
2. 不是命令 → 若这个用户有未结束的会话，就接着上次停的节点往下跑；没有会话就按触发器匹配找流程。
3. 引擎按 `next` 一路执行，遇到会「等输入」的节点（`ask` / `menu` / `list`）就停下，把状态写进 `user_sessions`。
4. 下一个消息进来，从停下的节点继续，变量和页码都还在。
5. 每一步都落一条 `step_traces`，后台能逐条看清哪个节点、花了几毫秒、变量长什么样。

## 八种节点

| 节点 | 干什么 | 会等用户输入 |
| --- | --- | --- |
| `trigger` | 入口：完全等于 / 包含 / 正则 / 菜单指令 / 兜底 | 否 |
| `reply` | 回一段文本，可带变量；也可当「分页文本」用 | 否 |
| `ask` | 问一句，把回答存成变量，支持正则校验和重试 | 是 |
| `condition` | 按变量分流，操作符白名单，不 eval | 否 |
| `http` | 请求接口，把返回里的字段抽成变量 | 否 |
| `menu` | 一屏菜单，回复序号进下一屏 | 是 |
| `list` | 接口取数 + 分页（本地切片或带页码问接口） | 是 |
| `end` | 结束流程，清变量 | 否 |

文档里的六种原子节点是 `trigger / ask / condition / http / reply / end`；另外两种是扩展的：
菜单下钻和分页查询在文档里要拿 `reply + condition` 拼一堆节点才能做，而这是最常见的两类业务，所以收成了 `menu` 和 `list`——仍然只是填字段，不写代码。

## 流程就是一串节点

保存下来的是 `graph_json`：

```json
{
  "schema_version": "1.0",
  "start_node": "n_trigger_1",
  "nodes": {
    "n_trigger_1": {
      "type": "trigger",
      "title": "入口：查图书",
      "config": { "match_type": "exact", "pattern": "查图书" },
      "outputs": { "next": "n_menu_1" },
      "ui": { "x": 60, "y": 60 }
    }
  }
}
```

- `outputs.next` 是正常出口，`outputs.on_error` 是失败出口（接口挂了就走这条）。
- `ui.x / ui.y` 只是画布坐标，不影响执行。
- 完整示例见 `examples/flow.example.json`：入口 → 分类菜单 → 两个书单（接口分页）→ 关于 → 结束。

## 关键点：业务通用，不写死任何业务

分页查询、菜单下钻这套能力不是为某个具体接口做的，它是「节点 + 会话变量 + 页码状态」的通用机制：

- `list` 节点把当前页存在 `vars.__paging[节点id]`，用户下一句发数字就是在同一节点翻页；用户换个关键词再进来，走的是另一条 `list` 节点，页码各算各的。
- `ask` 节点存的变量按名字进 `vars`，后续任何节点都能 `{{vars.xxx}}` 引用——查询条件、地区、编号都走这条。
- 想加一个新业务，就是新加一条流程 + 几个节点：菜单项指向新的 `list`，`list` 换个接口地址和字段路径，不用动引擎。

## 变量

模板同时支持 `{{vars.name}}` 和 `{vars.name}` 两种写法，六种命名空间：

| 写法 | 含义 |
| --- | --- |
| `{{user.id}}` | 关注者 openid |
| `{{msg.text}}` | 用户这句话 |
| `{{vars.xxx}}` | 节点存下来的变量 |
| `{{data.字段}}` | 当前列表行 / 接口返回体 |
| `{{page}}` `{{pages}}` `{{total}}` | 分页时当前页 / 总页数 / 总条数 |
| `{{now}}` | 当前时间 |

写错变量名不会静默变空，占位符会原样留在回复里，方便一眼看出来。

## 护栏（微信 5 秒红线）

- 单条消息最多连跑 20 个自动节点，超了自动停并清会话。
- 接口超时默认 3 秒，后台最多填到 4 秒；响应体 256KB 截断。
- 条件操作符白名单：`== != > < >= <= contains not_contains regex empty not_empty in`，不用 eval。
- 单条回复超过 1900 字节会截断。
- 会话 600 秒不动自动失效（后台可改）。
- 接口地址做 SSRF 校验，内网/回环默认拦，本地调试用 `ALLOW_PRIVATE_URLS=1` 放行。

## 跑起来

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt    # Windows
# source .venv/bin/activate && pip install -r requirements.txt   # Linux / macOS

set WX_MP_APPID=wx................
set WX_MP_TOKEN=你的token
set SERVER_PORT=5099
.venv\Scripts\python main.py
```

打开 `http://127.0.0.1:5099/admin`，第一次会让你设后台密码（存在 `settings` 表，密码哈希，不落明文）。

本地没有公网回调也能试：后台「记录」页有调试窗，直接以 `debug:local` 身份发消息，和真实用户完全隔离。

### 环境变量

| 变量 | 说明 |
| --- | --- |
| `WX_MP_APPID` | 公众号 AppID |
| `WX_MP_TOKEN` | 服务器配置里的 Token |
| `WX_MP_AES_KEY` | 安全模式才需要，43 位 |
| `SERVER_PORT` | 端口，默认 5099 |
| `WXROBOT_DATA_DIR` | 数据目录，默认仓库根 |
| `WXROBOT_DB` | SQLite 文件路径，默认 `<数据目录>/bot.sqlite3` |
| `WXROBOT_SECRET` | Flask session 密钥，不填每次重启随机（会掉登录） |
| `ALLOW_PRIVATE_URLS` | 置 1 允许节点请求本机/内网地址，仅本地调试 |
| `COOKIE_SECURE` | 置 1 时 Cookie 只走 HTTPS |

### 微信后台怎么配

服务器地址填 `https://你的域名/wechat`（旧的 `/wx_mp_cb` 也还留着），Token 与 `WX_MP_TOKEN` 一致，消息加解密方式选「明文模式」或「安全模式」都支持。

## 后台三页

- **流程**：流程列表（启用/停用、复制、删除）+ 全局设置（退出词、返回词、菜单词、欢迎语、未知回复、TTL、超时、UA）。
- **编排**：左节点库、中间画布、右边抽屉。抽屉里两个 Tab——「属性」填这个节点的字段，「调试」直接以 `debug:local` 试对话。字段都按节点类型动态渲染，文本框旁边有变量芯片，点一下就插进光标处。接口节点有「拉取示例数据」，自动识别列表路径和字段、生成芯片，并给出手机框预览。
- **记录**：左边会话列表，右边对话详情。每条机器人回复下面挂着折叠的节点轨迹，哪个节点、耗时多少、变量快照；超过 3000ms 标橙。

## 目录

```
main.py                     薄入口：create_app + 注册蓝图 + main()
bot_module/
  config.py                 路径、上限、默认设置（全部可用环境变量覆盖）
  db/models.py              SQLite 五张表 + CRUD
  engine/template.py        变量替换 + 条件求值（白名单）
  engine/fetch.py           带 SSRF 校验的 JSON 请求（超时/大小/重定向受限）
  engine/nodes.py           八种节点的执行器 + 节点模式表 + 静态校验
  engine/core.py            流程匹配、命令层、主循环、页码与会话
  adapters/wechat.py        /wechat 回调：验签、加解密、去重、XML 回复
  api/admin.py              后台 REST + 登录鉴权
  static/                   三个页面（无框架、无构建）
examples/flow.example.json  中性示例流程
smoke_test.py               本地假接口 + 126 项断言
```

## 测试

```bash
.venv\Scripts\python smoke_test.py
```

自带一个本地假接口（列表 / 嵌套字段 / 超时 / 500），覆盖模板与条件、静态校验、存储、触发与回复、菜单、ask 重试、条件分流、接口与分页、护栏、调试隔离、REST、微信回调共 126 项断言，不依赖外网。

## 数据表

| 表 | 存什么 |
| --- | --- |
| `flows` | 流程：名称、启用状态、`graph_json` |
| `user_sessions` | 会话：当前流程、当前节点、变量、返回栈、分页状态、过期时间 |
| `chat_logs` | 每条进出的消息 |
| `step_traces` | 每个节点的执行轨迹（耗时、状态、变量快照） |
| `settings` | 全局设置、后台密码哈希 |

## 部署

会话在 SQLite 里，不怕重启；但本地分页的列表缓存是进程内内存，多进程会不一致，所以**单进程多线程**：

```bash
gunicorn -w 1 --threads 8 main:app
```

## 已知边界

- 个人订阅号未认证，只能做 5 秒内的被动回复，不做客服消息、素材、菜单接口——所以这里所有交互都是「用户发一句、机器人回一句」。
- 微信 5 秒红线是硬的：接口慢就降级到 `on_error` 分支，别指望等 10 秒再回。
