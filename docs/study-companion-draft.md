# 家庭陪伴学习与教师互动方案

日期：2026-12-05（Asia/Shanghai）

状态：方案设计（尚未修改代码）。本方案面向 `open-xiaoai`（小七家庭 AI 智能管家）的当前架构——内置轻量语音网关（`deploy/voice-gateway`）、Hermes Agent（`deploy/hermes`）、Home Assistant、小爱桥接（`examples/xiaozhi`）、电脑语音终端（`examples/voice-terminal`）、客厅电视助手（`deploy/tv-helper`）与 QQ 机器人（`qqbot` + `qq_guard`），在不破坏现有控家稳定性与低延迟的前提下，新增面向**全家人（大人 + 孩子）**、**全设备可用**的陪伴学习与教师互动能力。

---

## 1. 目标、对象与设计原则

### 1.1 目标与使用人群

| 学习者角色 | 典型水平 / 场景 | 互动风格与策略 |
| --- | --- | --- |
| **儿童 / 启蒙（学龄前～小学低年级）** | 英文词汇启蒙、简单对话、绘本故事、古诗背诵、十万个为什么、口算闯关 | 语速偏慢（`-15% ~ -20%`）、短句（每次 1～2 句）、高正向鼓励、闯关积分、严控内容安全 |
| **青少年 / K12（小学高年级～中学）** | 课本单词听写与复习、情景口语、课文/知识点费曼复述、数理/语文启发式答疑 | **苏格拉底式引导（绝不直接给作业答案）**、错题归档、番茄钟专注、向家长 QQ 推送学习小结 |
| **成人（家长 / 自学者）** | 日常与职场英语口语、高频地道表达润色、词库间隔重复、费曼输出检验技术/阅读理解 | 正常或偏快语速（`+0%`）、直给核心表达修正与地道替换、支持多轮深入追问、支持 QQ 复习卡片 |

### 1.2 设备覆盖范围（不限设备，各取所长）

所有已接入小七的交互入口都可以直接学习，并共享同一套学习档案与进度：

- **书房 / 各房间语音终端**（蓝牙 / USB 音箱，走 `server_audio`）：主力语音学习入口，天然支持流式 Edge 多语种与变速朗读。
- **客厅小爱音箱**（LX06 / OH2P，默认 `native_xiaomi`）：日常控家保持小爱原生音色；进入英语学习轮次时**单轮无缝切到服务端 Edge 英文音频流**，兼顾日常体验与纯正英语发音，并保留中途打断。
- **ESP32 小智语音硬件**：走标准小智 WebSocket `server_audio`，零固件改动即可获得双语朗读与全部学习能力。
- **手机 / 电脑 QQ 私聊**：出门在外随时文字练口语/语法润色、导入单词表/课文、查看拼写与学习日报；家长可用 QQ 布置家庭学习任务。
- **客厅 TCL 电视**（可选视觉增强）：通过现有 `tv-helper` 打开局域网极简“小七黑板”网页，把纯语音说不清的单词拼写、音标、例句、双语字幕或解题步骤投到大屏。

### 1.3 架构设计原则（沿用本项目实践）

1. **零污染主链路**：日常控家、查设备历史、播音乐、看电视的延迟和防幻觉护栏不受影响；学习提示词通过 Hermes `skills` 按需加载，不常驻基础系统提示词。
2. **状态与算术交给确定性代码**：沿用 `home_rules` / `home_history` 的思路，词汇复习曲线（SM-2）、当前课次/题号、得分、错词本全部由本地 SQLite MCP 服务（`study_coach`）管理，不依赖无思考语音模型凭聊天记录推算。
3. **本地优先、轻量省内存**：运行在现有 mini PC（Intel N100）上，SQLite + 纯 Python MCP + 可选静态黑板页，新增常驻内存控制在 50 MB 以内，不引入重型数据库或 PyTorch 依赖。
4. **优雅降级**：断网时 Edge 英文 TTS 自动回退离线提示或文字模式；无 `voiceprint` 声纹服务时可通过语音口令或房间默认档案切换学习者；电视未开时所有任务均支持纯语音独立完成。

---

## 2. 核心场景与交互设计

### 2.1 模块 A：英语陪伴学习（`english-coach`）

| 子模式 | 适用人群 | 交互流程 | 关键能力 |
| --- | --- | --- | --- |
| **情景口语对练**（`roleplay`） | 成人 / 青少年 / 儿童 | 选定主题（点餐、问路、校园介绍、旅游入住、职场站会等）→ 小七扮演对方发起简短自然对话 → 每次 1～2 句英文 + 必要时一句简短鼓励/地道表达微调 | 支持随时说“慢一点”“再说一遍”“用中文解释一下”“这句英语怎么说” |
| **间隔重复背词 / 听写**（`vocab`） | 全年龄 | 按 SM-2 曲线拉取今日到期词 + 新词 → 支持英译中、中译英、拼写（拼字母）与场景造句四种题型 → 答错立刻给记忆锚点并写入错词本 | 可由家长/自己提前通过 QQ 发送单词表导入，也可按内置分级词库（小学/初中/CET/日常口语）自动推进 |
| **磨耳朵 & 理解问答**（`listening`） | 儿童 / 成人 | 用慢速或标准英文讲 3～5 句分级小故事/短新闻（或复用 `xiaoqi_music` 播放本地分级英语音频）→ 听完后提 2～3 个循序渐进的问题 | 支持单句复读、关键词中文解释、用自己的话复述 |
| **日常碎片段打卡**（`daily_spark`） | 全年龄 | 每天 3～5 分钟微任务：3 个复习词 + 1 个高频句型造句 + 1 轮情景小对话 | 降低坚持门槛，配合定时提醒形成每日习惯 |

