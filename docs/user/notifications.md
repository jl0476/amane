## 出站通知

刮削任务到达终态时向配置的 HTTP 端点发送通知, 典型用途是失败时推送到飞书群 (与 MDC 的 Webhook 等价).

### 配置

通知是热配置 (`config.toml` 的 `[notifications]`), 改完即时生效:

```toml
[notifications]
enabled = true

[[notifications.endpoints]]
name = "feishu"
method = "POST"
url = "https://open.feishu.cn/open-apis/bot/v2/hook/<你的 hook id>"
events = ["failed"]          # finished 成功 / failed 失败; 两者都要就都写上
categories = ["censored"]    # 内容类型过滤; 留空表示全部
timeout = 10.0
use_proxy = false            # 通知走直连, 不受刮削代理影响

[notifications.endpoints.headers]
# 需要额外请求头时在此补充; Content-Type: application/json 已内置
```

```toml
# endpoint 的 body 模板为 Jinja2; 变量不存在时渲染为空字符串
[[notifications.endpoints]]
name = "feishu"
url = "https://open.feishu.cn/open-apis/bot/v2/hook/<hook id>"
events = ["failed"]
body_template = """
{
  "msg_type": "text",
  "content": "小助手通知\n⚠️ 刮削任务失败\n开始时间：{{ started_at | default(\"-\") }}\n完成时间：{{ timestamp | default(\"-\") }}\n错误信息：{{ error_message | default(\"-\") }}"
}
"""
```

渲染后的文本按原文作为请求体发出, 请求头自动带 `Content-Type: application/json` —— 模板里直接写完整的 JSON 即可, 不需要额外转义.

### 触发事件

| 事件 | 含义 |
|------|------|
| `finished` | 刮削成功 |
| `failed` | 刮削失败 (无可用来源 / 未找到元数据 / 任务崩溃) |

取消的任务不发通知; 任务入队前的参数错误也不发.

### 模板变量

| 变量 | 说明 |
|------|------|
| `event` | `finished` / `failed` |
| `timestamp` | 通知发送时刻 (ISO 8601) |
| `started_at` | 任务开始时刻 |
| `task_id` | 任务 ID |
| `duration` | 耗时 (秒) |
| `source_path` | 视频文件路径 (按番号刮削时为空) |
| `target_path` | 整理产物路径 (刮削阶段为空) |
| `error_message` | 失败原因; 成功时为空 |
| `number` / `content_type` | 番号与内容类型 |
| `title` / `actor` / `first_actor` | 标题与演员; `actor` 取首位, 与 `first_actor` 同值 |
| `tags` / `outline` | 标签 (逗号连接) 与简介 |
| `category` | 归档分类; 经**全局** `naming.category_rules` 与 `category_mapping` 解析, 缺映射时为内容类型枚举值. 库级 `naming` 覆盖不影响本变量 |
| `subtitle` / `mosaic` / `resolution` | 中字标记 (`C` 或空) / 马赛克性质 / 清晰度 |

变量取自该番号的本地元数据与文件名相位; 查不到时渲染为空字符串 (与 MDC 的模板语义一致).

### 发送失败

通知是尽力而为: 不重试, 失败只写服务日志, 不影响任务结果. 单个端点失败不影响其它端点.

### 飞书示例

飞书自定义机器人的地址形如 `https://open.feishu.cn/open-apis/bot/v2/hook/<id>`, 消息体固定为:

```json
{"msg_type": "text", "content": "要发送的文字"}
```

把上表变量填进 `content` 即可.

### 与媒体服务器推送的区别

演员信息推送到 Emby / Jellyfin 是**入站到媒体服务器**的动作, 配置在 `media_server` 节; 出站通知只发 HTTP 请求给任意端点, 与媒体服务器无关.
