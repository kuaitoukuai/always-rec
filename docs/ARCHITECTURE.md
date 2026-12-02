# 架构详解

本文描述 AlwaysRec 0.4.0 的实际实现，不是愿景。所有数字来自真机实测。

## 一、总体原则

只有一条：**采集与解析彻底解耦**。

推演一下这句话的含义：

- 手机不依赖后端存活 —— 后端挂了，录音照常进行，数据堆在本地或网盘
- 后端不依赖手机在线 —— 手机没电了，后端照常处理已上传的片段
- 中间层只做「搬运」—— 网盘当异步消息队列，不参与任何计算

这条原则推导出了几乎所有设计：先落盘后上传、转写缓存、心跳独立上报、
结果用文件名携带时间戳而不是数据库。

## 二、端到端时序

```
T+0      AudioRecord 持续读 20ms 帧
T+0      能量 VAD 判定，idle 态写入 3 秒环形缓冲
T+n      连续 120ms 人声 → 触发 open()
T+n      ring buffer 整段吐出（补回话头）→ AAC 96kbps 编码 → 写入 .aac
T+n+k    静音 30 秒 → close()，写 .meta（durationMs / startedAt / bitrate）
T+n+k    ┐（说满 3 分钟则无缝 open 下一段，不回到 idle，不丢帧）
         ├─→ UploadWorker（WiFi 触发，**与转写无关**）
         │       ↓ 上传 <id>.aac
         │       ↓ 上传 <id>.json（开始时间 / 时长 / 设备 / 编码参数）
         │       ↓ 成功后 pending → done
         │
         └─→ TranscribeWorker（可选，0.6.0 默认关闭）
                 ↓ AacDecoder：MediaCodec 解 ADTS AAC → 16k 单声道 PCM
                 ↓ BaiduAsr：POST vop.baidu.com（裸 PCM，按 58s 切片）
                 ↓ 写 transcripts/<id>.txt，排进补传队列
T+m      心跳（每 10 分钟）：写本地 status.json + 上传网盘 _状态/<设备名>.json
         （0.7.0 起夜间静默时段不发：一晚上 48 次唤醒纯白耗电）
```

> **0.6.0：归档优先，解析可选。** 手机只负责录 + 传，本机转写默认关闭；
> 想在本机看文字，到「设置 → 本机转写」打开即可（引擎仍是腾讯 / 百度 / 豆包 / Groq 可选）。
> 电脑端 pipeline 也不是前置条件：网盘上有音频和 `<id>.json`，什么时候解析都行。
>
> 网络约束：上传限定 `UNMETERED`（WiFi）；点「立即上传」可以走蜂窝。
> 蜂窝期间片段照录照存、任务排队，一进 WiFi 自动补齐。转写打开时同样只在 WiFi 下跑。

电脑端：

```
每 60 秒：列网盘目录（最近 2 天）→ 下载新 aac/txt → 转写缓存或 txt 命中则跳过 → 拉全部心跳
访问页面：读 transcripts → 按小时分组 → 有缓存用缓存，否则调 LLM
```

## 三、手机端模块

### Capture.kt —— 音频核心

四个类，职责严格分层：

| 类 | 职责 | 关键约束 |
|---|---|---|
| `RecConfig` | 参数集中定义 | 所有可调项都在这里 |
| `EnergyVad` | 帧级人声判定 | 必须 O(n)、无分配、可 24h 连续跑 |
| `PcmRing` | 定长帧环形缓冲 | 容量 = 8 秒 × 50 帧/秒 = 400 帧 |
| `AacChunkEncoder` | MediaCodec 编码 + ADTS 封装 | 每帧自带头，支持随时截断 |
| `SegmentEngine` | 分片状态机 | 唯一持有「当前是否在录」的状态 |

**状态机**

```
        ┌──────────┐  连续 onsetMs 人声   ┌──────────┐
        │   IDLE   │ ──────────────────→ │ RECORDING│
        │ (喂ring) │                     │ (写AAC)  │
        └──────────┘ ←────────────────── └──────────┘
                        静音 hangoverMs
                        或达到 maxSegmentMs
```

IDLE 态每个帧都 `ring.push(frame)`，RECORDING 态直接写 encoder。
`open()` 时 `ring.drainTo { enc.write(it) }` 把预缓冲整段吐出。