**典型对话示例（儿童与成人对比）**：

```text
【儿童 · 书房终端】
孩子：你好小七，我要学英语，今天复习单词。
小七：好呀小明！今天有五个老朋友要见你。第一个词：apple，是什么意思呀？（慢速英文）
孩子：苹果！
小七：答对啦！那你能用 apple 造一个句子吗？比如“我喜欢吃苹果”。
孩子：I like... uh... eat apple.
小七：意思完全对，真棒！如果说得更地道一点，可以说 I like eating apples，或者 I like apples。你跟我读一遍：I like apples.
孩子：I like apples.
小七：太标准啦！积一分，下一个词……

【成人 · 客厅小爱（本轮自动切 Edge 英文流）】
你：小七，来五分钟咖啡店点单英语对话，全英文，最后再集中纠错。
小七：Sure! Welcome to Bean House. What can I get for you today?
你：Hi, I want a iced latte, less sugar, and take away.
小七：Got it, one iced latte with less sugar to go. Would you like any pastry with that?
……（对话结束）
你：退出学习，总结一下。
小七：刚才练了四分钟。有三处可以更地道：第一，点单用 I'd like 比 I want 更礼貌；第二，a iced latte 要说 an iced latte；第三，外带用 to go 或 for takeaway 更自然。小结已经发到你 QQ 了。
```

### 2.2 模块 B：教师互动与启发教学（`teacher-tutor`）

| 子模式 | 适用人群 | 核心教学法 | 交互机制 |
| --- | --- | --- | --- |
| **苏格拉底启发答疑**（`socratic`） | K12 / 成人 | **严禁一步透底**，最多拆成 3 步引导 | 遇到“这道题怎么做/为什么会这样”：先确认已知条件 → 给一个类比或前置小问题 → 引导学习者说出关键一步 → 共同验证并总结方法 |
| **费曼反转课堂**（`feynman`） | K12 / 成人 | **人当老师，小七当学生** | 学习者讲今天学的知识点（如“光合作用”“勾股定理”“什么是递归”）→ 小七听完后故意提出 1～2 个直击盲区的追问（如“那晚上没有太阳植物怎么办？”）→ 最后由小七复述并点评讲得最清楚和待补充的点 |
| **背诵与抽查陪练**（`recite`） | 儿童 / K12 | **卡壳渐进提示** | 背古诗、英语短文、历史年代或知识点：整段背诵或逐句接龙；停顿卡壳或说“提示一下”时，只给下一句的前 2 个字，不整句念出 |
| **口算 / 百科 / 飞花令闯关**（`quiz`） | 儿童 / 亲子 | **低延迟短回合抢答** | 支持指定年级口算（由 MCP 程序精确出题和判题，绝不让大模型心算！）、古诗飞花令、科学趣味问答，支持亲子双人轮流积分 |

### 2.3 模块 C：学习习惯与家庭环境联动

- **专注番茄钟（`focus`）**：说“我要写作业/学习 25 分钟”→ 通过 Home Assistant 打开书房主灯/台灯、可选暂停客厅音乐或提醒勿扰；25 分钟到点通过 `voice-gateway` 的 `POST /announce` 在对应房间播报休息提醒。
- **每日复习提醒**：通过 Hermes `cronjob_manage` 建立每日任务，先调 `study_summary(scope="due")` 查当日待复习词数；若有待复习项则在设定时间（避开勿扰时段）温和提醒，已学完则不打扰。
- **物理辅助开关（可选零成本增强）**：家里已有接入 Home Assistant 的 Aqara 开关，可在书桌旁用现有 `home_rules` 联动或简单 webhook 绑定：单击 = “再读一遍”，双击 = “给个提示”。

---

## 3. 总体架构与全设备协同

### 3.1 系统数据流

```text
【全设备交互入口】                                     【mini PC 家庭大脑】
客厅小爱 ⇄ 小爱桥接（日常 native / 英语单轮 Opus 流）──┐
书房/各屋音箱 ⇄ 电脑语音终端（Edge 双语+慢速+宽 VAD）──┼⇄ voice-gateway（:18000 / :18003）
ESP32 语音硬件 ────────────────────────────────────────┘    ├─ 本地 SenseVoice ASR + 可选 voiceprint
                                                            ├─ 动态会话模式 /session/mode（TTS音色/语速/VAD/退出词）
手机/电脑 QQ ⇄ qq_guard（导入词表 / 文字练习 / 收日报）──┐  ├─ 复用 hermes.py（学习模式下豁免控家护栏与英文吞字）
                                                        │  └─ 主动播报 POST /announce
                                                        ▼
                                                  Hermes Agent（:8642）
                                                    ├─ Skills（按需加载）：english-coach / teacher-tutor
                                                    ├─ MCP study_coach（SQLite 持久化：档案/词库SM-2/会话/错题）
                                                    ├─ 可选：强推理模型（仅重逻辑解题校验与学习日报）
                                                    ├─ 现有：Home Assistant（书房灯/专注联动）+ cronjob
                                                    └─ 现有：qqbot / webhook（定时与课后推送学习日报）
                                                            │
                                                            ▼（可选视觉增强 · P3）
                                              本地“小七黑板”网页（:18120）
                                                └─ 经现有 tv_control + tv-helper 在客厅 TCL 电视打开
```

