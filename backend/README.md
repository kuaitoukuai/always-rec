# 后端：录音后处理管线

手机只负责录，这里负责把录音变成人能读的东西。

```
百度网盘 / 本地目录
      ↓ 收集 .aac 片段（文件名自带开始时间）
   转写（百度短语音识别标准版 / 腾讯混元实时识别 / 本地 whisper / Groq / 阿里云）
      ↓ 句级清洗（幻觉过滤、繁转简、重复折叠）
   时间线合并
      ↓
   output/YYYY-MM-DD.md
```

## 一、ASR 方案

> **当前默认 `tencent`（0.4.0 起）** —— 2026-11-07 用 44 片网盘真实录音做两轮盲测，
> 腾讯 16k_zh 跨引擎 CER 0.9686，低于百度 1.3978、Groq 3.2027，四个来源分层里全部最低。
> 手机 App 默认引擎同步改为腾讯，并可在设置页切换。
> 百度（最快）、Groq（需代理）、阿里（欠费）仍保留，`asr.backend` 可随时切回。

| 后端 | `asr.backend` | 输入 | 单次上限 | 说明 |
|---|---|---|---|---|
| **腾讯实时识别 16k_zh** | `tencent`（**默认**） | 16k 单声道 PCM | **5 分钟** | 盲测准确率最高；国内直连、每月 5 小时免费；实时推流约 8.8 秒/片；`4004` 自动降级 |
| 百度短语音识别标准版 | `baidu`（备选） | 16k/16bit/单声道 PCM | **60 秒** | 最快（约 1 秒/片）、免费 5 万次 / 5 QPS；空结果更少，超长自动切片 |
| Groq whisper-large-v3-turbo | `groq` | 16k/mono WAV | 25 MB / 文件 | 实测 8/8 通过，0.5–1.8 秒/片；$0.04/小时；需走代理 |
| 腾讯实时识别（混元/标准） | `tencent` | 16k 单声道 PCM | **5 分钟** | 签名已验证；`Hy-ASR-3.0-preview` 缺资源包时自动降级 `16k_zh`，见下节 |
| 阿里云 qwen3-asr-flash | `dashscope` | ADTS AAC 原样 | 约 2 分钟 | 中文远场效果最好，但额度耗尽 |
| 本地 faster-whisper | `local` | 任意 | 无 | 中文远场错字多，只适合近场 |

历史实测（同一段 50 秒远场对话，2026-11-06）：

| 方案 | 输出 | 耗时 |
|---|---|---|
| 本地 whisper **small** | 「宇宙你好 / 我看你們公務中好法 / 鐵盒 / 六成總提取問答附件」 | 3.5 分钟 / 6.6 分钟音频 |
| 阿里云 **qwen3-asr-flash** | 「余总你好，我看你们公众号发一篇档案管理系统上线的推文…」 | 25 秒 / 6.6 分钟音频 |

**本轮同片对比**（`test_clips/` 前 8 片，2026-11-06）：

| 项 | 百度短语音标准版 | Groq whisper-large-v3-turbo |
|---|---|---|
| 成功率 | 8/8（1 片空结果） | 8/8（3 片空结果） |
| 单片耗时 | 0.38–1.92 秒 | 0.36–1.44 秒 |
| 50.94 秒业务对话 | 整段连贯带标点：「一种你好，我看你们公众号发一篇档案管理系统上线的推文…然后再进行后续审核抽查」 | 分 3 句碎片：「项目性质在业务系统的流程中提取相应的问答复件 / 然后再进行后续深合抽查…」 |
| 噪声段 | 会吐「啊，好好好好好好嗯」「嗨嗯」等语气词 | 大多过滤为空（元数据阈值 + 黑名单） |
| 环境音 | 两者都会把电视剧/短视频「脑补」成不同台词，属已知问题 | 同左 |

结论（历史，2026-11-06 第一轮）：当时选了**百度作默认**——国内直连、无需代理、按次免费 5 万次、长句连贯；
Groq 作为不想用百度账号时的备选（但必须能走代理）。两者中文远场都有错字，
「文档附件」分别被识别成「问他父亲」/「问答复件」，属 whisper/通用模型的已知上限。

