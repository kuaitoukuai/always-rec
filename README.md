# AlwaysRec · 全天候录音与 AI 记忆

> 手机负责**采集 + 归档**（录音、落盘、传网盘），解析随时可以换地方、换模型、重跑。
> 把一整天的对话变成可检索、可回顾的文字与概要。

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-0.7.0-blue.svg)](VERSION)

---

## 这是什么

一个自托管的「第二大脑」采集层。手机装一个 App，静默录音一整天，
音频自动上传到网盘，后端转写、清洗、按小时与按天生成概要，
你在电脑的网页上看当天发生了什么。

它和市面上的录音笔 / Plaud / Limitless 的区别只有一个：**代码和数据都在你自己手里**。

## 为什么值得做

现有的方案都有硬伤：

| 方案 | 问题 |
|---|---|
| 手机自带录音机 | 要手动开，录完还得自己整理 |
| Otter / Fireflies | 会议机器人，只能开会时用，音频在别人服务器 |
| Plaud / Limitless | 要买硬件 + 订阅，闭源，数据出境 |
| Rewind / OpenRecall | 桌面端，录不到你和别人说话的场景 |

而「一天里真正重要的信息」往往是口头发生的：走廊上的三句话、饭桌上的一个决定。
这些不会进聊天记录，也不会进邮件。

## 架构

```
┌──────────────── 手机 (Android) ────────────────┐
│                                                │
│  AudioRecord 16kHz ─┐                          │
│                     ├─→ 能量 VAD ─→ 8s 预缓冲   │
│  前台服务常驻        │      │                   │
│                     │      ↓                   │
│                     │   AAC 编码 (ADTS)         │
│                     │      ↓                   │
│                     │   本地队列 (先落盘)        │
│                     ↓      ↓                   │
│              云端转写*   百度网盘               │
│              (可停用)    (WiFi 自动上传)        │
└────────────────────────────────────────────────┘
                              ↓
┌──────────────── 后端 (Python) ─────────────────┐
│  网盘增量同步 → 百度短语音(默认) → 清洗判废 → 时间线│
│       ↓                        ↓               │
│  小时概要 (LLM)           当日概要 (LLM)        │
│       ↓                        ↓               │
│            Flask 看板 (localhost)              │
└────────────────────────────────────────────────┘
```

关键设计：**采集与解析彻底解耦**。手机不依赖后端存活，
后端不依赖手机在线。中间用网盘当异步消息队列。

0.6.0 把这条原则推到极端：**归档是唯一的核心功能**。
录音按 3 分钟一段、96kbps 落盘，封片就传网盘，并附带一份 `<id>.json`
（开始时间、时长、设备、编码参数）。手机上是否转写、引擎是否被风控、
后端是否在跑，都不影响"声音已经安全存到网盘"这件事。

> \* **0.5.0 起：默认引擎改为百度短语音（免费 5 万次）**。腾讯 16k_zh 在盲测里准确率最高，
> 但 5 小时免费额度已经跑完（握手 4004）；百度按次计费，一天几百片够用很久。
> App「识别引擎设置」可随时切回腾讯 / 百度极速版 / 阿里 qwen3-asr-flash / Groq Whisper，
> 凭据支持运行时填写，并带「用最近一段录音测试」。
> 后端 `asr.backend` 同步改为 `baidu`；手机已上传的 txt 会被后端复用，不重复计费。
> ⚠️ 云端凭据由 `local.properties` 注入 BuildConfig 打进 APK，自用原型可接受，
> 对外发布前必须改为运行时输入 + 加密存储（见 docs/EVALUATION.md P0-1）。

## 功能

**手机端**

- 前台服务常驻录音，锁屏不断（实测约 2.5%/小时耗电）
- **夜间静默（0.7.0，出厂即开）**：默认 **23:00 → 07:00** 自动挂起 —— 释放麦克风、
  停心跳与实时文字，耗电与「App 关掉」基本一致；07:00 由 `RTC_WAKEUP` 精确闹钟自动恢复录音。
  起止时间可在设置里改，也可以整个关掉。**是挂起而不是退出进程**：Android 14+ 禁止后台自己开麦，
  真退出了早上就叫不回来
