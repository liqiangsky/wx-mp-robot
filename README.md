# wx-mp-robot

通用微信公众号自动回复机器人：关键词规则回复 + 后台管理页，单文件 Flask 服务，
可部署在任意 Python 容器/服务器，24 小时在线。

## 功能

- 关键词回复规则（全匹配/模糊匹配、启用/停用），存 `rules.json`
- 后台管理页 `/admin`：顶部搜索过滤、紧凑规则表格、添加/编辑弹窗、
  右侧测试回复栏、导出/导入 JSON 备份、文案设置、修改管理密码
- 新关注欢迎语、帮助文案（发「帮助」）、未知输入回复均可在后台修改
- 回调 `/wx_mp_cb` 同时兼容**明文模式、兼容模式、安全模式（加密）**
- 同一 MsgId 的重复推送只回一条，微信重试时返回同一条回复，不会连发
- 图片/语音/视频/位置/链接等非文字消息默认静默，可在后台切成回帮助文案
- 取关、扫码、菜单点击等事件静默处理，不打扰用户
- 导入规则前自动备份 `rules.json`（保留最近 10 份）
- `rules.json` 损坏时自动备份为 `rules.corrupt.*.json` 并沿用上一份可用规则
- 探活 `/health` 返回 JSON（版本、规则数、运行时长）

## 部署

环境变量（不要写死在代码里）：

| 变量 | 说明 |
|---|---|
| `WX_MP_APPID` | 公众号 AppID（加密模式下同时用于 ReceiveId 校验） |
| `WX_MP_TOKEN` | 服务器配置 Token（必填） |
| `WX_MP_AES_KEY` | EncodingAESKey（43 位）。不填＝只支持明文/兼容模式，加密消息会被忽略 |
| `SERVER_PORT` / `PORT` | 监听端口，默认 5001 |
| `COOKIE_SECURE` | 设为 `1` 时后台 Cookie 只走 HTTPS。默认 `0`，这样 HTTP 环境也能登录后台 |

```bash
pip install -r requirements.txt
cp rules.example.json rules.json   # 首次部署，之后后台改动都写这个文件，不要覆盖
WX_MP_APPID=... WX_MP_TOKEN=... WX_MP_AES_KEY=... python main.py
```

微信开发者平台服务器配置：URL `https://<域名>/wx_mp_cb`，消息加解密方式按需选择
（明文/兼容/安全均可），数据格式 XML。

后台：`https://<域名>/admin`，首次访问设置管理密码（哈希存 `admin.json`）。
登录连续失败 5 次会按 IP 临时锁定。

## 自测

```bash
python smoke_test.py
```

用 Flask 测试客户端把 URL 校验、明文/加密消息、重复推送、非文字消息、坏文件自愈、
导入备份、后台登录与占位符注入跑一遍，不碰真实的 `rules.json` / `admin.json`。

## 注意

- `rules.json` / `admin.json` / `rules.backup.*.json` / `rules.corrupt.*.json` 都是运行时数据，
  已在 `.gitignore` 中，不要提交、不要部署时覆盖。
- 依赖 `wx-crypt` 0.0.3 有 Python3 加密 bug，`main.py` 入口层已打补丁。
- `wx-crypt` 的 MP 通道是用明文 `signature`（`sha1(token,timestamp,nonce)`）验签的，
  不是公众号文档里的 `msg_signature`，改动回调时别换成 `msg_signature`。
- `app.run()` 是开发服务器，正式对外建议用 `waitress` / `gunicorn` 托管 `main:app`。
- 平台没有自定义环境变量入口时，可通过启动命令 export 注入密钥（会出现在启动命令/日志中）。
