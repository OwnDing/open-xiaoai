# v2 本地验收、升级与回退

当前交付针对本地测试和模拟集成。没有部署到家庭系统。没有主动录音、注册声纹、调用真实家庭设备、发送家庭消息或验证真实家庭成员的体验。

## 复验

[离线体验](v2-plugins.md)只依赖 aiohttp 和 httpx。运行完整回归还需要 libopus、已构建的小爱 Rust 扩展，以及 Silero VAD。以下命令从仓库根目录执行。这里使用同一 Python 3.12 测试环境，不等同于终端锁文件、Linux 镜像或生产模型的验证。

```sh
python3.12 -m venv /tmp/xq-v2-env
source /tmp/xq-v2-env/bin/activate
python -m pip install -r deploy/voice-gateway/requirements.txt pytest ruff requests soxr sounddevice onnxruntime livekit pypinyin sentencepiece mcp
python -m pip install --no-deps silero-vad
bash scripts/verify-v2.sh
docker compose -f deploy/voice-gateway/docker-compose.yml config -q
docker compose -f deploy/hermes/docker-compose.yml config --no-env-resolution -q
```

验证脚本在临时 HOME 清除部署变量并禁用线上用例，测试使用回环 HTTP、WebSocket、合成 Opus、内存或临时 SQLite 和替身。小爱复用本机 examples/xiaozhi/target/debug/libopen_xiaoai_server.dylib，其他环境请在相应 Python 环境安装该项目的扩展。可用 SILERO_MODEL 指向已下载的绝对路径。脚本不会运行 live_smoke、部署脚本或实际终端。Compose 检查只解析配置。不要在已有生产配置的 shell 中单独运行体验以外的调试入口。

| 2026-12-17 本地测试 | 通过 | 证据 |
|---|---:|---|
| Voice Gateway、Runtime、应用、感知、动作和主动服务 | 84 | 双房间真实回环 WebSocket 与模拟家长 HTTP 同时进行。真实 provider 配模拟工具流。应用错误、声纹迟到、断线、过期、占用、通知撤销、确认替换和撤权 |
| Hermes QQ 与设备表 | 17 | 插件注册、配对、断网、回复失败与去重 |
| Hermes provider | 101 | 场景加尾句、音乐、承诺校验、教学隔离 |
| MCP | 111 | 家庭规则、脚本、历史、电视和音乐。另有受限配置下真实工具函数配假网络的冒烟断言 |
| 小爱桥接 | 138 | VAD、打断、音频、旧协议兼容与恢复 |
| PC 语音终端 | 53 | 收音范围、单轮退出和音频。因未设置 VT_BACKEND_URL 跳过 6 项 |
| 教程安装 | 1 | 将 [插件文档](v2-plugins.md) 的代码、清单和测试抽取到临时目录，直接通过发现和运行 |

第二轮审查后六组共 504 项通过，另有教程 1 项通过，合计 505 项。原有英语 14 天课程和复习走模拟时间，未验证学习效果。口算业务提交 `git diff --name-only cfe1ae6^ cfe1ae6` 只有应用目录、清单和测试。未合并 feat/voiceprint，使用兼容接口的合成证据验证时效和范围，识别准确率未知。天气、交通、公告和 HA 实体只测本地 JSON 源；视觉只测结构化在场事件。示例配置及新订阅默认关闭。

## 回环性能

在同一台 Mac 上，网关目录执行 `LOG_LEVEL=WARNING python tests/bench_turn.py`。每组预热一次再测 30 次。单位为毫秒，依次为 P50 / P95。起点为发送 listen.stop，终点为客户端收到首个二进制音频包。打断从首包后发 abort 到接收 tts.stop。峰值 RSS 来自同一进程累计值。