> ⚠️ **0.4.0 已推翻这个结论**：把腾讯也拉进来做三方同片对比后，
> 腾讯在锚点片命中 11/12（百度 9、Groq 5），44 片全面复测的跨引擎 CER 也是最低。
> 详细数据见根目录 `ASR三引擎对比评测报告.html` 与 `backend/eval_results/full_metrics.json`。

### 备选：Groq whisper-large-v3-turbo（实测可用）

配置（`backend/config.json`）：

```json
"asr": {
  "backend": "groq",
  "groq": {
    "api_key": "gsk-...",
    "model": "whisper-large-v3-turbo",
    "language": "zh",
    "proxy": "http://127.0.0.1:7897",
    "prompt": "",
    "timeout": 120
  }
}
```

两个实测踩到的坑，都由 `GroqWhisper` 消化掉：

1. **Groq 不认裸 ADTS AAC**（只支持 flac/mp3/mp4/m4a/ogg/wav/webm）。
   原实现直接把 `.aac` 以 `audio/aac` 上传，必然失败。现在 `to_wav()`
   先用 PyAV 解码成 16k/16bit/单声道 PCM 再包 WAV —— 服务端反正也会
   降采样到 16k 单声道，先做掉反而更小更快（14.85 秒 → 475 KB）。
2. **代理劫持**：本机 `HTTP_PROXY` 指向沙箱代理，`api.groq.com` 一律返回
   `403 Forbidden`；显式走 Clash `http://127.0.0.1:7897` 才通（models 接口 200）。
   所以后端用 `Session(trust_env=False)` 绕开环境变量代理，
   改由 `asr.groq.proxy` 显式指定；403 报错里会直接给出这条提示。

`verbose_json` 带回的 `no_speech_prob / avg_logprob / compression_ratio`
会喂给 `_is_junk()`，与本地 whisper 共用同一套幻觉过滤。
本次还把实测出现的「字幕志愿者」加进了黑名单。

**2026-11-06 实测**（`test_clips/` 前 8 片）：

| 项 | 结果 |
|---|---|
| 成功率 | **8/8** |
| 单片耗时 | 0.50 – 1.82 秒（含网络往返） |
| 幻觉过滤 | 拦掉 6 条：「字幕志愿者 杨茜茜」「请不吝点赞 订阅 转发…」「字幕提供」「嘿」 |
| 端到端 | `pipeline.py --local ./test_clips --limit 5` → exit 0，生成带时间线 Markdown |
| 质量 | 远场中文可用但有错字（「文档附件」→「问答复件」），符合 whisper 系列已知上限 |

免费 tier 单文件 25 MB、最低按 10 秒计费、`$0.04`/小时（turbo）。
自检：`python asr.py --backend=groq`

## 二、备选引擎：百度短语音识别标准版（实测可用）

`asr.py::BaiduShortASR` 把三个协议差异全部吃掉，上层 `pipeline.py` / `server.py` 无需改动：

1. **AAC → PCM**：采集端是 ADTS AAC，百度只吃 pcm/wav/amr/m4a。
   用 PyAV 解码并重采样成 16kHz 单声道 16bit 小端 PCM（`decode_pcm`），不启 ffmpeg 子进程。
2. **60 秒上限**：手机端单片上限 2 分钟。超长时在末尾 6 秒窗口内找能量最低的
   20ms 帧切开（`split` / `_quiet_cut`），避免把一句话劈断；每片的 `start`
   是相对片段开头的秒数，时间线不会错位。默认 `chunk_seconds=58`，留 2 秒余量。
3. **鉴权**：用 `AppID / API Key / Secret Key` 换 `access_token`（30 天有效），
   进程内缓存、提前 1 小时刷新。请求走 RAW 方式，音频直接放 body，
   不做 base64（省 1/3 膨胀），`Content-Type: audio/pcm;rate=16000`。
4. **错误码**：`3301`（音频质量差）、`3307`（引擎识别出错，官方注明「可能
   原始音频质量过差」）重试一次后仍按**空结果**处理 —— 这很关键，若抛异常
   pipeline 会跳过且不写空缓存，同一段每次重跑都要重新计费；`3303` 服务端
   繁忙原样重试一次；`110` / `111` 刷 token 重试；`3302` 权限错误给出
   控制台操作指引；`3304` / `3305` 超配额直接报错。