### 3.2 五类设备的差异化适配策略

| 设备 / 入口 | 音频与展示通道 | 本方案新增能力 | 关键约束与处理 |
| --- | --- | --- | --- |
| **书房等电脑语音终端** | WebSocket + 服务端 `EdgeStreamTTS`（Opus 24k） | 动态切换多语种/英语音色与慢速；学习模式下放宽 VAD 尾静音与空闲超时；屏蔽英文退出词 | 蓝牙小黑胶 8 kHz 窄带麦识英文短词弱于 USB 麦，文档标注推荐 USB 麦；8 kHz 下英文词库抽查配合宽容匹配 |
| **客厅小爱音箱** | 默认 `native_xiaomi`；**英语学习轮次按轮切 `server_audio`** | 保留日常小爱原生音色 + 中途打断；英语轮次由 `voice-gateway` 下发 `"output": "server_audio"` 标记，走桥接已就绪的 24 kHz Opus 通道播放 Edge 英文 | 见 6.3 节：桥接 `server.rs` 与 `codec.py` 已初始化 24 kHz 播放流，只需在 `xiaozhi.py` 支持单轮输出模式覆盖 |
| **ESP32 语音硬件** | WebSocket + 服务端 `EdgeStreamTTS`（Opus 24k） | 自动获得多语种音色、慢速朗读、所有学习技能 | 固件不认识新增的 `session_mode` 控制消息，按协议自动忽略，不影响正常对话 |
| **QQ 私聊** | `qq_guard` → Hermes API + `webhook` 主动推送 | 随时文字练英语/写作润色；**发词表直接入库**；**课后/每晚自动收学习日报**；家长远程布置学习任务 | QQ 输出为纯文本（`markdown_support: false`），日报采用简洁清晰的分段排版，不用 Markdown 符号 |
| **客厅 TCL 电视** | 现有 `tv_control` + `tv-helper` + BrowseHere | 展示单词卡（拼写/音标/释义/例句）、双语对话字幕、解题步骤、积分榜 | 不安装新 APK（绕开 TCL `FreezeManager` 冻结与 ADB 安装拦截），直接打开 mini PC 本地网页 |

---

## 4. 状态层设计：MCP 服务 `study_coach`

沿用 `deploy/hermes/profile/mcp/home_rules` 与 `home_history` 的架构方式，在 `deploy/hermes/profile/mcp/study_coach/` 新增独立 stdio MCP 服务，持久化数据库存放在 Hermes 卷 `/opt/data/study_coach.db`（WAL 模式）。

### 4.1 SQLite 数据表设计

