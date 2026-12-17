# 给小七安装一个应用

## 本地体验

从仓库根目录执行。Python 3.11 或 3.12 即可。下列体验入口只使用临时数据库、文字交互和模拟收件箱，无需 ASR 模型、麦克风、HA 或 Hermes。退出后数据清空。

```sh
python3.12 -m venv /tmp/xiaoqi-demo
source /tmp/xiaoqi-demo/bin/activate
python -m pip install aiohttp httpx
cd deploy/voice-gateway
python -m gateway.demo
python -m gateway.demo --interactive
```

先说“开始英语学习”，用“打开客厅灯”答题，再说“退出学习，开灯”。家庭处理器只会收到退出之后单独发出的“开灯”。接着说“开始口算”“提示”“暂停口算”“继续口算”。输入 /quit 退出。演示入口的家庭处理器只回显，没有外部写入。

## 写第一个 Activity

下面路径相对于 deploy/voice-gateway。普通应用只需一个目录、一个注册项和测试。完整实例见 [三题口算](../deploy/voice-gateway/gateway/apps/arithmetic/__init__.py) 和 [跨重启、并发重试测试](../deploy/voice-gateway/tests/test_arithmetic.py)。

1. 创建 `gateway/apps/riddle/__init__.py`。只依赖 [Runtime 公开类型](../deploy/voice-gateway/gateway/runtime/__init__.py)。

```python
from ...runtime import InteractionProfile, Reply, plain


class Riddle:
    async def handle(self, turn, state):
        if state is None:
            return Reply("白天出来，晚上躲起来，猜一个天体。",
                         active=True, state="太阳", card="猜天体",
                         profile=InteractionProfile(silence_ms=900))
        if plain(turn.text) == state:
            return Reply("答对了！")
        return Reply("它会发光，再猜一次。", active=True, state=state)

    async def close(self, key, reason):
        pass


def build(options):
    return Riddle()
```

2. 在 [installed.json](../deploy/voice-gateway/gateway/apps/installed.json) 数组中追加一项。id 与模块名相同，api 默认 1。入口去掉标点、唤醒词后精确匹配。声明冲突会拒绝后注册的模块，动态冲突只询问。业务模块在显式启用、版本兼容且授权满足时才导入。已登记但不可用的入口不会转给家庭工具。

```json
{"id":"riddle","api":1,"starts":["猜个谜语"],"idle":180,"requires":[]}
```

3. 在隔离网关的环境配置里启用，重启加载。设备 ID 与私聊 ID 各自独立白名单，缺失时默认不开放。options 只传给该应用的工厂。数据库目录需已存在并可写。口算每次“开始”会新建练习，“继续”恢复未完成题目，口算库使用文件路径。

```dotenv
XIAOQI_APPS='{"riddle":{"enabled":true,"devices":["desk"],"chats":[]},"arithmetic":{"enabled":true,"devices":["desk"],"chats":["demo-private"],"grants":["storage.private"],"options":{"db":"/app/data/arithmetic.sqlite3"}}}'
```

4. 增加 `tests/test_riddle.py`。执行 `python -m unittest discover -s tests -p test_riddle.py`。

```python
import unittest
from gateway.apps.catalog import build
from gateway.runtime import Turn


class RiddleTest(unittest.IsolatedAsyncioTestCase):
    async def test_exclusive(self):
        app = build(None, {"riddle":{"enabled":True,"devices":["desk"]}})
        self.addAsyncCleanup(app.close)
        async def ask(text):
            return await app.dispatch(Turn("session", text, device="desk"))
        self.assertTrue((await ask("猜个谜语")).active)
        self.assertTrue((await ask("关灯")).active)
        self.assertFalse((await ask("太阳")).active)
        self.assertIsNone(await ask("关灯"))
```

## 运行约定