这是整个项目最容易写错的地方：如果先 open 再 push，第一个字必然丢。

**ADTS 头生成**

7 字节，字段固定写死（16kHz / mono / AAC-LC）：

```
FF F1  60  40  [len>>11]  [len & 7 << 5 | 1F]  FC
```

`0x60` = profile(01) << 6 | sfi(1000) << 2 | private(0) | chan_high(0)
`0x40` = chan_low(01) << 6 | frameLen_high

实测 232 帧逐字节对齐，无残留，说明封装正确。

### RecorderService.kt —— 前台服务

三条独立的协程：

| 协程 | 周期 | 职责 |
|---|---|---|
| `recordLoop` → `recordOnce` | 持续 | 读 AudioRecord，喂 SegmentEngine，异常自愈重开 |
| `heartbeatJob` | 10 分钟 | 上报状态，用于远程判断存活 |
| `NetworkCallback` | 事件驱动 | 连上 WiFi 即触发上传 |

**夜间静默（0.7.0）：两种相位轮流**

```
recordLoop:
  ┌─ isQuietNow()? ──是──→ enterQuiet()  释放 AudioRecord、停心跳/实时文字
  │                        awaitQuietEnd()  ← 闹钟广播 complete 掉闸门
  │                        exitQuiet()      重开麦、补一次心跳
  └─ 否 ─→ recordOnce()   读帧；每约 1 秒看一次表，到点收尾后回到上面
```

为什么不是「到点 stopSelf」：Android 14+ 禁止后台启动 microphone 类型前台服务，
`stopSelf` 之后 07:00 就没有合法途径再开麦。服务活着、只把麦克风放掉，
才能既省电（audioserver 的 wakelock 随 `AudioRecord.release()` 一起释放）又准时恢复。

`awaitQuietEnd()` 等的是 `CompletableDeferred` 闸门而不是 `delay()` 轮询：
静默期间 CPU 深度休眠，`delay()` 的定时器会跟着冻住，只有 `RTC_WAKEUP` 闹钟
（`QuietAlarm`）能把进程叫醒，广播到达后 `complete()` 让挂起的协程立刻继续。
`withTimeoutOrNull(10 分钟)` 只是 ROM 吞闹钟时的兜底。

**为什么 `START_NOT_STICKY`**

文档里单独写过一遍，这里再强调：进程被杀后若被 `START_STICKY` 拉起，
此时 App 处于后台，而 Android 14+ 禁止后台启动 microphone 类型前台服务，
会抛 `ForegroundServiceStartNotAllowedException`，形成崩溃循环。
所以宁可让用户手动重开。

**AudioRecord 缓冲区**

```kotlin
val bufSize = maxOf(minBuf * 4, sampleRate * 2)  // 至少 1 秒
```

这是防丢帧的关键。缓冲区不足时 `read()` 会静默丢数据，音频出现空洞，
转写会莫名缺一段话且无法补救。实测 4 倍缓冲下丢帧 0.78%。

**不申请 PARTIAL_WAKE_LOCK**

录音期间 `audioserver` 会自动持锁防止系统 suspend。应用层再申请一层
只会额外耗电，不会更稳。这是常见的过度防御。

### BaiduAsr.kt + AacDecoder.kt —— 手机端即时转写

百度短语音识别**不吃 ADTS AAC**，所以手机端必须先解码：
`AacDecoder` 用 MediaExtractor + MediaCodec 解成 16k 单声道 PCM（不做重采样，
录音编码参数就是 16k/mono），再 POST `vop.baidu.com/server_api`。

- 采集端单片 3 分钟（`RecConfig.maxSegmentMs`），手机端转写时按 55 秒切片送百度；
  后端 `asr.py` 同样按 `chunk_seconds=58` 切，长文件不影响识别
- token 走 `aip.baidubce.com/oauth/2.0/token`，缓存进 SharedPreferences，提前 1 小时过期
- 裸 PCM POST（不做 base64），body 直接是字节，省 1/3 流量
- `err_no` 语义（0.6.2 收紧）：110/111 刷 token 重试一次；**3301** 是音频质量差，
  视为「这段没内容」；**3303/3307 是服务端临时故障**，先原样重试一次，仍失败按 `ok=false`
  记账重试 —— 原来三个码一起当静音，会把服务端抖动直接变成永久空标记

