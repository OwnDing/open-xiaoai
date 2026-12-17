# 小七 v2 开发计划与进度

先读[架构与接口约定](home-assistant-architecture.md)、[英语 MVP 使用说明](../deploy/voice-gateway/STUDY.md)与[英语设计及验收](study-companion-plan.md)。本文件是跨会话的工作记录。架构文档定义目标，遇到基线行为与目标不一致时，先写回归测试并记录差异。

## 当前状态

- 基线已准备。GitHub `OwnDing/open-xiaoai` 的 `v1` 标记 `7fcce9e`，`v2` 已包含英语 MVP `9ee4d4c`。勿重复合并英语分支。不要使用同名的 `upstream/v2`。
- 以勾选项和下方阶段日志为准。英语语音入口按原有配置默认关闭。当前仓库的声纹客户端与另一个本地分支的完整服务要区分。
- 每阶段完成后勾选并追加记录，包含涉及路径、可复现命令、结果与跳过原因、兼容性变化、剩余风险、下一步。用 `git log` 定位相应提交。未完成时写明可继续的最小步骤。自动测试、真实设备和线上验证分别记录。

## 实施顺序

- [x] **P0 固定现状。** 在 `v2` 核对工作区和祖先提交。先运行下方基线测试，记录已有失败。用替身捕获家庭 provider、场景、音乐、HA 写入、QQ 发送和记忆写入次数。覆盖普通开灯、场景加尾句、翻译、课内控家措辞、超时、打断和退出。记录首音测量方法与可用基线。
- [x] **P1 最小运行时和英语迁移。** 从 `deploy/voice-gateway/gateway/runtime/` 开始，纯 Python 包隔离终端与模型依赖。实现 Turn、Reply、InteractionProfile、Activity、注册表、会话路由、取消和 Observation 契约。先做“开始英语 → 答题 → 退出 → 普通控家”的完整路径。复用 study 引擎和数据库，保留 CLI、复习进度、报告、黑板、双语流式播放和旧配置。先由协议适配器兼容老终端，逐步移除 DeviceSession 的学习专属状态。禁用应用和重连后无残留，学习异常不得回落到家庭控制。
- [x] **P2 多入口和第二应用。** 新终端按通用收音、播放、退出参数工作，QQ 对已配对私聊使用统一路由。验证入口失败、并发、重复消息与重试。随后单独新增三题数学口算应用，支持短答、提示、恢复、计分和退出。检查该应用提交的 diff，除应用目录、注册配置和测试外，核心、终端和 Hermes 都不增加口算判断。若必须改公共接口，先单独修复和验证，再重新验收。
- [x] **P3 感知与家庭成员。** 统一成员 ID、会话来源、说话人证据和设备范围。按需移植本地声纹分支，优先使用合成证据。按架构文档实现快照、事件、缓存和失效。交付 HA 传感器映射、天气、交通、新闻公告四类只读适配器及脱敏配置例子，可用本地模拟 HTTP 源复现。证明声纹迟到、传感器离线、外部请求超时不会影响普通指令。禁止从姓名、上一轮或文章内容取得执行权限。
- [x] **P4 动作授权。** 逐项列出所有能写设备或发送信息的路径，记录已迁移和仍可直连的路径。用结构化动作、可信上下文、策略、去重和执行回执覆盖快捷口令、Hermes、MCP、QQ、通知、场景和定时任务。测试拒绝、确认、撤权、嵌套场景、两人并发及结果未知。身份链路缺失时限制敏感操作，仍有旁路时明确标注未完成。
- [ ] **P5 主动服务。** 复用 HA、cron 和轻量订阅。实现通勤提醒案例、家庭传感器变化提醒和学习完成事件，验证无人发话也能触发。测试重发、撤销、过期、隐私、免打扰以及应用占用。只发往模拟接收器。给出增加新数据源和订阅者的最小开发示例。
- [ ] **P6 综合验收与交付。** 跑完整回归、故障注入与多房间隔离用例。整理配置、升级与回退步骤、插件作者指南、性能对比、真机待测清单。标明哪些数据源仅在模拟服务上验证。可视化管理后台作为后续独立产品需求，等接口稳定后再定范围。