5. **节流**：按 `qps`（默认 5）串行间隔，避免触发免费额度并发限制。

配置（`backend/config.json`）：

```json
"asr": {
  "backend": "baidu",
  "baidu": {
    "app_id": "<纯数字 AppID>",
    "api_key": "...",
    "secret_key": "...",
    "dev_pid": 1537,
    "cuid": "alwaysrec-backend",
    "chunk_seconds": 58,
    "qps": 5,
    "timeout": 60
  }
}
```

也支持扁平写法 `asr.baidu_api_key` / `asr.baidu_secret_key`，或环境变量
`BAIDU_ASR_API_KEY` / `BAIDU_ASR_SECRET_KEY`。

`dev_pid` 可选：1537 普通话（默认，带标点）/ 1737 英语 / 1637 粤语 / 1837 四川话。

### 备选：腾讯云实时语音识别（2026-11-06 实测可用）

`asr.backend = "tencent"`，走 `wss://asr.cloud.tencent.com/asr/v2/<appid>`。
特点是有**句级时间戳**、支持 5 分钟音频，但要按 1:1 实时率推流，
离线批处理比百度 REST 慢（55 秒音频发送 3 倍速仍需 18 秒）。

```json
"asr": {
  "backend": "tencent",
  "tencent": {
    "app_id": "1301708938",
    "secret_id": "AKID...",
    "secret_key": "<32 位随机串，与 SecretId 配对>",
    "engine_model_type": "Hy-ASR-3.0-preview",
    "fallback_engine": "16k_zh",
    "voice_format": 1,
    "needvad": 1,
    "send_speed": 3.0,
    "timeout": 120
  }
}
```

签名 = 除 `signature` 外全部参数按字典序拼成 URL（不含 `wss://`），
用 SecretKey 做 HMAC-SHA1 → base64 → **urlencode**。后端只带必填参数，
可选参数走 `extra_params` 并一起参与签名。`send_speed` 最多 3（错误码 4000
规定 1 秒内最多发 3 秒音频）。

**引擎与资源包是两套账**（实测对比，握手返回码即结论）：

| 引擎 | 归属 | 握手返回 | 计费 |
|---|---|---|---|
| `Hy-ASR-3.0-preview` | 语音识别 2.0（大模型） | `4004 资源包耗尽` | 0.017 元/分钟，**无免费额度** |
| `16k_zh_large` | 语音识别 2.0（大模型） | `4004 资源包耗尽` | 同上 |
| `16k_zh` | 语音识别 1.0（标准） | `code 0 success` | 0.08 元/分钟，**每月 5 小时免费** |
| `16k_zh_video` | 仅录音文件识别 | `4001 参数不合法` | 实时接口不支持 |

所以配置里加了 `fallback_engine`（默认 `16k_zh`）：主引擎返回 `4003/4004` 时
自动降级重连一次，stderr 打一行提示，识别照常出结果。等控制台
「语音识别 → 计费管理 → 开通后付费」生效后，把 `engine_model_type` 留在
大模型引擎即可直连，无需改代码。`fallback_engine` 留空则关闭降级、直接报错。

⚠️ 注意扣费反直觉：大模型版 **0.017 元/分钟（1.02 元/小时）** 比标准版
**0.08 元/分钟（4.8 元/小时）** 便宜约 4.7 倍。真要长期用，应开通后付费走大模型引擎，
免费额度那个 5 小时反而是「贵的那档」。

**凭据三件套**：AppID（纯数字，账号中心）、SecretId（`AKID` 开头）、
SecretKey（32 位随机串，**不是** `AKID` 开头，判断标准就这一条）。

⚠️ **SecretKey 事后查不到**：腾讯云 2023-11-30 起关闭了 SecretKey 查询，
「仅支持在创建时查看」，密钥列表里没有 SecretKey 列。旧密钥只能**新建**，
在弹窗里当场复制两份。详见 `docs/SETUP.md` 第二·补节。

自检：

```bash
python asr.py --backend=tencent          # 自动取 test_clips 第一段
python asr.py 某段.aac --backend=tencent
```