> 为什么换掉阿里：`qwen3-asr-flash` 虽然直接吃 aac、链路更短，
> 但那个账号欠费后手机端一条都转不出来（2026-11-06 实测 122 段 → 0 段），
> 而「等电脑」不符合使用场景。旧实现留在 `AliyunAsr.kt` 作兜底。

### PhoneSummary.kt —— 手机端概要

DeepSeek `deepseek-flash`，与后端 `summary.py` 同一套提示词口径。
`thinking={"type":"disabled"}` 是必须的：不关思考时 `max_tokens` 会被推理吃满，
返回 200 但正文是空串。

返回类型刻意设计成三态：

```kotlin
data class AsrResult(val ok: Boolean, val text: String?)
```

| ok | text | 含义 | 处理 |
|---|---|---|---|
| true | 非空 | 正常识别 | 保存文本 |
| true | null | 调用成功但没人说话 | 保存空文件（"已处理"标记） |
| false | null | 网络/API 失败 | 不保存，等重试 |

如果只用 `String?`，就无法区分「没内容」和「失败了」，
统计数据会把空片段误算成「未解析」。这是 v0.1.0 修复的一个实际 bug。

### Spool.kt —— 本地队列

```
files/rec/pending/<id>.aac + <id>.meta   ← 待上传
files/rec/done/<id>.aac    + <id>.meta   ← 已上传
```

用 `Properties` 而不是 JSON，零依赖。状态机只有两个状态，
用目录位置表达，不设独立状态字段。

**核心不变量：上传成功才移动文件。** 任何情况下都不提前删除音频。

## 四、后端模块

| 文件 | 职责 |
|---|---|
| `server.py` | Flask 页面 + 60 秒同步线程 + 小时/日概要调度 + LLM 失败提示 |
| `pipeline.py` | 批处理 CLI（`--local` / `--pan` / `--from-cache`），产出带 AI 摘要的 Markdown |
| `asr.py` | 五种转写后端（baidu / tencent / local / dashscope / groq）+ 幻觉过滤 + AAC 解码/切片 + 腾讯签名 |
| `baidu_pan.py` | 网盘客户端（list / upload 三步链 / download） |
| `llm.py` | OpenAI 兼容 LLM 调用：`backends` 有序回落、`trust_env=False`、失败原因可见 |
| `summary.py` | 小时/日概要生成 + 磁盘缓存（`data/hourly`、`data/daily`），看板与管线共用 |
| `publish.py` | 把当天结果写成 JSON/MD 回写网盘 `<设备>/_摘要/`，供 App 拉取；内容指纹去重 |
| `avcompat.py` | PyAV 19 与 faster-whisper 1.2.1 的参数不兼容垫片 |

### Groq（备选后端）

```
.aac ──PyAV──> 16k/mono WAV ──multipart──> api.groq.com/openai/v1/audio/transcriptions
                                ↑ Session(trust_env=False) + asr.groq.proxy
                                ↓ verbose_json + segments
                     _is_junk(元数据) → Segment(句级时间戳)
```

它同样实测跑通（8/8 片成功、0.36–1.44 秒/片），排在百度之后当备选，
原因是**境外服务**。两个约束：Groq 不认裸 ADTS AAC，
必须先转 WAV；`api.groq.com` 被本机的沙箱代理挡成 403，
必须显式配 `asr.groq.proxy` 走 Clash 7897。
Whisper 系列在中文远场仍有错字，属于已知上限，详见 `docs/SETUP.md` 二·补二。

### 百度短语音识别标准版（备选后端）

`BaiduShortASR` 对上层只暴露 `transcribe(path) -> list[Segment]`，
把协议差异全部包在内部：

```
.aac (ADTS) ──PyAV──> 16k/16bit/mono PCM
                        │
                        ├─ ≤58s：一次 RAW POST
                        └─ >58s：末尾 6 秒找最安静的 20ms 帧切开，逐片 POST
                                 每片 Segment.start = 相对片段起点秒数
                                        ↓
                     access_token（30 天缓存）→ vop.baidu.com/server_api
```

三个不可忽略的约束：

| 约束 | 后果 |
|---|---|
| 只吃 pcm/wav/amr/m4a | 必须解码，不能再像 qwen3-asr-flash 那样直接丢 AAC |
| 单次 ≤60 秒 | 手机端单片上限 2 分钟，不切片会整段失败 |
| 按「次」计费、5 QPS | 切片多花次数但不多花钱；按量后付费未开通就不会静默扣费 |

