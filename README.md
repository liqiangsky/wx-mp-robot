# wx-mp-robot

配置驱动的微信公众号应答机器人：**关键词规则 + 多级菜单 + 分页查询**，全部在网页后台配，
加新业务不用改代码。单进程 Flask 服务，可部署在任意 Python 容器/服务器。

## 两套配置，两种玩法

| 文件 | 管什么 | 适合 |
|---|---|---|
| `rules.json` | 关键词 → 回文本 / 图文 / 跳进功能节点 | 常见问答、"发关键词查数据" |
| `features.json` | 功能流程：菜单、选项、收集、查询、文本 五种积木 | 多级下钻、分页列表、调接口 |

两者都能在后台 `/admin` 里改，代码里没有写死任何业务。

## 交互模型（三句话看懂）

1. **入口**：用户发一条消息，先看是不是命令词（`菜单` / `帮助` / `返回` / `退出` / `0`），
   再看用户当前有没有功能会话，最后才轮到关键词规则。
2. **节点**：一屏 = 一个节点，节点做一次判断后决定往下走还是留在原地。
3. **栈**：用户每下钻一层，栈里加一帧（带自己的变量和分页进度）。
   `返回` = 退一帧，`菜单` = 清空回主菜单，10 分钟不动自动过期。

```
用户：菜单           →  主菜单（root）
用户：1              →  分类清单（books.cat）
用户：小说            →  图书列表第 1 页（books.result），栈：root → books.cat → books.result
用户：2              →  列表第 2 页（原地翻页，栈不变）
用户：科技            →  关键词直达 → 栈被重建为 [books.result]，从第 1 页重新开始
用户：返回            →  栈只剩一帧，直接退出功能
```

## 五种积木（features.json 的节点 type）

| type | 作用 | 关键字段 |
|---|---|---|
| `menu` | 一屏带序号的菜单 | `items[{key,label,next}]`、`footer` |
| `options` | 动态清单（拉接口出选项，支持翻页选择） | `url`、`list`、`label`、`value`、`save_as`、`next`、`size` |
| `collect` | 收一条用户输入 | `prompt`、`validators{regex,enum}`、`error`、`save_as`、`next` |
| `query` | 调接口出结果，可分页 | `url`、`template`、`paging{...}`、`mirror`、`fallback` |
| `text` | 固定文案 / 图文 | `content`、`news[]` |

公共字段：`title`、`sticky`（是否拦住关键词）、`timeout`、`cache_ttl`、`headers`、`method`。

`paging` 两种模式：

- **机器人分页**（`paging.list`）：接口一次返回全量列表，节点本地切片。
  配 `list`（数据路径）、`item`（每条渲染模板）、`size`、`header`、`footer`。
- **接口分页**（`paging.param`）：把页码传给接口，每次现查。
  配 `param`（网址里 `{page}` 占位）、`pages_path`、`total_path`、`header`、`footer`。

## 模板变量

| 写法 | 含义 |
|---|---|
| `{vars.cat}` | 本栈帧的变量（`save_as` 存进来的，子节点自动继承；选项节点还会自动存一份 `{save_as}_label` 显示文字） |
| `{data.items[0].title}` | 接口返回的字段，支持 `a.b[0]` 路径 |
| `{page}` `{pages}` `{total}` | 分页信息 |
| `{index}` | 列表里的序号（从 1 开始，跨页连续） |
| `{keyword}` | 用户这句话原文 |
| `{0}` `{1}` `{2}` | 正则规则的整段匹配 / 第 1 个捕获组 / 第 2 个…… |

关键词规则想直接跳进功能：`action: "goto"` + `target: "books.result"`，
`vars: {"cat": "{1}", "cat_label": "{1}"}`，这样用户发「小说」就等于带着分类参数进列表页。

## 规则优先级（说清楚，才不会互相抢）

1. 命令词：`菜单` `帮助` `返回` `退出` `0` —— 后台不要拿它们当关键词。
2. 当前节点：`menu` / `options` / `collect` 默认粘住输入（发错给提示）；
   `query` / `text` 默认不粘（认不出就交给关键词层，方便直接发新关键词切换查询）。
   主菜单例外，当浮层用：认不出的输入继续走关键词。
3. 关键词：全匹配 → 正则 → 模糊，三层依次。
4. 兜底：`settings.unknown`。

## 部署

环境变量（不要写死在代码里）：

| 变量 | 说明 |
|---|---|
| `WX_MP_APPID` | 公众号 AppID（加密模式下同时用于 ReceiveId 校验） |
| `WX_MP_TOKEN` | 服务器配置 Token（必填） |
| `WX_MP_AES_KEY` | EncodingAESKey（43 位）。不填＝只支持明文/兼容模式 |
| `SERVER_PORT` / `PORT` | 监听端口，默认 5001 |
| `COOKIE_SECURE` | 设为 `1` 时后台 Cookie 只走 HTTPS；默认 `0`，HTTP 也能登录 |
| `ALLOW_PRIVATE_URLS` | 设为 `1` 允许节点请求内网地址。**仅本地调试，线上别开** |
| `WXROBOT_DATA_DIR` | 运行时数据目录，默认项目根目录（测试时用来隔离数据） |