```sql
-- 1. 学习者档案（大人、小孩各自独立）
CREATE TABLE learners (
    id              TEXT PRIMARY KEY,          -- 如 'dad', 'mom', 'xiaoming'
    display_name    TEXT NOT NULL,             -- 显示名，如 '小明'
    role            TEXT NOT NULL,             -- 'child' | 'teen' | 'adult'
    grade_or_level  TEXT DEFAULT '',           -- 如 '小学三年级' / 'CET-6' / '日常口语A2'
    voiceprint_name TEXT DEFAULT '',           -- 可选：绑定 voiceprint 成员名
    default_room    TEXT DEFAULT '',           -- 可选：房间默认学习者（如 '儿童房'）
    tts_rate        TEXT DEFAULT '+0%',        -- 偏好语速：儿童 '-15%'，成人 '+0%'
    english_ratio   TEXT DEFAULT 'bilingual',  -- 'zh_heavy' | 'bilingual' | 'en_only'
    daily_goal_min  INTEGER DEFAULT 10,
    streak_days     INTEGER DEFAULT 0,
    total_points    INTEGER DEFAULT 0,
    notify_qq       INTEGER DEFAULT 1,         -- 课后是否推送 QQ 日报
    created_at      TEXT NOT NULL
);

-- 2. 词库与间隔重复进度（SM-2 算法）
CREATE TABLE vocab_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    learner_id      TEXT NOT NULL REFERENCES learners(id),
    deck            TEXT NOT NULL DEFAULT 'default', -- 如 '小学三年级Unit3' / '职场高频'
    word            TEXT NOT NULL,
    phonetic        TEXT DEFAULT '',
    meaning_zh      TEXT NOT NULL,
    example_en      TEXT DEFAULT '',
    ease_factor     REAL NOT NULL DEFAULT 2.5,
    interval_days   INTEGER NOT NULL DEFAULT 0,
    repetitions     INTEGER NOT NULL DEFAULT 0,
    due_at          TEXT NOT NULL,             -- 下次复习时间（ISO8601）
    wrong_count     INTEGER NOT NULL DEFAULT 0,
    last_reviewed   TEXT DEFAULT '',
    UNIQUE(learner_id, deck, word)
);

-- 3. 学习会话与确定性状态机（同一设备/聊天同时仅 1 个活跃会话）
CREATE TABLE study_sessions (
    id              TEXT PRIMARY KEY,
    learner_id      TEXT NOT NULL REFERENCES learners(id),
    channel         TEXT NOT NULL,             -- 'voice' | 'qq'
    device_id       TEXT DEFAULT '',
    room            TEXT DEFAULT '',
    subject         TEXT NOT NULL,             -- 'english' | 'math' | 'chinese' | 'science' | 'general'
    mode            TEXT NOT NULL,             -- 'roleplay'|'vocab'|'listening'|'socratic'|'feynman'|'recite'|'quiz'
    topic           TEXT DEFAULT '',           -- 如 '咖啡店点单' / 'Unit3' / '静夜思'
    status          TEXT NOT NULL DEFAULT 'active', -- 'active' | 'ended'
    state_json      TEXT NOT NULL DEFAULT '{}',-- 当前题号、待测词队列、算术标准答案、提示次数、得分
    started_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    ended_at        TEXT DEFAULT ''
);

-- 4. 错题本 / 表达改进笔记
CREATE TABLE mistake_notes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    learner_id      TEXT NOT NULL REFERENCES learners(id),
    session_id      TEXT REFERENCES study_sessions(id),
    category        TEXT NOT NULL,             -- 'vocab' | 'grammar' | 'expression' | 'math' | 'recite'
    prompt_text     TEXT NOT NULL,             -- 原题 / 原句
    user_answer     TEXT DEFAULT '',           -- 学习者原回答
    better_answer   TEXT NOT NULL,             -- 正确解 / 更地道表达
    note_zh         TEXT DEFAULT '',           -- 一句话中文要点
    mastered        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);

-- 5. 家长/个人布置的待完成任务
CREATE TABLE study_assignments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    learner_id      TEXT NOT NULL REFERENCES learners(id),
    title           TEXT NOT NULL,             -- 如 '复习 Unit 3 的 10 个单词'
    subject         TEXT NOT NULL,
    mode            TEXT NOT NULL,
    payload_json    TEXT DEFAULT '{}',         -- 关联 deck、词数、篇目等
    due_date        TEXT DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'pending', -- 'pending' | 'done'
    created_by      TEXT DEFAULT 'qq',
    created_at      TEXT NOT NULL
);
```

### 4.2 精简 MCP 工具接口（共 6 个，避免 schema 膨胀）

所有工具均关闭通用 `resources` / `prompts`（与 `home_rules` 配置保持一致）：

| 工具名 | 参数概要 | 职责与返回值 |
| --- | --- | --- |
| `study_session_start` | `mode`, `subject`, `learner?`, `topic?`, `deck?`, `english_ratio?`, `device_id?`, `room?` | 识别或匹配学习者档案；初始化会话与题目队列（如拉取到期词、生成口算题）；通知 `voice-gateway` 切换会话模式；返回学习者画像、本轮规则与第 1 题内容 |
| `study_step` | `session_id`, `action`（`next`/`check`/`hint`/`repeat`/`set_speed`）, `user_answer?`, `quality?`(0-5), `mistake?` | 推进确定性状态机：更新 SM-2 间隔、校验口算/单词拼写标准答案、记录错题/表达改进、返回下一题与当前得分进度 |
| `study_session_end` | `session_id`, `summary_notes?`, `push_qq?` | 结束会话、计算真实学习时长/正确率/连胜天数、恢复 `voice-gateway` 普通模式；按需通过 Hermes webhook 推送纯文本学习日报到 QQ |
| `study_vocab_manage` | `action`（`import`/`list_decks`/`due`/`delete`）, `learner`, `deck?`, `items?` | 供 QQ 或语音批量导入词表（支持直接粘贴 `"apple 苹果\nbanana 香蕉"` 或模型结构化后的词条）、查看词库进度和到期词数 |
| `study_profile_manage` | `action`（`list`/`upsert`/`assign`/`list_assignments`）, `learner?`, `fields?` | 新增/修改大人与孩子档案、绑定声纹名与偏好语速、家长在 QQ 布置与查询待办学习任务 |
| `study_report` | `learner?`, `period`（`today`/`last_7_days`/`mistakes`） | 汇总今日/本周学习时长、新掌握词数、高频错题与待复习清单，供语音查询或定时任务播报/推 QQ |

> **关键设计点（防大模型“瞎算”）**：
> - **口算/算术题**：由 `study_coach` 的 Python 代码随机出题并保存精确答案，判题由代码完成，模型只负责鼓励、启发和讲解。
> - **词汇复习间隔（SM-2）**：全部在 `study_step` 内计算 `ease_factor` 和 `due_at`，模型只需传入评分 `quality`（如 5=秒答、3=提示后答对、1=答错）。
> - **学习时长与连续打卡**：全部由 SQLite 时间戳计算，与 `home_history` 同理。

---

## 5. Hermes 人设、Skills 与模型策略