**账号侧前置条件**：创建应用时必须勾选「语音识别 → 短语音识别标准版」接口。
漏勾时换 token 会成功、调识别必报 `3302 / 6: No permission to access data`，
实时接口则是 `-3004`。详见 `docs/SETUP.md` 第二节。

### 腾讯云实时识别（备选后端）

`TencentRealtimeASR` 同样只暴露 `transcribe(path) -> list[Segment]`，
但走的是 WebSocket 流式，而非一次性 REST：

```
.aac ──PyAV──> 16k PCM ──200ms/6400B 帧──> wss://asr.cloud.tencent.com/asr/v2/<appid>
                                              ↑ HMAC-SHA1 签名（字典序 + urlencode）
                                              ↓ slice_type=2 稳态句子
                                     Segment(start/end 由毫秒换算成相对秒)
```

引擎 `Hy-ASR-3.0-preview`（混元，中英 + 20 种方言），单次上限 5 分钟，
比百度的 60 秒宽松，且自带句级时间戳。代价是必须按 1:1 实时率推流，
离线批处理慢；`send_speed` 最多调到 3（错误码 4000）。
凭据是 AppID + SecretId + SecretKey 三件套，**SecretKey 不是 `AKID` 开头**，
详见 `docs/SETUP.md` 第二·补节。

**引擎降级**：大模型引擎（`Hy-ASR-3.0-preview` / `16k_zh_large`）与标准引擎
（`16k_zh`）走两套资源包账本。大模型版无免费额度，未开通后付费时握手即
`4004`；`_connect()` 收到 `4003/4004` 会用 `fallback_engine` 重连一次并写
`engine_note`，多片长音频只提示一次。2026-11-06 实测：`16k_zh` 握手 `code 0`，
55 秒音频 3 倍速发送 18.9 秒出 3 句。

### 转写缓存

`data/transcripts/<clip_id>.json`，按片段 id 存。命中即跳过，不重复计费。

实测：50 片全量转写 1 分 39 秒；全缓存命中重跑 **2 秒**（快 50 倍）。

配套的 `data/durations.json`（`clip_id → durationMs`）在正常跑批时自动累积，
让 `pipeline.py --from-cache` 只靠缓存也能给出真实总时长（实测 288 片仍是「1 小时 19 分」）。

### AI 摘要链路（LLM，独立于 ASR）

```
data/transcripts ──> 清洗后的时间线 ──┬─> summary.hourly()  ──> data/hourly/<day>_<HH>.md
                                      └─> summary.daily()   ──> data/daily/<day>.md
                                                   │
                        llm.chat() ── backends 有序回落 ──┘
                              │
                              ├─ 看板：render 时按「缓存比最新转写新」复用，否则生成
                              └─ 管线：pipeline.py 每次按 stamp=0 重算，写进 Markdown 第二章
```

### 结果回流到 App（网盘当信箱）

App 与后端之间没有公网地址，手机也不一定和电脑同网，所以**复用音频上传的同一条网盘链路**
把结果送回去：

```
pipeline.py ──┐
              ├─> publish.py ──> <remote_dir>/<设备>/_摘要/<day>.json + <day>.md
server.py ────┘                        │
   （同步线程每 5 分钟，内容变了才传）    │
                                       ▼
                    App: BaiduPanReader.downloadText()
                         │  files/remote/<day>.json（本地缓存，离线可看）
                         ▼
                    SummaryActivity：统计 / 摘要 / 分时概要 / 时间线
```

- 打开「今日记录」时自动拉一次（10 分钟内不重复拉），顶部「同步」可手动重拉；
- 有电脑结果就以它为准（手机额度用尽时也能看到完整内容），没有才回落到本地转写；
- 去重看 `data/publish/.<day>.sha`（排除 `generated_at`），避免每 5 分钟重复上传。

要点：LLM 与 ASR 是两套独立额度，阿里欠费只影响这一层；
失败时 `llm.last_error()` 让页面显示「AI 概要不可用：<后端>：HTTP 400 Arrearage…」，
而不是空白。`trust_env=False` 保证只有显式 `proxy` 才走代理。