- **3 分钟一段、96kbps**：长谈话被切成 3 分钟一份（所有识别引擎都吃得下），静音 30 秒才收尾，说话中的停顿全保留
- VAD 触发 + 3 秒预缓冲，不漏话头；说满 3 分钟**无缝续段**，不丢帧、不重叠
- 先落盘后上传，断网只排队不丢数据；每段上传 `<id>.aac` + `<id>.json`（时间/时长/设备/码率）
- 归档状态自证：首页直接显示今日已落盘段数/时长/体积、已上传、待上传与最老积压、上次成功时间、失败原因
- **云盘总账**：手机直接看网盘上「一共多少天 / 每天几段 / 每天多大」，
  今天单独显示本地已录、已上传、云盘已有段数（增量扫描，首次约 1 分钟）
- 上传与转写彻底分开：转写引擎挂了也不会拖停上传（0.5.x 的积压就是这么来的）
- 连上 WiFi 自动上传；「立即上传」按钮可走蜂窝
- 每 10 分钟写心跳（含归档口径），远程可判断服务是否被杀、队列有多长
- 看门狗：服务被系统杀掉后发通知提醒（Android 14+ 不允许后台自动恢复麦克风，只能人工开）
- 国产 ROM 保活引导
- **本机转写可选、默认关闭**：手机只做归档最省电；需要时可到设置里打开，
  引擎仍可在腾讯 16k_zh / 百度标准版 / 百度极速版 / 阿里 qwen3-asr-flash / Groq Whisper 之间切换
- 概要也在手机上生成（DeepSeek `deepseek-flash`），进「今日记录」时按需刷新
- 电脑端是**可选的增强路径**：跑过 pipeline 后点右上角「同步」，
  可拿到电脑的统计、分时概要和更完整的 AI 纪要（优先展示）

**电脑端**

- 设备状态（在线 / 心跳延迟 / 离线）
- 采集 / 解析 / 有效条数 / 音频体积统计
- 最近 5 条实时滚动（10 秒刷新）
- 每小时 AI 概要 + 时段分布图
- 当日总览（要点 + 待办）

## 多设备

同一个 APK 可以装在多台手机上，数据互不干扰：

| 内容 | 布局 |
|---|---|
| 音频 | `/录音记录/<设备名>/<日期>/<片段>.aac` |
| 转写 | 同目录同名 `.txt`（后端优先复用，不重复调 ASR） |
| 心跳 | `/录音记录/_状态/<设备名>.json` |
| 看板 | 顶部按设备列在线状态，指标区按设备拆分，每条记录带设备标签 |

设备名默认是「机型-哈希」，可用 `files/device_name.txt` 改成「备用机」这种（见 SETUP 4.1.1）。
0.1.x 的旧目录 `/录音记录/<日期>/` 仍会被读取，按机型名归为一台设备。

## 快速开始

```bash
# Gitee（国内访问快）
git clone https://gitee.com/smallpencil/always-rec.git
# GitHub
git clone https://github.com/kuaitoukuai/always-rec.git
cd always-rec
```

**1. 配凭据**（详见 [docs/SETUP.md](docs/SETUP.md)）

```bash
cp backend/config.example.json backend/config.json
# 填入百度语音 AppID / API Key / Secret Key 和百度网盘 cookie 路径
```
`asr.backend` 与手机端 App 的默认引擎均为 **`baidu`**（百度短语音标准版，`dev_pid=1537`，
按次计费、免费 5 万次）。腾讯 16k_zh 在 2026-11-07 的两轮盲测里准确率最高，
但 5 小时免费额度已耗尽（握手 4004），现在作为备用引擎保留。
百度应用创建时必须勾选「语音技术 → 短语音识别」，否则返回 `3302 / No permission to access data`；
百度极速版另需勾选「短语音识别极速版」，并走 `dev_pid=80001`。
2026-11-12 实测：**`dev_pid=1936`（普通话远场）被接口以 `3302 Invalid parameter` 拒绝**，
三种上传方式、加 `lan/ptt` 参数都一样，别再在这上面花时间；可用的只有
1537（默认）/1536（搜索模型，长音频会截断）/1737/1637/1837。详见 CHANGELOG 0.5.0。
想换 Groq 就把 `asr.backend` 改成 `groq`，并在 `asr.groq.proxy` 填可用代理
（本机 Clash 为 `http://127.0.0.1:7897`），否则 `api.groq.com` 返回 403。
腾讯 / 阿里 / 百度三个后端的凭据与开通步骤见 [SETUP](docs/SETUP.md)；腾讯开通后付费后
（大模型引擎 `Hy-ASR-3.0-preview` 约 1 元/小时）把 `asr.backend` 改回 `tencent` 即可。