**实测记录**（2026-11-06，账号「碎&觉醒.」APPID 1301708938）：

| 项 | 结果 |
|---|---|
| 签名 / 握手 | `code 0 success`（新密钥一次通过，不再 4002） |
| 55 秒远场电视剧音频 | 3 句、句级时间戳、`0.70~47.36` 覆盖连续 |
| 耗时 | 发送 3 倍速 18.9 秒（1:1 需 55 秒） |
| 识别质量 | 语义连贯、有标点，人名/术语有错（「甄嬛」听成「橘猫」一类），与百度同档 |
| pipeline 端到端 | 3 片跑通，`output/2026-11-06.md` 正常生成 |

## 二·补、AI 概要（LLM 后端，与 ASR 完全独立）

看板的「今日概要 / 每小时概要」和 Markdown 里的「二、AI 摘要」都由 LLM 生成，
走的是**另一套账号额度**：最初是阿里百炼 `qwen-plus`，2026-11-06 阿里欠费后
（`HTTP 400 {"type":"Arrearage"}`）先切 Groq，当晚又切到 **DeepSeek**（国内直连、
不用代理，是目前唯一的首选）。

DeepSeek 同一把 Key 下有 `deepseek-flash` 和 `deepseek-v4-pro` 两个模型，
**本项目只用 `deepseek-flash`**（小时与全天都同一档，配置最简）：

| 用途 | 模型 | 实测（今天 197 句 / 8100 字输入） |
|---|---|---|
| 小时概要 + 全天纪要 | `deepseek-flash` | 小时 0.7–2.3 秒；全天纪要 2.3 秒 / 394 字 |
| 备（境外、需代理） | Groq `qwen/qwen3.8-27b` | 0.5–1.7 秒，中文自然；`max_tokens` 必须 ≤800 |
| 停用 | 阿里百炼 `qwen-plus` | 欠费，`Arrearage` |

> `deepseek-v4-pro` 质量略高（带具体时间点、待办更少更准，8.5 秒 / 433 字），
> 但默认不启用。想换只需把后端里的 `model` 改成 `deepseek-v4-pro`，
> 或用 `llm.models` 只给某一任务指模型。

```json
"llm": {
  "enabled": true,
  "backends": [
    {"name": "deepseek", "base_url": "https://api.deepseek.com",
     "model": "deepseek-flash", "api_key": "sk-...",
     "thinking": {"type": "disabled"}, "max_tokens": 1200},
    {"name": "groq-qwen", "base_url": "https://api.groq.com/openai/v1",
     "model": "qwen/qwen3.8-27b", "api_key": "gsk_...",
     "proxy": "http://127.0.0.1:7897", "max_tokens": 800},
    {"name": "dashscope", "enabled": false,
     "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen-plus", "api_key_env": "DASHSCOPE_API_KEY"}
  ]
}
```

需要按任务分模型时才加 `"models": {"hourly": "...", "daily": "..."}`：
`llm.chat(prompt, model=llm.model_for("daily"))` 会把第一路后端的 model 换掉，
其余参数（含 thinking）沿用；没配就用后端自己的 `model`。
老的扁平写法（`base_url` / `model` / `api_key_env`）仍兼容，当作单后端。

⚠️ **DeepSeek 的两个坑（都踩过）**：

1. **`max_tokens` 是「思维链 + 正文」的总预算**。`deepseek-flash` /
   `deepseek-v4-pro` 默认带思维链，设 1200 时推理就吃掉 1080～1200 tokens，
   正文返回空字符串且 `finish_reason=length`。两种解法：`"thinking":
   {"type": "disabled"}`（快且够用，本项目采用），或把 `max_tokens` 抬到 4000 以上。
   关思考后同一份输入：flash 1.6 秒 / v4-pro 4.5 秒（开思考时 v4-pro 要 39～47 秒）。
2. **返回 200 但 `content` 为空要当失败**，否则会把空串写进缓存，看板显示空白。

其余要点：

- `llm.chat()` 一律 `trust_env=False`：本机环境变量 `HTTP_PROXY` 指向沙箱代理，
  会把境外接口挡成 403/超时，只有显式配了 `proxy` 才走代理（DeepSeek 国内直连，不配）。