`llm.models` 可选，用于按任务分模型（如 `{"daily": "deepseek-v4-pro"}`）；
本项目统一用后端的 `deepseek-flash`，所以不配。`chat(model=...)` 只替换第一路后端的
model；后端条目支持 `thinking` / `reasoning_effort` / `extra` 透传。DeepSeek 模型默认
带思维链且 `max_tokens` 是「推理 + 正文」总预算，所以配置里统一 `thinking: disabled`，
否则 1200 额度会被推理吃光、`content` 返回空串（该情况按失败处理，不写缓存）。

### 幻觉过滤（三层）

Whisper 在低信噪比片段上会「编」内容，中文最典型是 YouTube 结尾语。

| 层 | 手段 | 实测效果 |
|---|---|---|
| 1 | `no_speech_prob > 0.6` / `avg_logprob < -1.0` / `compression_ratio > 2.4` | 拦掉大部分噪声段 |
| 2 | 短语黑名单（请不吝点赞 / 明镜 / 字幕由…） | 拦掉幻觉文本 |
| 3 | 句子级重复折叠（连续同一句 ≥3 次） | 拦掉「这个鱼」×7 这类卡带 |

23 个片段实测拦掉 39 条。换云端识别后该问题自然消失，但过滤逻辑保留作兜底。

### 页面数据口径

三个数字含义不同，容易混淆：

- **采集片段**：`.aac` 文件数，含噪声误触发
- **已解析**：有转写缓存的数量（空结果也算，代表"确认没人说话"）
- **对话条数**：过滤噪声后的有效句子数

## 五、并发与错误处理

| 场景 | 处理 |
|---|---|
| 插拔耳机 / 蓝牙切换 | `AudioRecord` 返回 `ERROR_DEAD_OBJECT` → 跳出内层循环 → 重开录音器 |
| 麦克风被占用（通话） | `openRecorder` 返回 null → 等 2 秒重试 |
| AAC 编码器不可用 | `open()` catch 异常 → 丢弃该片段 → 不影响采集线程 |
| 上传失败 | 保留文件，`attempts++`，20 次后跳过 |
| 网盘 token 过期 | 接口返回 errno → 单次上传失败，不影响其他片段 |
| 后端同步异常 | 线程内 catch，不中断循环 |

**没有做的**：全局崩溃上报、指标埋点、远端日志。这是有意不做的
（自用场景不需要），但对多设备部署是个缺口。

## 六、数据格式约定

对外契约只有一条：**文件名携带时间**。

```
20261106_095356_2374.aac
  └─日期──┘└─时间─┘└随机┘
```

后端解析文件名得到片段的绝对开始时间，不需要元数据文件。
这个选择让「删掉 .meta 也能重建时间线」，但也意味着**文件名一旦被改就失去时间信息**。

网盘目录结构（0.2.0 起按设备隔离）：

```
/录音记录/
  ├── 备用机/                        ← 设备名，默认是「机型-哈希」
  │   └── 2026-11-06/
  │       ├── 20261106_114547_1466.aac
  │       └── 20261106_114547_1466.txt   ← 转写文本，后端优先复用
  ├── 2026-11-06/                    ← 0.1.x 旧布局，仍会读取，按机型归为一台设备
  │   └── ...
  └── _状态/
      ├── 备用机.json                 ← 每台设备一个心跳文件，互不覆盖
      └── device.json                 ← 旧版单设备心跳
```

跨设备不会串：后端按 `<设备>/<日期>` 两层枚举，转写缓存也存在
`data/transcripts/<设备>/` 下；看板把设备名带在每一条记录上。

同步窗口默认回看 2 天（`server.py --days N`），跨过午夜后昨天最后上传的片段也能自动补齐。

## 七、性能数据

| 操作 | 耗时 | 环境 |
|---|---|---|
| 全量编译（增量） | 30–45 秒 | AGP 8.13.1 / Gradle 9.3.1 |
| 冷编译 | 2 分 18 秒 | 同上 |
| 50 片转写 | 1 分 39 秒 | 阿里云 API（0.2.0 历史实测，0.2.1 换百度后待复测） |
| 50 片缓存命中 | 2 秒 | 本地读 JSON |
| 页面首屏（含 LLM 小时概要） | 3–8 秒 | 有缓存后 <1 秒 |
| 心跳上报 | <1 秒 | 含网盘上传 |