同时在**根目录** `local.properties` 里填 App 侧凭据（这个文件已被 `.gitignore` 忽略，
构建时注入成 `BuildConfig` 常量，所以源码里看不到明文）：

```properties
sdk.dir=D:/tools/android-sdk
baidu.bduss=...
baidu.stoken=...
baidu.bdstoken=...
dashscope.key=                     # 阿里（已欠费，仅兼容保留）
baidu.asr.appid=
baidu.asr.api_key=
baidu.asr.secret_key=
tencent.asr.appid=                 # 0.5.0 起为备用（额度耗尽）
tencent.asr.secret_id=
tencent.asr.secret_key=
groq.key=                          # 实验性，需代理
groq.proxy=
deepseek.key=
deepseek.model=deepseek-flash
```

> 也可以完全不填 ASR 凭据，装好 App 后在「识别引擎设置」里运行时输入。
> 不填时音频照常录制与上传，由后端统一转写，不会漏片段。

留空也能编译运行，只是不上传、不转写。

**2. 编译安装 App**

```bash
# 需要 JDK 17+、Android SDK 36、Gradle 8.13+（实测 9.3.1 + AGP 8.13.1 可正常出包）
gradle assembleDebug          # 或 ./gradlew assembleDebug（有 wrapper 时）
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

项目路径含中文时 AGP 会拒绝构建，`gradle.properties` 已加
`android.overridePathCheck=true` 放行（本机实测可正常产出 APK）。

**3. 起后端看板**

```bash
cd backend
pip install -r requirements.txt
python server.py        # http://127.0.0.1:8770
```

## 数据大屏

`backend/build_dashboard.py` 把 `alwaysrec.db` 里的数据摊开成一张**单文件 HTML 大屏**，
不依赖服务器、不连 CDN，双击就能开，断网也能看：

```bash
cd backend
python build_dashboard.py                  # 默认取库里最近一天 → ../全天录音数据大屏.html
python build_dashboard.py --day 2026-11-06 --out ../大屏-1106.html
python build_dashboard.py --json-only      # 只导 JSON，给别的程序复用
python build_dashboard.py --device 主力机   # 只出某台设备
```

网盘补齐历史数据时，`fetch_pan_fast.py` 用 8 线程下载（百度非会员单线程约 30KB/s，
8 线程实测 0.8MB/s）；下完再跑 `pipeline.py --pan`，已存在的音频会跳过，只补转写：

```bash
python fetch_pan_fast.py --date 2026-11-06 --workers 8
python pipeline.py --pan --date 2026-11-06 --devices 主力机,备用机 --no-publish
```

一屏包含：6 个总量 KPI、全天录音时序（每根柱 = 一个片段，标出静默缺口）、片段去向环形图、
按小时堆叠、片段时长分布、静默缺口 TOP8、热词 TOP20、话题分布、连续采集会话、
AI 摘要与每小时纪要、数据体检（覆盖率 / 转写成功率 / 判废率 / 音频留存 / 码率），
以及**逐条明细**（当天全部片段）——可搜索、按状态/小时/话题筛选、点行展开原始转写与判废原因、导出 CSV。

多设备（主力机 / 备用机 / 新设备）时，顶部出现设备切换与「设备对比」卡片，
各设备独立统计，不把同一段话算两遍；也可 `--device 主力机` 只导出单台。

口径：片段 = 一次 VAD 切分；有效句 = 清洗后保留；空转写 = ASR 未返回任何文字；
覆盖率 = 片段时长之和 ÷ 首末片段跨度。换一天的数据重跑脚本即可，页面里的数字全部由库实时算出。

## 目录结构

```
always-rec/
├── app/                          Android 客户端
│   └── src/main/java/com/daluo/alwaysrec/
│       ├── Capture.kt            音频核心：VAD / 预缓冲 / AAC 编码 / 分片状态机
│       ├── RecorderService.kt    前台服务：采集循环 / 断线重连 / 心跳 / WiFi 监听
│       ├── BaiduAsr.kt           百度短语音识别（手机端自己转写）
│       ├── AacDecoder.kt         ADTS AAC → 16k PCM（MediaCodec）
│       ├── PhoneSummary.kt       DeepSeek 生成全天概要（手机端）
│       ├── AliyunAsr.kt          旧引擎（阿里欠费，仅兼容保留）
│       ├── LocalAsr.kt           统一转写入口（按 AsrSettings 分发 5 引擎）
│       ├── Transcribe.kt         后台转写 Worker（调用 LocalAsr）
│       ├── Upload.kt             上传调度
│       ├── BaiduCookieSink.kt    百度网盘实现（cookie 认证）
│       ├── Spool.kt              本地分片队列与统计
│       ├── TranscriptStore.kt    转写结果本地仓库（含电脑回写的 remote/）
│       ├── SummaryActivity.kt    「今日记录」页（优先显示电脑解析结果）
│       ├── BaiduPanReader.kt     从网盘读 `<设备>/_摘要/<day>.json`（App 侧拉取）
│       ├── Heartbeat.kt          心跳上报（含设备身份）
│       ├── DeviceInfo.kt         设备身份：名字 / id / 网盘目录隔离
│       ├── WorkLock.kt           转写与上传的协程级互斥锁
│       ├── LocalConfig.kt        配置入口（值构建时从 local.properties 注入）
│       ├── AsrSettings.kt        0.4.0：引擎枚举 / 选择持久化 / 凭据运行时覆盖
│       ├── TencentAsr.kt        0.4.0：腾讯实时识别 WebSocket（签名 + 推流）
│       ├── GroqAsr.kt           0.4.0：Groq Whisper（PCM→WAV / 回声过滤 / 代理）
│       └── SettingsActivity.kt  0.4.0：引擎选择、凭据、一键实测
├── backend/                      后端处理链
│   ├── server.py                 看板服务 + 同步线程 + 小时/日概要
│   ├── pipeline.py               批处理管线（收集 → 转写 → 清洗 → AI 摘要 → 输出）
│   ├── textclean.py              0.5.0：折叠重复字 / 去语气词 / 判废规则
│   ├── db.py                     0.5.0：SQLite 留档库（幂等导入 + 每日快照）
│   ├── asr.py                    五种转写后端 + 幻觉过滤 + AAC 解码/切片/签名
│   ├── baidu_pan.py              百度网盘客户端（上传/下载/列目录）
│   ├── llm.py                    LLM 调用（多后端回落 + 失败原因可见）
│   ├── summary.py                小时/日概要生成与缓存（看板与管线共用）
│   ├── publish.py                结果回写网盘 `<设备>/_摘要/`（供 App 拉取，带去重）
│   ├── build_dashboard.py        单文件离线数据大屏生成（--day / --json-only / --device）
│   ├── dashboard_template.html   大屏模板（数据内嵌，无 CDN）
│   ├── fetch_pan_fast.py         8 线程并行下载网盘音频（只下不转写）
│   ├── asr_eval.py               10 片同片对比评测（百度 / 腾讯 / Groq）
│   ├── asr_eval_full.py          44 片跨设备跨日期全面复测
│   ├── adversarial_check.py      对抗性回归检查（50 轮断言）
│   ├── avcompat.py               PyAV 19 兼容垫片
│   └── config.example.json       配置模板
└── docs/
    ├── ARCHITECTURE.md           详细架构与数据流
    ├── DESIGN.md                 关键决策与权衡
    ├── SETUP.md                  部署与凭据获取
    ├── EVALUATION.md             自评与已知问题（对抗性审查用）
    └── ASR-BENCHMARK.md          ASR 引擎对比评测（公开脱敏版）