| 声纹替身 | P0 首包 | 复审首包 | P0 打断 | 复审打断 |
|---|---|---|---|---|
| 关闭 | 1.12 / 1.27 | 1.13 / 1.28 | 0.15 / 0.18 | 0.15 / 0.17 |
| 即时 | 1.12 / 2.47 | 1.13 / 1.22 | 0.15 / 0.38 | 0.15 / 0.17 |
| 延迟 100 ms | 105.86 / 107.00 | 1.13 / 1.20 | 0.47 / 0.65 | 0.15 / 0.17 |

峰值约从 62.15 MB 到 64.70 MB。慢声纹已移出普通开灯等待路径。选档最多额外等 120 ms。测试不含真实 VAD、传输、模型、合成服务和扬声器缓冲，毫秒级波动不能当作硬件加速结论。另用 2 秒慢识别替身验证有界等待及下一轮文字输入不继承身份。

## 获准后才进行的升级

1. 固定当前工作版本、镜像、终端、网关 YAML、环境变量、Hermes profile 和既有脚本清单。用 SQLite backup API，或停写后备份数据库及 WAL。先在隔离副本确认能恢复，避免在生产目录执行覆盖型 install.sh。英语数据库格式和课程编号未变化。口算、QQ 消息去重和定时槽位使用独立文件。
2. 先在隔离网关挂载当前版本的 hermes-provider 和 home-rules 目录，必须包含 xq_actions.py。保留已有 ASR、LLM、设备、音频配置。按 [STUDY.md](../deploy/voice-gateway/STUDY.md) 接旧英语。按 [插件指南](v2-plugins.md) 依次开启单设备应用、成员和只读来源。不要把示例地址当作实际服务。/status 可核对应用状态、活动数、来源数和模拟通知计数。
3. 先升级网关，再升级桥接、PC 和 QQ。未协商通用协议的客户端仍收到旧标记。绑定 QQ 时，两侧同时设置独立 XIAOQI_TOKEN 及逗号分隔的 XIAOQI_QQ_CHATS，保持配对、账号和成员映射一致。未启用新令牌时，旧英语可沿用 STUDY_TOKEN、STUDY_QQ_CHATS。新旧令牌需独立。分批迁移时旧名单继续走英语专用路径，两个名单都包含的聊天以新配置为准。申请敏感操作必须显式启用新令牌及名单。
4. 按[写路径审计](v2-actions.md)单独验收受限配置。启用前按[网关说明](../deploy/voice-gateway/README.md)配齐 XIAOQI_DEVICE_TOKENS，并分别验证各设备凭据。确认在用实例真实加载了受限工具列表，公共操作逐项列入策略，受限凭据不对通用 Agent 开放。旧直连能力和受控替代不得并行生效。旧配置兼容和全局强制授权分别验收。网关初始按旧配置运行并不提供全局强制授权。
5. 只有另行授权后，才安排一个房间的真机灰度。分别验证普通对话、开关设备、场景加尾句、音乐与电视、打断、双语第一句、长停顿、Goodbye、断网重连、原生播音恢复、真实 QQ 配对及私密接收人。记录尾静音、ASR、模型、TTS、首音和打断三组 P50/P95。声纹录入、识别、留样分别取得同意；未获准前保持关闭。
6. 独立核实外部源字段、时区、撤销、配额、传感器离线、同名目标及多房间输出。主动服务仅有模拟收件箱，正式渠道需要新增经授权的接收器与真实送达验收。保留已有独立报警通道。视觉管理后台、插件市场和用户安装的第三方代码隔离不在此轮。

## 回退

先暂停新定时任务与订阅，结束独占会话，核查已发出但结果未知的动作。单插件回退只关闭 enabled 并重启，保留数据库；英语先停 QQ 绑定与共享查询，再清空 STUDY_DB 配置。整套回退时先切回匹配的 QQ、终端和网关配置，恢复已验证的镜像与 profile 副本。需要保留英语 MVP 时参考 3f64bec，回稳定版时参考 v1 的 7fcce9e，不移动 main、v1 或复写 v2 历史。受限写入故障应保持关闭，撤回敏感凭据，不以恢复无限制工具应急。回退后核对去重记录、学习进度、只读查询和公共操作，再决定是否重新开放。