- **失败不再静默**：原因记在 `llm.last_error()`，看板顶部弹一条
  「AI 概要不可用：deepseek：HTTP 401 …」，今日概要卡片显示占位，转写与时间线不受影响；
  空内容会明确写成「推理已用 N tokens，请调大 max_tokens 或关闭思考」。
- **Groq 后备的隐形坑**：`qwen/qwen3.8-27b` 的 OTPM 上限是 1000，
  `max_tokens=1200` 会稳定 429（备用链等于形同虚设），所以固定写 800。
- 缓存：`data/hourly/<day>_<HH>.md`、`data/daily/<day>.md`。看板按「缓存是否比
  最新转写新」决定复用（不重复计费）；`pipeline.py` 跑批时按 `stamp=0` 每次重算。
- 概要生成逻辑抽到 `summary.py`，看板与管线共用，避免两套口径。

自检：

```bash
python llm.py          # 打印后端链（含 thinking 状态）+ 发一句真实请求
python summary.py      # 同上，另报 hourly/daily 各自用哪个模型、缓存数量
```

## 二·补二、结果回写到网盘（给 App 读）

命令行和看板产出的东西原本只有电脑上看得到，手机 App 拿不到。
现在把每天的解析结果写回**同一条网盘链路**，App 直接拉：

```
<remote_dir>/<设备>/_摘要/<day>.json   App 解析用（摘要 + 分时概要 + 时间线 + 统计）
<remote_dir>/<设备>/_摘要/<day>.md     给人看的备份，与 output/<day>_<设备>.md 一致
```

不需要手机和电脑同一网络，也不需要公网地址。开关在 `config.json`：

```json
"baidu": {
  "cookie_file": "...",
  "remote_dir": "/录音记录",
  "publish_summaries": true
}
```

`publish_summaries=false` 或没配 `cookie_file` 时静默跳过，本地产出不受影响。

触发点有两处：

| 入口 | 时机 |
|---|---|
| `pipeline.py`（含 `--from-cache`） | 生成完 Markdown 后立即回写，失败只打印一行提示 |
| `server.py` 的同步线程 | 每 5 分钟检查一次「已有日概要」的日子，内容变了才回写 |

**去重**：`data/publish/.<day>.sha` 存内容指纹（排除 `generated_at`，
否则每次都不同）。看板每 5 分钟跑一遍也不会重复上传同样 28KB。

JSON 结构（`schema=1`，App 端字段与 `SummaryActivity` 对齐，改字段要同步改两边）：

```json
{
  "schema": 1,
  "day": "2026-11-06",
  "generated_at": "2026-11-06T17:46:19",
  "model": "deepseek-flash",
  "stats": {"clips": 288, "duration_sec": 4791, "duration_text": "1 小时 19 分",
            "lines": 197, "range": "11:45:47 ~ 16:53:42"},
  "summary": "要点：1. ……",
  "hours": [{"hour": 11, "summary": "……"}],
  "timeline": [{"t": "11:45:47", "text": "哦。"}]
}
```

实测：当天 288 片 / 197 句 → JSON **28,184 字节**、md 19,002 字节，
上传约 2 秒；App 端拉取后统计、概要、分时概要、197 条时间线全部正常显示。

自检（只打印路径与体积，不上传）：

```bash
python publish.py
```

## 三、用法

```bash
PY="C:/Users/admin/.workbuddy/binaries/python/envs/default/Scripts/python.exe"

# 处理本地目录
$PY pipeline.py --local ./test_clips

# 从百度网盘拉取（按日期目录）
$PY pipeline.py --pan
$PY pipeline.py --pan --date 2026-11-06

# 只跑前 3 片，验证配置
$PY pipeline.py --local ./test_clips --limit 3

# 音频已删/换机器，只靠 data/transcripts 缓存重建 Markdown（不转写、不花钱）
$PY pipeline.py --from-cache
```

输出在 `output/YYYY-MM-DD.md`，已处理的片段记录在 `data/state.json`，重跑不会重复转写（删掉它可强制重跑）。

`--from-cache` 的时长优先读 `data/durations.json`（正常跑批时会自动累积真实
`durationMs`）；没有记录才退回「该片最后一句的 end」估算，并在概览里标「（估算）」。
2026-11-06 实测：288 片 / 197 句，重建后概览仍是「1 小时 19 分」，与真实时长一致。