- 只安装审查过的本地 Python。注册表中的 requires 与家庭 grants 做集合校验；同进程插件仍可访问进程环境，不能借此隔离第三方代码。普通应用不接收 HA、网关对象、家庭历史、原始音频或可写模型。持久进度单独存储，别把原话、私密凭据放在状态、卡片或事件里。
- 每轮一个不可变 Turn。key 对应连接或单一 bot 下的私聊，id 是轮次或平台消息 ID，deadline 是单调时钟。member 来自已绑定私聊，speaker 只作授权范围内的选档提示。设备是输出端点。无身份需要的业务无需等待声纹。每个连接串行处理，别用类全局变量保存当前用户。
- handle 首次收到 None，后续收到上一次 Reply.state。Reply 默认结束。需要继续时返回 active=True 和下一状态；用新状态替换旧状态。宿主处理“取消”“退出”“退出应用”和打断。应用内“停止播放”保留当前题面，不交给应用判题。清单设置 `handles_exit=true` 可在单说“退出”时生成总结，“退出应用”始终由宿主处理。应用专属退出应消费整句。只有 dispatch 返回 None 才可走普通 provider。避免在事件循环阻塞，尊重协程取消，外部 I/O 设超时。超时或异常保持独占，下一轮可重试或退出。外部事务需用业务版本或幂等键，协程取消无法撤回已提交写入。
- close(key, reason) 处理 finished、cancel、disconnect、expired、disabled。可选异步 shutdown() 释放应用级资源。停用先结束会话，再关闭配置并重启。当前不支持在线安装第三方包。英语复用原引擎和独立会话存储，通过 [English](../deploy/voice-gateway/gateway/apps/english.py) 适配，保留旧 CLI、HTTP、报告和黑板。
- 新终端 hello 声明 `features.interaction=1`，支持卡片可声明 `features.card=true`。独占轮 stt.exclusive 为真，session_mode.mode 取 activity 或 normal。silence_ms 限 300–3000，idle_timeout_s 限 5–120。当前 exit_policy=platform，跳过普通闲聊退出词。audio_mode 和 language 是建议，实际音频以 tts.start.output 为准，按轮恢复。card 只含当前题面，120 秒或退出即清空。旧终端收到兼容的 study 标记。未验证 ESP32 的特定固件行为。
- 新 QQ 使用 /runtime/qq，POST 发送 chat、id、text、active，由已配对私聊适配器设置 Bearer 认证。只在明确 unclaimed 时走原家庭流程。旧 /study/qq 只接受 STUDY_TOKEN 并限英语应用。旧令牌即使发送到新路径也只保留原学习权限。新旧密钥相同时不授予新权限。网关与 Hermes 需使用一致的新令牌和私聊白名单。发送失败只缓存回复 60 秒。QQ 适配器在本地 SQLite 记录消息 ID 24 小时，重启后在此期间不会重放原写入。网关内另有 512 条、15 分钟的应用回执缓存。

## 感知和主动服务

参照 [xiaoqi.example.yaml](../deploy/voice-gateway/xiaoqi.example.yaml)，把 xiaoqi 节合入测试网关 YAML。所有示例源和订阅默认关闭。添加 HA 光照只需复制 room 项，修改 name、实体、URL、kind、scope 和字段映射。只读凭据放在 token_env 指向的环境变量，固定 GET 地址不接受用户拼接，不跟随重定向。切勿将家庭档案作为外部请求参数。

- `ha` 校验实体 ID，unavailable 和 unknown 变为离线。weather、traffic、bulletin 和 json 接受单个 JSON 对象或数组，items 可定位嵌套数组，fields 将供应商字段映射到应用字段。示例路况可返回 `{"id":"work","duration":48,"revision":1}`。预警、公告可带 link、observed_at、effective_at、expires_at、revision 和 quality。时间用 Unix 秒或带时区的 ISO 8601，撤销用同 id、更高 revision 和 quality=withdrawn。
- Hub.snapshot 只拉取获准的 kind 与 scope。interval 为 0 只按需读取，minimum 为最短刷新间隔，轮询可配置 window。多来源冲突保留出处，失效不作为正常状态。HTTP 响应视作完整快照，缺项离线，推送按增量处理，断线时标记离线。member/成员ID/… 范围只准本人私聊查询，名单必须是数组。runtime 是保留来源名。单个 JSON 响应最多 1 MiB、128 条，进程只保留 2048 个最新键。只处理结构化视觉结果，检测到人不会认定成员。
- 受信宿主用 hub.subscribe(scopes, kinds) 拿有界队列，用 unsubscribe 释放。自定义推送源实现 subscribe(cursor)。[可运行示例](../deploy/voice-gateway/tests/test_source_example.py) 展示在场事件。只允许从宿主传入已授权的范围。需新供应商协议时在 perception/http.py 的 SOURCES 注册适配器。家庭应用没有全屋数据访问权。
- 业务事件在清单 emits 中声明，Reply.events 提交最小数据。当前内置结课事件通过成员映射进入 Hub。后台规则只向 mock 收件箱交付，受限模式需显式许可，例如 `{"kind":"notify","target":"inbox","params":{"member":"parent","rule":"early"}}`。用 [模拟时钟测试](../deploy/voice-gateway/tests/test_proactive.py) 检查去重、修订、隐私和占用。新增订阅者不必改语音路由。更多边界见[授权说明](v2-actions.md)。