```bash
pip install -r requirements.txt
cp rules.example.json rules.json         # 首次部署
cp features.example.json features.json   # 想用功能流程再复制，不用也行
WX_MP_APPID=... WX_MP_TOKEN=... WX_MP_AES_KEY=... python main.py
```

微信后台服务器配置：URL `https://<域名>/wx_mp_cb`，明文/兼容/安全三种模式都支持。

**会话存在内存里，必须单进程运行**：`gunicorn -w 1 --threads 8 main:app`
（多 worker 会让同一个用户的两条消息落到不同进程，翻页就丢了）。

后台：`https://<域名>/admin`，首次访问设置管理密码（哈希存 `admin.json`）。
登录连续失败 5 次按 IP 临时锁定。

功能流程默认是**可视化配置**，不用手写 JSON：

- 节点表格点「新增节点 / 编辑 / 复制 / 删除」，按类型出对应表单：
  菜单可增删菜单项；选项清单填接口地址、列表字段、取值字段、保存变量和目标节点；
  收集输入填提示语、正则/枚举校验；接口查询填地址、请求方法、请求头、超时、模板，
  并可在「机器人本地分页」和「接口分页」之间切换；固定文案支持文字和图文 news。
- 「保存节点」先暂存在页面，再点右上角「保存到服务器」才落盘；
  前端先做必填和 JSON 格式校验，服务端 `validate_features` 再兜底
  （指向不存在的节点、`options` 缺 `next`、`query` 缺 `url` 都会被拦下）。
- 删节点前会扫描其他节点和关键词跳转里的引用并弹确认。
- 熟悉 JSON 可点「切换到 JSON 高级模式」直接编辑整份 `features.json`，两种模式双向切换，
  切回可视化时会先解析，JSON 写错会留在高级模式并提示。
- 变量不用手写：先点一下要填写的输入框，再点上方「变量芯片」即可插入 `{vars.xxx}`、
  `{data.字段}`、`{page}`、`{index}`、`{1}` 等占位符。
- 接口节点填好地址后点「拉取示例数据」：后台会真实请求一次（同样走 SSRF 防护、4 秒超时、
  256KB 上限），自动识别返回里的列表路径和字段名，生成可点的字段芯片，并能一键填充
  列表路径与每条模板；示例数据只回传前 3 行用于预览。
- 节点弹窗右侧是手机实时预览：拉到示例后按真实字段渲染用户会收到的文案，分页总数、
  页数按示例里的真实条数计算；右侧「预览用变量 JSON」可临时模拟 `{vars.xxx}`
  （例如 `{"cat":"小说"}`），不用真的发消息。
- 浅色现代界面：宽屏左侧固定导航，窄屏自动收成顶部横滑；删除节点、复制节点、导入确认
  都使用页面内弹窗，不再调用浏览器原生对话框。

## 自测

```bash
python smoke_test.py
```

一条命令跑 89 项断言：URL 校验、明文/加密消息、重复推送、坏文件自愈、导入备份、
后台注入与可视化编辑器页面（含示例拉取接口、芯片与预览元素）、以及功能引擎全链路
（主菜单 → 分类清单 → 第 2 页 → 直接发新分类切换 → 逐层返回、多级下钻、collect 校验、
超时兜底、SSRF 拦截）。
测试会起一个本地假接口，不碰真实数据。

## 注意

- `rules.json` / `features.json` / `admin.json` 及各种 `.backup.` / `.corrupt.` 都是运行时数据，
  已在 `.gitignore`，不要提交、部署时不要覆盖。
- 被动回复有 5 秒上限，所以接口超时上限硬编码 4 秒，超时走 `fallback` 文案。
- 节点只能请求 http/https，默认拒绝内网、回环、链路本地地址（防 SSRF）。
- 依赖 `wx-crypt` 0.0.3 有 Python3 加密 bug，`bot/wechat.py` 入口层已打补丁。
- `wx-crypt` 的 MP 通道是用明文 `signature`（`sha1(token,timestamp,nonce)`）验签的，
  不是公众号文档里的 `msg_signature`，改回调时别换成 `msg_signature`。
- `app.run()` 是开发服务器，正式对外建议 `waitress` / `gunicorn` 托管 `main:app`。

## 目录

```
main.py                入口：建 app、挂蓝图、启动
bot/config.py          路径、上限、环境变量
bot/store.py           rules.json / features.json 读写、备份、损坏自愈
bot/session.py         会话栈（按 openid，内存，10 分钟过期）
bot/render.py          模板变量与字节截断
bot/fetch.py           HTTP 取数：SSRF 防护、超时、缓存、双源竞速
bot/runners.py         五种积木的执行器
bot/dispatch.py        裁决：命令层 → 会话层 → 关键词层 → 兜底
bot/wechat.py          签名、加解密、去重、XML、回调路由
bot/admin.py           后台页面
```