### 留档库（SQLite，0.5.0 新增）

每次跑批结束会自动把 `data/` 下的转写缓存、音频清单、成稿并进 `data/alwaysrec.db`，
所以正常流程不用管它。单独用：

```bash
$PY db.py --stats                 # 库里有几天、几片、几句、多少判废
$PY db.py --import                # 手动全量导入（幂等，可反复跑）
$PY db.py --day 2026-11-06        # 打印某天的保留句子
$PY db.py --backup                # 立刻打一份快照（自动保留最近 7 份）
```

三张表：`clips`（每片一条，含 `raw_json` 原始转写全文）、
`segments`（每句一条，含 `clean_text` 与判废原因）、`daily_reports`（每天每设备的成稿与结构化 payload）。

保护规则：导入只增不删，**库里的成稿比磁盘文件新时不允许被旧文件覆盖** ——
`data/publish/2026-11-06_备用机.md` 只有 9 字节，一导入就会把完整成稿盖没，这条规则专门挡它。

## 四、文件说明

### 主链路（跑 pipeline / server 必须）

| 文件 | 作用 |
|---|---|
| `pipeline.py` | 主流程：收集 → 转写 → 清洗 → 合并 → AI 摘要 → 输出 |
| `server.py` | 看板服务 + 同步线程 + 小时/日概要 |
| `textclean.py` | 转写文本清洗：折叠重复字、去语气词、两条判废规则（0.5.0 新增） |
| `db.py` | SQLite 留档库：幂等导入、日报落库、每日快照（0.5.0 新增） |
| `asr.py` | 五种转写后端 + 幻觉过滤 + AAC 解码/切片 + 腾讯 HMAC-SHA1 签名 |
| `llm.py` | OpenAI 兼容 LLM 调用，多后端顺序回落 + 失败原因可见 |
| `summary.py` | 小时/日概要生成与缓存，看板与管线共用 |
| `publish.py` | 把当天结果写成 JSON/MD 回写网盘 `<设备>/_摘要/`，供 App 拉取（带内容指纹去重） |
| `baidu_pan.py` | 百度网盘客户端（网页版接口 + BDUSS cookie） |
| `avcompat.py` | PyAV 19 与 faster-whisper 1.2.1 的参数不兼容垫片 |
| `config.example.json` | 配置模板（复制成 `config.json` 后填真实值） |

### 工具与运维（按需单跑）

| 文件 | 作用 |
|---|---|
| `build_dashboard.py` | 生成单文件离线数据大屏（`--day` / `--json-only` / `--device`） |
| `dashboard_template.html` | 大屏模板，数据内嵌，不连 CDN |
| `fetch_pan_fast.py` | 8 线程并行下载网盘音频，只下不转写 |
| `clean_dups.py` | 清理 `_摘要`/`_状态` 里被 `/api/create` 自动改名产生的副本（默认只列不删，`--apply` 才动手） |
| `check_dashboard.py` | 大屏回归检查：Playwright 打开、点关键交互、断言控制台零报错 |
| `mimo_asr.py` | 音频转 16k wav base64 的工具（MiMo 用） |
| `migrate_dir.py` | 0.1.x 旧目录布局 → 多设备布局的一次性迁移 |

### 评测与对抗性审查（可选，产生真实对话数据）

| 文件 | 作用 |
|---|---|
| `fetch_eval_samples.py` | 从网盘按来源抽样，落到 `eval_samples/` |
| `asr_eval.py` | 10 片同片对比（百度 / 腾讯 / Groq） |
| `asr_eval_full.py` | 44 片跨设备跨日期全面复测，算跨引擎 CER |
| `build_report_html.py` | 把 `eval_results/metrics.json` 渲染成自包含 HTML 报告 |
| `adversarial_check.py` | 50 轮对抗性回归断言 |
| `adversarial_fix.py` | 2026-11-07 那批缺陷的幂等补丁（命不中就报 MISS） |
| `build_audit_report.py` | 把检查结果 + 缺陷清单渲染成 HTML |