### 5.1 `SOUL.md` 的最小改动

当前 [deploy/hermes/profile/SOUL.md](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/hermes/profile/SOUL.md#L8) 第 8 行硬性规定“所有输出只能是简体中文，任何时候都不要输出英文句子”。改造原则是**最小增量**：

1. **放开英语学习模式例外**：
   - 改为：“日常对话默认只输出简体中文；当实时信息显示处于英语学习模式，或用户明确要求用英语对话、教英语单词和例句时，可按学习者水平输出自然英文或中英双语，但严禁输出自言自语的工具调用旁白（如 `I'll check...`）。”
2. **新增 3 行路由指令**（不把教学长篇规则塞进 `SOUL.md`）：
   - 用户提出学英语、背单词、练口语、导入词表、学习总结时，先 `skill_view` 读取 `english-coach` 技能；
   - 用户提出讲解题目、费曼复述、背诵抽查、口算/百科闯关、布置学习任务时，先 `skill_view` 读取 `teacher-tutor` 技能；
   - 存在活跃学习会话时，严格以 `study_coach` 工具返回的状态和学习者画像为准，不凭空编造进度和正确率。

### 5.2 按需加载的 Hermes Skills

在 `deploy/hermes/profile/skills/study/` 下新增 2 个精炼技能文件（由 `install.sh` 同步到 `/opt/data/skills/`）：

- **`skills/study/english-coach/SKILL.md`**：
  - 定义 4 种英语模式的回合规范：每轮回复控制在语音友好长度（儿童 ≤ 2 句、成人 ≤ 3 句）；
  - 纠错策略分级：儿童“先肯定再示范正确读法，不提晦涩语法术语”；成人“不中断表达，按 `inline` 或 `end_of_session` 汇总地道替换”；
  - 明确口令响应：“慢一点 / 快一点”调用 `study_step(action="set_speed")`；“再说一遍”重复原句；“退出学习 / 不学了”必须调用 `study_session_end`。
- **`skills/study/teacher-tutor/SKILL.md`**：
  - **苏格拉底防泄答案铁律**：对儿童/青少年学科提问，前两轮绝不直接给出最终算式或标准答案，只拆解前置问题或给生活类比；仅在学习者明确放弃或连续 3 次卡壳时分步讲解并记入错题本；
  - **费曼课堂流程**：引导学习者分段讲→提 1～2 个反例/边界追问→复述总结并打分；
  - **安全与边界**：拒绝代写整篇作文/直接报试卷全部答案，对儿童保持积极鼓励，不出现贬损性评价。

### 5.3 模型分层（保低延迟，兼顾深度教学）

当前 [deploy/hermes/profile/config.yaml](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/hermes/profile/config.yaml#L4-L10) 使用 `deepseek-flash` + `reasoning_effort: none`：

- **语音主链路保持 `deepseek-flash`**：英语口语、背词、背诵接龙、费曼互动、口算（代码判题）对响应速度最敏感，维持 1～2 秒首包延迟体验最佳。
- **重逻辑场景可选按需调用强模型**：在 `study_coach` 内部提供一个可选配置 `STUDY_REASONING_MODEL`（默认关闭，开启时仅用于两个低频场景）：
  1. K12 复杂应用题/语法辨析的“教学提纲生成”（给主模型返回分步引导提示，不直接讲给用户）；
  2. 每晚/课后向 QQ 推送的深度错误归因与下周学习建议。
- 这样既不拖慢任何一轮语音对话，又能避免无思考小模型在数学/语法题上讲错。

---

## 6. 现有代码链路的关键改造要点与避坑清单

以下改造点均已核对现有源码，开发时按此清单实施即可避开隐蔽故障：

### 6.1 `hermes.py`：解除英文吞字与控家护栏误伤

位置：[deploy/hermes/xiaozhi-provider/hermes.py](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/hermes/xiaozhi-provider/hermes.py)

1. **修复 `_drop_english_lead_in(text)` 误删英语教学内容（[L706-L718](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/hermes/xiaozhi-provider/hermes.py#L706-L718)）**：
   - 现状：任何在第一个汉字之前包含 ≥2 个英文单词且以 `.!?:` 结尾的前缀都会被整段截掉。英语老师说 `"Great job! Very natural. 我们来看下一个词。"` 会被直接吞掉全部英文！
   - 改造：当会话上下文标记为学习模式（或本轮用户包含英语学习意图）时，**跳过 `_drop_english_lead_in`**（仅过滤明显工具自述黑名单，如 `I'll check` / `Let me call`）。
2. **扩展 `KEPT_CONTEXT`（[L436-L439](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/hermes/xiaozhi-provider/hermes.py#L436-L439)）**：
   - 增加 `"Study mode"`、`"Learner"`、`"Speaker"`（兼容 `feat/voiceprint`），避免 `slim_system_prompt` 把学习状态和学习者信息裁掉。
3. **学习模式下放宽控家 / 电视 / 音乐护栏（[L70-L150](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/hermes/xiaozhi-provider/hermes.py#L70-L150)）**：
   - 现状：问“‘把客厅灯关掉’用英语怎么说？”会命中 `DEVICE_WORDS` + `COMMAND_WORDS`，被强制要求调 HA 关灯。
   - 改造：
     - 通用规则：包含“怎么说 / 怎么翻译 / 用英语 / 英文是 / 造句 / 什么意思”等教学语境词时，不触发控家/电视强校验；
     - 会话级规则：处于 `Study mode: active` 时，除非出现明确显式控家意图（且非翻译问句），默认放行给教学对话，避免误触发 `MusicShortcut`、`SceneShortcut` 或设备护栏重试。

### 6.2 `voice-gateway`：会话模式、双语变速 TTS 与英文分句

位置：[deploy/voice-gateway/gateway/](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/voice-gateway/gateway/session.py)

1. **新增内部会话模式接口 `POST /session/mode`（`:8003`）**：
   - 复用 `main.py` 现有 HTTP 服务与可选 `GATEWAY_ANNOUNCE_TOKEN` 鉴权。
   - 请求体示例：
     ```json
     {
       "device_id": "02:76:74:00:00:01",
       "room": "书房",
       "mode": "study",
       "subject": "english",
       "learner": "小明",
       "tts_profile": "bilingual_slow",
       "tts_rate": "-15%",
       "force_server_audio": true,
       "vad_silence_ms": 1800,
       "idle_timeout_s": 50,
       "ignore_english_exit_words": true
     }
     ```
   - `DeviceSession` 收到后：
     - 在 `_build_context_message()` 中自动注入 `- Study mode: ...` 和 `- Learner: ...`；
     - 自动将 `history_max_messages` 在学习模式下临时扩大（例如从 12 扩大到 24，保留 12 轮连续教学上下文），并在空闲超 15 分钟自动回落为 `normal` 防止状态卡死；
     - 向已连接客户端下发一条向后兼容的 JSON 控制消息 `{"type": "session_mode", ...}`。
2. **双语 / 慢速 `EdgeStreamTTS`（[tts.py](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/voice-gateway/gateway/tts.py#L134-L143)）**：
   - `EdgeStreamBackend` 已原生支持 `voice` 和 `rate` 参数。在 `DeviceTTSPipeline` 中增加学习模式的音色/语速覆盖（不破坏默认音色）：
     - **中英混读模式（推荐默认）**：使用微软多语种神经音色（如 `zh-CN-XiaoxiaoMultilingualNeural` 或 `zh-CN-YunyiMultilingualNeural`），中英无缝切换、无音色跳变感；
     - **纯英文情景/听写模式**：切换纯正英语母语音色（如 `en-US-JennyNeural` / `en-US-AndrewMultilingualNeural` / `en-GB-SoniaNeural`），并按学习者档案动态设置 `rate`（儿童 `-15%`，成人 `+0%`）；
     - 离线回退：断网回退离线 Sherpa 时，若文本为纯英文且离线仅有中文模型，则跳过合成或仅念中文提示（“当前离线，英文朗读暂时不可用，已发到 QQ”）。
3. **修复 `SentenceSplitter` 英文分句（[text.py](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/voice-gateway/gateway/text.py#L54-L131)）**：
   - 保护常见英文缩写句点（`Mr.`, `Mrs.`, `Ms.`, `Dr.`, `e.g.`, `i.e.`, `U.S.`, `a.m.`, `p.m.`）不被误切分；
   - `max_chars` 到达上限时，若当前处于 ASCII 字母内部，回退到最近的空格或标点切分，**绝不在英文单词中间劈开**（避免把 `supermarket` 切成 `super` + `market` 送两次 TTS）。

### 6.3 小爱音箱单轮切换 `server_audio`（不牺牲原生中文音色）

位置：[examples/xiaozhi/xiaozhi/xiaozhi.py](file:///Users/ownding/Documents/develop/ai/open-xiaoai/examples/xiaozhi/xiaozhi/xiaozhi.py#L248-L348)

已核实 [examples/xiaozhi/src/server.rs](file:///Users/ownding/Documents/develop/ai/open-xiaoai/examples/xiaozhi/src/server.rs#L56-L72) 与 [codec.py](file:///Users/ownding/Documents/develop/ai/open-xiaoai/examples/xiaozhi/xiaozhi/services/audio/codec.py#L44-L64)：**即使在 `native_xiaomi` 模式下，桥接仍已启动 24 kHz `start_play` 播放通道并初始化了 Opus 解码器**。因此可以优雅实现“日常原生小爱 + 英语 Edge 音色”共存：

1. `voice-gateway` 在需要英语朗读的轮次，对 `native_xiaomi` 设备仍初始化惰性 `EdgeStreamTTS` 与 `ContinuousOpusEncoder24k`，下发 `{"type": "tts", "state": "start", "output": "server_audio"}` 并照常推送 Opus 音频帧。
2. `xiaozhi.py` 将 `_handle_tts_message` / `_on_incoming_audio` 中对 `self.tts_output_mode` 的判断改为**当前轮有效模式 `self._turn_output_mode`**（收到 `start` 时若 `data.get("output") == "server_audio"` 则本轮走 `write_audio`，否则走 `native_xiaomi`）。
3. 播报中途喊唤醒词打断时，若当前轮为 `server_audio`，清空音频播放缓冲并发送 `abort`，保持小爱特有的随时打断体验。
4. 向后兼容：若桥接未升级（忽略 `output` 字段），可通过配置项 `allow_dynamic_server_audio: true` 按设备开关，避免旧桥接丢音频。

### 6.4 语音终端与小爱桥接：VAD 停顿与英文退出词保护

位置：[examples/voice-terminal/terminal.example.toml](file:///Users/ownding/Documents/develop/ai/open-xiaoai/examples/voice-terminal/terminal.example.toml#L48-L67)、[examples/xiaozhi/config.py](file:///Users/ownding/Documents/develop/ai/open-xiaoai/examples/xiaozhi/config.py#L57-L80)

现状两个客户端均默认 `min_silence_ms = 500`、`idle_timeout = 20s`，且默认退出词都包含 `"bye"` 和 `"goodbye"`。

改造方式：客户端监听服务端下发的 `{"type": "session_mode", ...}` 消息，动态覆盖运行期参数（不修改配置文件，退出学习或断线自动还原）：

- **尾静音等待**：`500 ms` → `1600 ~ 2000 ms`（给学习者组织英语句子或思考解题的喘息空间，不再说完 `"I went to..."` 就被截断）；
- **空闲等待超时**：`20 s` → `45 ~ 60 s`（思考数学题/背诵回忆时不会频繁退出唤醒）；
- **英文退出词屏蔽**：`ignore_english_exit_words = true` 时，从当前轮 `exit_words` 临时过滤 `bye`、`goodbye`、`拜 by` 等，防止英文对话说 `"Goodbye, see you tomorrow"` 意外退出，保留明确中文退出词（如“退出学习”“拜拜，不学了”）。

### 6.5 多学习者识别与 `voiceprint` 衔接

- **立即可用（无声纹依赖）**：
  1. 房间默认映射（如儿童房终端默认 `小明`，书房终端默认 `爸爸`）；
  2. 口令显式切换（“我是小明，开始学英语”/“换妈妈来练口语”）；
  3. 公共区域（客厅）且未配置默认人时，开场只问一句“今天是谁学呀？”。
- **无缝对接 `feat/voiceprint`**：
  - `voice-gateway` 已并行调用 [VoiceprintClient.identify](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/voice-gateway/gateway/session.py#L297-L310)；待 `feat/voiceprint` 合并后，将实时上下文里的 `- Speaker: 小明 (child)` 自动传给 `study_coach`，按 `learners.voiceprint_name` 零口令自动匹配对应档案、词库、语速与教学语气。

### 6.6 ASR 能力边界与二期“真·发音打分”预留

- **一期务实定位（现有 SenseVoiceSmall ONNX）**：
  - [asr.py](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/voice-gateway/gateway/asr.py#L23) 的 `SenseVoiceSmall`（`zh-en-ja-ko-yue`，`language="auto"`）非常适合中英混说、情景口语、句型造句、翻译抽查和学科问答；
  - 局限：ASR 会把轻微发音误差自动纠偏成正确单词，因此一期**不对音标/音素做伪装打分**（不让大模型装作听出 `/θ/` 和 `/s/` 的区别），只针对**词汇、语法、表达自然度和语义理解**反馈；
  - 针对短英文单词在 `auto` 模式下偶尔被转成中文同音字的问题：在 `study_coach` 校验层引入轻量音近/编辑距离容错，并优先用“词组/例句”而非孤立单音节词做口头测试。
- **二期可选扩展（真·发音评测）**：
  - [session.py](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/voice-gateway/gateway/session.py#L289-L315) 的 `_run_audio_turn` 已经持有每句完整的 16 kHz PCM；
  - 仅在“跟读打分”模式下，可像 `VoiceprintClient` 一样异步旁路调用发音评测服务（云端如 Azure Pronunciation Assessment 免费额度，或本地音素强制对齐 GOP 模型），将单词级/音素级得分注入本轮上下文，让小七做出真实可信的纠音指导。

### 6.7 QQ 闭环与客厅电视“小七黑板”

- **QQ 伴学与日报**：
  - [qq_guard](file:///Users/ownding/Documents/develop/ai/open-xiaoai/deploy/hermes/profile/plugins/qq_guard/__init__.py) 复用 `hermes.py`，放开学习模式与 `_drop_english_lead_in` 后，QQ 天然支持文字练英语、粘贴词表导入与布置家庭作业；
  - 学习日报格式坚持纯文本（适配 `markdown_support: false`），通过现有 `http://hermes:8644/webhooks/ha-alert`（或新增专用路由 `study-report`）推送到配对 QQ；
  - 后续若需“拍纸质作业照片发 QQ 讲解”，注意 `qq_guard` 已放行带图片消息直接走 Hermes，只需后续单独评估是否在 `qqbot` 侧开启视觉模型即可。
- **客厅电视“小七黑板”（P3 可选）**：
  - 在 mini PC 上提供极简 HTTP + SSE 页面（如 `http://<mini-pc>:18120/board`），零外部前端框架，高对比度大字排版（适配客厅 3 米观看）；
  - `study_coach` 每次推进词卡/对话/解题提示时向该页广播 JSON 状态；
  - 用户说“把单词打在电视上”或“打开学习黑板”时，小七通过现有 `mcp__tv_control__` 让 BrowseHere 打开该地址，无需安装电视端 APK，彻底避开 TCL 的安装校验与后台冻结机制。

---

## 7. 风险、安全边界与资源预算

| 维度 | 风险 | 缓解措施 |
| --- | --- | --- |
| **儿童防沉迷与内容安全** | 孩子借学习名义一直聊天或问不适合内容 | `learners.role='child'` 支持单次时长上限提醒（如 25 分钟温和收尾）；严格拒绝代写作业；保持鼓励与正向引导 |
| **日常控家回退风险** | 误进入学习模式后喊“关灯”不生效 | 学习模式设置 15 分钟无交互自动退出；提供高优先级口令“退出学习”；任何时候说明确带房间/设备名的指令（如“把客厅灯关了”）仍优先可执行或明确确认 |
| **mini PC 资源占用** | Intel N100 需同时跑唤醒、ASR、HA、person-watch | `study_coach` 为轻量 Python + SQLite（< 30 MB）；不常驻第二份 ASR 模型；电视黑板为极简静态页 + SSE（< 20 MB） |
| **网络波动 / Edge TTS 限流** | 断网或微软接口临时 403 | 沿用 `DeviceTTSPipeline` 已有重试与回退机制；英语朗读失败时提示“网络异常”并同步文字到 QQ，不卡死对话状态机 |
| **数据备份** | 长期积累的词库和错题丢失 | `study_coach.db` 落在现有 `hermes-data` 卷，提供一键导出 JSON/CSV 的小脚本 |

---

## 8. 分阶段实施路线与验收清单

开发在独立分支（建议 `feat/study-companion`）推进，mini PC 线上服务保持 `main` 不受影响，逐阶段验收后再合并。

### P0：最小闭环（英语背词/口语 + 启发答疑 + QQ 闭环）
- **交付内容**：
  1. `deploy/hermes/profile/mcp/study_coach/`（SQLite 建表、SM-2 算法、6 个 MCP 工具 + 单元测试）；
  2. `deploy/hermes/profile/skills/study/english-coach/SKILL.md` 与 `teacher-tutor/SKILL.md`；
  3. `deploy/hermes/profile/SOUL.md`、`config.yaml`、`install.sh` 更新；
  4. `deploy/hermes/xiaozhi-provider/hermes.py` 放行学习模式下的英语输出与教学问句护栏（附 `test_hermes.py` 单测）；
  5. 课后学习日报推 QQ（新增 `study-report` webhook 路由或复用现有通道）。
- **验收标准**：
  - 在书房语音终端与 QQ 上均可完成 1 轮 5 个单词复习 + 3 轮情景口语 + 1 道苏格拉底引导问答；
  - 日常控家回归测试（`test_hermes`、`test_qq_guard`、`test_home_rules`）全部通过，零误触发；
  - 结束学习后 QQ 收到准确时长、得分与错词小结；重开新对话仍记得上次进度。

### P1：全设备语音体验打磨（小爱英文流 + 多语种慢速 + 宽容 VAD/退出词）
- **交付内容**：
  1. `deploy/voice-gateway/`：`POST /session/mode`、`EdgeStreamTTS` 多语种/变速切换、`SentenceSplitter` 英文缩写与不断词保护；
  2. `examples/xiaozhi/`：支持单轮 `output: "server_audio"` 切换与学习模式 VAD/退出词动态调整；
  3. `examples/voice-terminal/`：支持 `session_mode` 动态调整 `min_silence_ms`、`idle_timeout_s` 与屏蔽英文退出词。
- **验收标准**：
  - 客厅小爱日常说“把客厅灯关了”仍为小爱原生音色；进入英语模式后自动播报清晰流式 Edge 英文，且可中途喊唤醒词打断，退出后无缝恢复小爱原生音色；
  - 在英语对话中说出 `"Goodbye, see you tomorrow"` 不会断线；思考停顿 1.5 秒不被提前截断。

### P2：全家个性化、习惯养成与环境联动
- **交付内容**：
  1. 大人/孩子多档案切换、房间默认学习者，预留/接入 `feat/voiceprint` 声纹自动识别；
  2. 番茄钟学习模式与 Home Assistant 联动（书房灯光、勿扰、定时复习提醒）；
  3. 家长 QQ 布置学习任务 + 粘贴词表批量导入 + 每周学习周报定时任务。
- **验收标准**：
  - 家长在 QQ 发送 10 个单词，孩子在书房说“开始今天的任务”直接抽考该词表；
  - 孩子问数学题时 3 轮内不直接泄答案；大人练口语时切换正常语速与地道表达点评。

### P3：视觉大屏与进阶评测（按需可选）
- **交付内容**：
  1. mini PC 轻量“小七黑板”网页 + `tv_control` 一键在客厅 TCL 电视打开并实时刷新词卡/双语字幕；
  2. 复用 `xiaoqi_music` 支持本地分级英语听力音频 + 播完问答；
  3. `voice-gateway` 音频旁路接入音素级发音评测（可选插件，默认关闭）。
- **验收标准**：
  - 客厅语音背词时，电视同步显示大号单词、音标、例句和答对动效，延迟 < 0.5 秒，电视内存占用无明显增长。