## 基线命令

各行从仓库根目录独立执行，使用项目匹配的隔离环境。先检查依赖、模型及是否存在真实服务配置。默认使用临时数据库和模拟端点，避免直接命中家庭设备。

```sh
git status --short --branch
git merge-base --is-ancestor 9ee4d4c HEAD
(cd deploy/voice-gateway && python -m unittest discover -s tests)
(cd deploy/hermes && python -m unittest discover -s . -p 'test_*.py')
(cd deploy/hermes/xiaozhi-provider && python -m unittest discover -s .)
(cd deploy/hermes/profile/mcp && python -m unittest discover -s .)
(cd examples/xiaozhi && CLI=true python -m unittest discover -s tests)
(cd examples/voice-terminal && python -m pytest -q)
```

检查测试发现数量，零用例不能判为通过。小爱测试可能需要已构建的 Rust 扩展和 Silero 模型。没有真实终端的环境可先完成模拟验证，单列待实测的英文首音、长停顿、打断、退出、恢复原生播放和端到端延迟。不得把模拟性能当成设备实测结果。

## 新会话启动指令

> 在 OwnDing/open-xiaoai 的 v2 分支直接实现小七家庭智能平台。先读 docs/home-assistant-architecture.md 和 docs/v2-development.md，检查 Git 及进度，从首个未完成项开始，按 P0–P6 连续开发、测试并更新进度，别停在方案或等逐阶段确认。保留 Hermes、HA 和现有语音链路，先将已有英语 MVP 迁为首个 Activity，再用口算证明可扩展性。完成家庭传感器、声纹、天气、交通和新闻公告的感知接入、统一动作授权和主动服务。按阶段本地提交，保护已有改动，保持 main 和 v1 不变。默认用模拟数据和本地替身，不操作真实家庭设备、不录音、不发送消息、不部署。遇到外部依赖时先推进可独立完成的工作，最后报告真实测试结果、待验证事项和回退办法。

### P0 · 2026-12-17

- 在干净的 v2 3f64bec 上核验 v1^{} = main = 7fcce9e，9ee4d4c 是祖先。Python 3.12 临时 venv，安装网关 requirements、pytest、requests、livekit、soxr、sounddevice、onnxruntime、pypinyin、sentencepiece、mcp，CLI=true。小爱用已有 target/debug/libopen_xiaoai_server.dylib 作为 open_xiaoai_server.so，临时链接 silero-vad 包内模型。终端和网关共用 sherpa-onnx 1.13.8，未验证终端锁定版本。
- 上面六组按顺序 26 / 13 / 96 / 110 / 137 / 50 通过，未设 VT_BACKEND_URL 跳过 6。新增网关 -k side_effects 通过，载入实际 provider，替换场景、音乐、模型工具流、通知和历史写入，课内、翻译、注入超时均零调用，正常三轮场景一次、模拟 HA 两次。QQ 回退和打断另有基线测试。
- 网关目录 LOG_LEVEL=WARNING python tests/bench_turn.py。回环 WS 发送合成 Opus，替身 ASR、模型、TTS，预热一轮后 30 轮，listen.stop 到首个二进制包及 abort 到 tts.stop，P50/P95 毫秒。关闭、即时、慢 100ms 声纹分别 1.12/1.27、1.12/2.47、105.86/107.00，打断 0.15/0.18、0.15/0.38、0.47/0.65，进程峰值 62.15 MB。慢识别确实阻塞。真机还须量 VAD 尾静音到实际扬声器首音。
- 待 P1 拆除连接上的应用状态，处理复合退出。P2 修复 QQ provider 异常后可能重复执行。未连接家庭系统。