> **隐私边界**：`eval_samples/`、`eval_results/`、`data/`、`output/` 里都是真实录音与转写原文，
> `.gitignore` 已全部排除，**不要提交**。公开的评测结论见 `docs/ASR-BENCHMARK.md`。

## 五、几个必须知道的坑

**1. 百度应用必须勾选语音识别接口（否则 3302）**
创建应用时「服务接口列表」是空的或没勾语音，换 token 会成功，但调用一律返回：

```
{"err_msg":"6: No permission to access data","err_no":3302}
```

实时语音识别则是 `-3004 / 6: No permission to access data`。
排查办法：看 token 响应的 `scope` 里有没有语音权限；没有就说明应用没勾。
修复：控制台 → 语音技术 → 应用管理 → 编辑应用 → 勾选「语音识别（短语音识别标准版）」→ 保存。
详见 `docs/SETUP.md` 第二节。

**2. PyAV 19 与 faster-whisper 1.2.1 不兼容**
`av.open()` 在 PyAV 19 移除了 `metadata_errors` 参数，而 faster-whisper 仍在传。
`avcompat.py` 做了垫片，**任何用到音频解码的模块都必须在
import faster_whisper 之前 import 它**。百度后端也依赖 `av`，同样先导入垫片。

**3. Whisper 幻觉**
低信噪比片段上 Whisper 会编出「请不吝点赞订阅转发打赏」这类 YouTube 结尾语。
`asr.py` 里有三层过滤：`no_speech_prob / avg_logprob / compression_ratio`
\+ 短语黑名单 + 句子级重复折叠。换成云端后自然消失，但过滤逻辑保留作兜底。

**4. 别把静音段传上去**
百度按「次」计费，虽然免费额度有 5 万次，但手机端 VAD 已经砍掉约 80% 无效音频。
后端还会优先复用手机上传的同名 `.txt`，命中就不再调 API。

**5. 腾讯云签名与实时率**
`signature` 一定要 urlencode（`+` `/` `=` 都要转），且签名原文必须包含
URL 里的所有参数（除 signature 本身），否则 `4002`。另外音频要按
1:1 实时率推（200ms / 6400 字节），发太快会 `4000`、间隔超 6 秒会断连。

## 六、密钥说明

`config.json` 保存 Groq API Key、百度语音的 API Key / Secret Key、腾讯云的
AppID / SecretId / SecretKey 和百度网盘 cookie 文件路径，
**该文件已被 `.gitignore` 排除，不会提交**。首次使用请：

```bash
cp config.example.json config.json
# 填入 asr.baidu.* / asr.tencent.* 与 baidu.cookie_file 绝对路径
```

百度官方明确要求 **AK/SK 不要硬编码进 App 或终端**。后端凭据只放 `config.json`；
0.3.0 起手机端自己转写，App 侧凭据经 `local.properties` → BuildConfig 注入，
属于已知安全妥协（见 docs/EVALUATION.md P0-1），对外发布前必须改掉。百度网盘走 cookie 不走 key：`baidu.cookie_file` 指向
`baidu_cookies.json`，BDUSS 通常几个月有效，过期需重新抓一次。

## 七、成本

**Groq（备选）**按音频时长计费：`whisper-large-v3-turbo` $0.04/小时、
216x 实时；免费 tier 单文件 25 MB，每次最低按 10 秒计。
本项目一片通常 5–60 秒、转码后不到 2 MB，一天几百片成本可忽略。
注意它是境外服务，需要 `asr.groq.proxy` 指向可用代理。

**百度短语音识别标准版**按「调用次数」计费：免费 5 万次、5 QPS，
扣费顺序是「免费资源 > 资源包 > 按量后付费」。
**按量后付费当前未开通**，所以免费额度用完会直接报错，不会静默产生账单。
一天几百个片段、每片最多 2~3 次请求，免费额度足够跑很久。

## 八、还没做

- [x] 百度识别质量与 Groq 的同片对比实测（2026-11-06 完成，见第一节）
- [ ] 说话人分离（谁在说）
- [ ] 环境音与本人对话的区分（电视、短视频会被当成内容）
- [ ] 分层摘要（片段 → 小时 → 日）
- [ ] 时间线 embedding + 自然语言检索