```

## 实测数据

真机：小米 25060RK16C / Android 16 / SDK 36

| 指标 | 结果 |
|---|---|
| 连续录音耗电 | 约 2.5%/小时（参考 MDPI 18 台设备实测，中位续航 40 小时） |
| 采集丢帧率 | 0.78%（39/5007，4 倍缓冲区策略） |
| 音频体积 | 32.9 kbps ≈ 14MB/小时，一天约 350MB（VAD 开启后约 55MB/天） |
| 转写速度 | 6.6 分钟音频 → 25 秒（阿里云 qwen3-asr-flash） |
| 缓存命中重跑 | 50 片 → 2 秒（不重复计费） |

> 以上是 0.2.0 版本（阿里云 qwen3-asr-flash）的实测。
> **0.4.0 的两轮盲测**（详见 [ASR 引擎对比评测](docs/ASR-BENCHMARK.md)）：
> 第一轮 10 片，锚点业务对话 12 个专名命中：腾讯 11、百度 9、Groq 5；
> 第二轮从百度网盘取 **44 片跨设备跨日期真实录音**，跨引擎 CER（越低越准）：
> **腾讯 0.9686 < 百度 1.3978 < Groq 3.2027**，且腾讯在四个来源分层里全部最低。
> Groq 在 44 片中有 28 片字幕组幻觉。给 Groq 加官方 `prompt` 专名提示并换
> `whisper-large-v3` 后锚点片可达 12/12，但噪声片会复读提示词，需逐段过滤。
> 结论：**默认腾讯**；但要更快/更全可选百度（空结果 9/44 vs 腾讯 18/44）。
> 三者中文远场都有错字，属通用模型上限（见 backend/README）。

同一条 50 秒远场对话的对比：

| 方案 | 输出 |
|---|---|
| 本地 whisper-small | 「宇宙你好 / 我看你們公務中好法 / 鐵盒 / 六成總提取問答附件」 |
| qwen3-asr-flash | 「余总你好，我看你们公众号发一篇档案管理系统上线的推文…」 |

## 已知限制

这些都是平台级或物理级的，不是 bug：

- **通知不可隐藏**：Android 8+ 麦克风录音必须挂前台服务通知
- **麦克风指示器**：Android 12+ 系统强制显示绿点，非 root 无法隐藏
- **不能开机自启**：Android 14+ 禁止 `BOOT_COMPLETED` 启动 microphone 类型前台服务
- **夜间静默不退出进程**：同上一条限制，退出进程后早上无法自己开麦，
  所以 23:00 只是挂起（释放麦克风），进程和那条静音通知仍在
- **通话时录不到**：麦克风被电话独占
- **远场拾音有天花板**：手机放桌上/口袋，信噪比决定识别上限，软件救不回来
- **无说话人分离**：多人对话无法区分谁在说

完整的已知问题清单见 [docs/EVALUATION.md](docs/EVALUATION.md)。

## 技术选型

| 层 | 选择 | 理由 |
|---|---|---|
| 音频编码 | AAC-LC 96kbps + ADTS | 截断仍可播；后端用 PyAV 解成 16k PCM 再送云端 ASR（默认百度） |
| VAD | 自研能量法 + 自适应噪声底 | 零依赖；24h 常驻不宜用 DNN（每 20ms 一次推理，耗电盖过收益） |
| 转写（手机端 + 后端，默认） | 百度短语音标准版 `dev_pid=1537` | 按次免费 5 万次，够长期跑；约 1.5 秒/片，空结果更少 |
| 转写（备选） | 腾讯实时识别 `16k_zh` | 盲测准确率最高、带句级时间戳；免费额度已耗尽，需开通后付费 |
| 转写（后端，备选） | Groq `whisper-large-v3-turbo` | $0.04/小时、216x 实时；实测 8/8 通过，0.5–1.8 秒/片；需走代理 |
| 转写（后端，备选） | 腾讯实时识别 `16k_zh` / `Hy-ASR-3.0-preview` | 句级时间戳；标准引擎每月 5 小时免费，大模型引擎 1.02 元/小时但需后付费 |
| 转写（手机端，可选） | 阿里云 qwen3-asr-flash | 直接吃 ADTS AAC；额度耗尽时把 key 留空，交给后端 |
| AI 概要（LLM） | DeepSeek `deepseek-flash`（关思考） | 国内直连免代理；小时 1.6 秒、全天 2.3 秒；`backends` 有序回落（Groq 兜底），与转写额度完全解耦 |
| 存储中转 | 百度网盘（网页版接口） | 零成本、无需服务器、天然跨设备；缺点见 EVALUATION |
| 后端 | Flask + 本地文件 | 单机自用，不引数据库，降低部署成本 |

## 文档

- [架构详解](docs/ARCHITECTURE.md)
- [设计决策与权衡](docs/DESIGN.md)
- [部署与凭据获取](docs/SETUP.md)
- [ASR 引擎对比评测](docs/ASR-BENCHMARK.md)（公开脱敏版，含 44 片复测指标）
- [自评与已知问题](docs/EVALUATION.md) ← **对抗性审查请从这里开始**

## 合规提醒

本项目适合记录**自己参与的对话**、个人备忘、会议纪要。

在中国境内，录制他人未参与的私人对话可能触碰《民法典》隐私权条款与
《个人信息保护法》。作为产品对外提供时，需要更严谨的告知与授权设计。

**自用与商用必须分开考虑。**

## License

[MIT](LICENSE)