### P1 · 2026-12-17

- gateway/runtime 提供只读 Turn、Reply、InteractionProfile、Observation、声明式注册、独占路由、按会话串行化和带代际检查的过期清理。Activity 统一 handle(turn, state)，首次 state=None，close 释放绑定。英语适配器复用 Service、引擎和库表，网关只负责通用分段流式音频和兼容消息。退出学习加尾句整轮消费，禁用时保留入口。关闭应用前应结束会话。
- 网关基线命令 32 通过，含冲突、加载失败、超时、打断、双房间、重连和旧计时器测试。旧配置继续使用，默认禁用时明确教学口令也不转控家。CLI 未改。真机音色及多语言识别未测。
- P2 将 QQ 统一接入，补通用卡片及终端参数，然后独立提交第二个应用。

### P2 · 2026-12-17

- 2bda350 提供通用 session_mode、exclusive、题卡、旧消息兼容、配置加载及 /runtime/qq（兼容 /study/qq）。QQ 只在明确未接管时转家庭，SQLite 保留一天消息 ID 和活动标记，失败重发只补回复，进程重启后宁可提示核实也不重放未知操作。缺失消息 ID 拒绝执行。先更新网关再更新 QQ。
- cfe1ae6 的 git diff --name-only cfe1ae6^ cfe1ae6 仅含 apps/arithmetic、apps/installed.json、tests/test_arithmetic.py。三题加减、中文与数字短答、提示、计分、暂停、重启续练和重复消息测试通过，按渠道及端点隔离，公共音箱共享非私密进度。
- 六组 34 / 14 / 96 / 110 / 137 / 51 通过，6 项在线跳过。配置范例见后续指南。无真机、真实 QQ；下一步 P3 接入按轮身份和独立感知。

### P3 · 2026-12-17

- gateway/runtime/identity.py、perception 和 xiaoqi.example.yaml 接入成员、监护、设备范围、按来源的限频退避、查询/订阅、撤销、时效与脱敏配置。参考 feat/voiceprint c35b1b1 的 Decision.summary、fresh 和 voice_short 判定，沿用可选识别 HTTP，拒绝 carried，不合并旧会话继承、录音保存、模板编辑、权限插件。启用成员后，私人报告只给档案绑定且是本人或监护人的私聊，公共语音要求 share_home。
- 网关 39 通过，test_perception 本地 aiohttp 随机端口模拟 HA、天气、路况、公告，断网/离线/超时/乱序/冲突/过期/权限及注入文本均覆盖。视觉只接结构化在场事件，不做人脸识别。普通命令不等声纹，选档预算 120ms，同 P0 首包关闭 1.11/1.21、即时 1.12/1.16、慢 1.12/1.40ms。未用真实声纹、外部 API 或传感器。
- 下一步 P4 收拢出站写路径，重点是独立 Hermes 进程没有可靠的用户上下文。

### P4 · 2026-12-17

- [写路径清单及受限模式](v2-actions.md)。共享模块放在已同时挂入 provider、网关和 Hermes 的 home_rules 下，独立进程无法可靠归属人的请求只能执行公共动作。受限 profile 关闭内置直接 HA、自由 cron 和网页工具，用受控 MCP、已配对私聊精确确认及重新验权的定时模板。兼容模式保留原功能。
- 六组 45 / 14 / 96 / 111 / 137 / 51 通过，在线跳过 6。模拟拒绝、授权、撤权、参数替换、嵌套场景变化、两人并发、超时未知、定时重启及实际适配器零出站验证通过。离线生成受限 YAML 成功。
- **本勾选只指代码与本地模拟。全局强制授权未完成验收**。旧配置、外部自动化、独立报警、生产凭证和实际 Hermes 工具列表未切换或验证。上线前需核对服务端权限和网络隔离；不得宣称已完成全屋声纹授权。下一步 P5 模拟通知。
