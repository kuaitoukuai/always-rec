# 部署与凭据获取

## 一、环境要求

**开发机**

| 项 | 要求 | 已验证版本 |
|---|---|---|
| JDK | 17+ | Temurin 21.0.12 |
| Android SDK | platform 36 + build-tools 36 | compileSdk 36 |
| Gradle | 8.11+ | 9.3.1 |
| AGP | 8.13.x | 8.13.1 |
| Kotlin | 2.2.x | 2.2.21 |
| Python | 3.10+ | 3.13.12 |

**手机**

- Android 8.0（API 26）以上，实测 Android 16
- 需要能持续供电或用得动一天（约 2.5%/小时）

**账号**

- **腾讯云「语音识别」（0.4.0 默认 ASR）**：标准引擎 `16k_zh` 每月 5 小时免费；大模型 2.0 引擎需开通后付费
- 百度智能云「语音技术」（备选）：短语音识别标准版，免费 5 万次 / 5 QPS；极速版需单独勾选接口
- Groq（备选，需代理）：`gsk_…` API Key，境外服务
- 百度网盘（免费账号即可，容量要够：约 350MB/天）
- 可选：阿里云百炼（仅用于 `qwen-plus` 生成概要，不是转写）

---

## 一·补、0.4.0 默认引擎与手机端切换

2026-11-07 用百度网盘 44 片真实录音做了两轮盲测（见根目录
`ASR三引擎对比评测报告.html`），腾讯 16k_zh 跨引擎 CER 0.9686，
低于百度 1.3978、Groq 3.2027，四个来源分层里全部最低。因此：

| 位置 | 默认值 | 怎么改 |
|---|---|---|
| 手机 App | **0.6.0 起默认不做本机转写**（只归档） | 设置页「本机转写」勾选后生效；引擎仍可在「识别引擎设置」里选 |
| 后端 `backend/config.json` | `asr.backend = "baidu"` | 改成 `tencent` / `groq` / `dashscope` 即可 |

> 手机只负责录 + 传，解析默认交给电脑：这样引擎欠费/被风控不会拖停上传。
> 想恢复"手机上看当天文字"，到设置页打开「本机转写」即可，归档逻辑不受影响。

**local.properties 新增键**（均已在 `local.properties.example` 列出）：

```properties
tencent.asr.appid=         # 腾讯云账号中心 APPID（纯数字）
tencent.asr.secret_id=     # AKID 开头
tencent.asr.secret_key=    # 32 位，仅创建时可见
groq.key=                  # 实验性，可留空
groq.proxy=                # host:port，手机端走代理时填
```

也可以一个 ASR 凭据都不填：装好 App 后在「识别引擎设置」里运行时输入
（存本机 SharedPreferences，会覆盖构建时注入的值），并用
**「用最近一段录音测试」**发一次真实调用验证。选中引擎缺凭据时会自动
回落到推荐顺序里第一个可用的引擎，不会让转写链停摆。

> ⚠️ 构建时注入的凭据会打进 APK，反编译可读（EVALUATION P0-1）。
> 自用原型可接受，对外发布必须改为只走运行时输入 + 加密存储。

> 控制台开通「后付费」或购买大模型 2.0 资源包后，可在设置页把腾讯引擎模型
> 切到 `Hy-ASR-3.0-preview`；未开通时会返回 `4004` 并自动降级回 `16k_zh`。

---

## 二、百度智能云语音凭据（备选转写引擎）

百度是**备选**引擎（最快、空结果更少）。同一套 AppID / API Key / Secret Key 要配两处：

| 位置 | 谁在用 | 说明 |
|---|---|---|
| `backend/config.json` → `asr.baidu.*` | 电脑端 pipeline / 看板 | 批处理与看板走这里 |
| `local.properties` → `baidu.asr.*` | **手机 App**（0.3.0 起） | 手机自己转写，不再依赖电脑 |

> 0.3.0 之前手机端用的是阿里 `qwen3-asr-flash`，欠费后手机一条都转不出来。
> 0.3.0 起手机自己转写；0.4.0 起默认改成腾讯，百度退为备选，
> 两者在 App 设置页都能随时切换，电脑不开也能出文字。

### 2.1 创建应用 —— 这一步最容易漏

1. 打开 [语音技术控制台](https://console.bce.baidu.com/ai-engine/speech/overview/index)
   左侧「应用管理 / 应用列表」→「创建应用」
2. 填名称（例：`20261106测试`）、描述（例：`语音转文字`）
3. **在「服务接口列表」里勾选「语音识别 → 短语音识别标准版」**
   （想用实时识别做备选，也一并勾上「实时语音识别」）
4. 点「立即创建」

> ⚠️ **漏勾第 3 步，后面全都跑不通。**
> 应用决定「能调哪些接口」，没勾语音接口时，用 API Key / Secret Key 换
> `access_token` 依然会成功，但一调识别就返回：
> ```
> {"err_msg":"6: No permission to access data","err_no":3302}
> ```
> 实时语音识别则是 `-3004 / 6: No permission to access data`。
> 官方错误码给的解法就是「对控制台内 app 进行编辑，添加语音权限」。
>
> **已经建好的应用也能补**：应用列表 → 找到该应用 → 编辑 →
> 在服务接口列表勾上语音识别 → 保存，无需重建、无需换 Key。
>
> **自检**：换 token 后看响应里的 `scope`。如果只有 `brain_ocr_*`
> 之类、没有任何语音权限，就说明没勾。

### 2.2 拿三个值

创建成功后在应用详情 / 列表里能看到：

| 字段 | 用途 |
|---|---|
| `AppID` | 实时识别 START 帧用；短语音 REST 接口不强制，但建议一起记下 |
| `API Key` | 换 access_token 的 `client_id` |
| `Secret Key` | 换 access_token 的 `client_secret` |

填进 `backend/config.json`：

```json
"asr": {
  "backend": "baidu",
  "baidu": {
    "app_id": "8140108",
    "api_key": "<你的 API Key>",
    "secret_key": "<你的 Secret Key>",
    "dev_pid": 1537,
    "cuid": "alwaysrec-backend",
    "chunk_seconds": 58,
    "qps": 5,
    "timeout": 60
  }
}
```

`access_token` 由后端自动换取并缓存（有效期 30 天），不用手工生成。

### 2.3 免费额度与计费

「资源管理」页可见：短语音识别标准版 **5 万次**免费、QPS 5；
扣费顺序 `免费资源 > 资源包 > 按量后付费`。
**按量后付费未开通时，额度用完只会报错，不会偷偷扣钱**——这对
「阿里那边没钱了」的场景反而更安全。按次不按秒，长片段切片也只多花 1~2 次。

实名认证（企业）可把免费额度提到 10 万次 / 10 并发；个人不认证也够用。

### 2.4 接口约束（后端已处理，了解即可）

| 约束 | 处理方式 |
|---|---|
| 只吃 pcm/wav/amr/m4a，不吃 ADTS AAC | PyAV 解码成 16k/16bit/单声道 PCM |
| 单次音频 ≤ 60 秒 | 超长在静音点切片，默认 58 秒一片 |
| 鉴权是 access_token，不是 Bearer | 进程内缓存，提前 1 小时刷新 |
| 5 QPS | 串行调用 + 节流 |

### 2.5 阿里云（可选，仅用于概要）

`llm` 段默认用 `deepseek-flash` 生成小时/日概要（0.2.2 起从 qwen-plus 切换），与转写完全解耦。
如果阿里账号整体欠费，把 `backend/config.json` 里的 `llm.enabled` 改成
`false` 即可，主链路（转写 → 时间线 → Markdown）不受影响。

---

## 二·补、腾讯云实时语音识别（0.4.0 默认后端）

`asr.backend = "tencent"` 走 `wss://asr.cloud.tencent.com/asr/v2/<appid>`，
默认引擎 `16k_zh`（标准版，每月 5 小时免费）；账号开通后付费后，
可在 App 设置页或 config 里切到 `Hy-ASR-3.0-preview` 大模型引擎。

> 状态：新密钥下**签名与握手已通过**（`code 0 success`），55 秒远场音频实测出句，
> pipeline 端到端跑通。唯一未直连的是「大模型引擎」缺资源包，已用自动降级兜住（见下）。

### 需要三样东西，缺一不可

| 字段 | 从哪拿 | 长什么样 |
|---|---|---|
| `app_id` | 账号中心 → 基本信息 → APPID | **纯数字**（本项目：`1301708938`） |
| `secret_id` | [API 密钥管理](https://console.cloud.tencent.com/cam/capi) | `AKID` 开头 36 位 |
| `secret_key` | **新建密钥时弹窗里那一次**（见下） | 32 位随机串，**不是 AKID 开头** |

> ⚠️ **SecretKey 事后查不到，这是腾讯云 2023-11-30 起的策略**：
> 控制台原话是「对所有主账号、子账号的密钥，关闭查询 SecretKey 的功能，
> **仅支持在创建时查看**，请及时保存 SecretKey」。密钥列表里只有
> SecretId / 备注 / 创建时间 / 最近访问时间 / 状态，**没有 SecretKey 列**。
>
> 所以已有密钥的 SecretKey 基本等于永久丢失，唯一解法是
> **新建密钥**：API 密钥管理 → 「新建密钥」→ 弹窗里一次性给出
> SecretId + SecretKey → 立刻复制保存（关掉就再也看不到）。
> 新建不会影响旧密钥，确认新密钥可用后可以再禁用旧的。

> ⚠️ 实测踩坑：一次贴了两行 `AKID…`，两行其实都是 SecretId，不是 SecretKey。
> 把其中一行当 SecretKey、两种组合交叉试，握手都返回 `code=4002 签名错误`。
> 判断标准很简单：**SecretId 一定 `AKID` 开头，SecretKey 一定不是**。
>
> 服务开通状态：语音识别控制台 →「开始使用 → 选择流量地区」显示
> **中国大陆实时流量：已开通** 即正常（本项目已开通）；未开通会返回
> `code=4003 AppID 服务未开通`。

### 引擎与资源包是两个独立账本（实测握手结论）

| 引擎 | 归属 | 握手返回 | 计费 |
|---|---|---|---|
| `Hy-ASR-3.0-preview` | 语音识别 2.0（大模型） | `4004 资源包耗尽` | 0.017 元/分钟（约 1.02 元/小时） |
| `16k_zh_large` | 语音识别 2.0（大模型） | `4004 资源包耗尽` | 同上 |
| `16k_zh` | 语音识别 1.0（标准） | `code 0 success` | 0.08 元/分钟（约 4.8 元/小时） |
| `16k_zh_video` | 仅录音文件识别 | `4001 参数不合法` | 实时接口不支持 |

免费额度只配了标准版：**实时语音识别每月 5 小时**、录音文件识别每月 10 小时、
一句话识别每月 5000 次（腾讯云计费文档）。大模型版**没有免费额度**，
必须开通后付费或买资源包，否则一律 4004。

> 所以「控制台显示实时流量已开通、却报资源包耗尽」不是配置错，
> 而是标准版与大模型版分账。控制台路径：语音识别 → 计费管理 → 开通后付费
> （新用户自 2022-05 起默认关闭后付费，资源包耗尽即停服）。

⚠️ **别被单价误导**：大模型版 0.017 元/分钟比标准版 0.08 元/分钟便宜约 4.7 倍。
真要长期跑量，应开通后付费直接用大模型引擎；免费的那 5 小时反而是贵的那一档。

### 自动降级（`fallback_engine`）

主引擎握手返回 `4003/4004` 时，后端自动用 `fallback_engine`（默认 `16k_zh`）
重连一次，stderr 打一行提示，识别照常出结果；`fallback_engine` 置空则关闭降级、直接报错。

```
[asr] 腾讯引擎 Hy-ASR-3.0-preview 不可用（code=4004 资源包耗尽…），自动降级到 16k_zh
```

开通后付费后不用改代码，大模型引擎自然直连。

### 配置

```json
"asr": {
  "backend": "tencent",
  "tencent": {
    "app_id": "1301708938",
    "secret_id": "AKID...",
    "secret_key": "<32 位随机串>",
    "engine_model_type": "Hy-ASR-3.0-preview",
    "fallback_engine": "16k_zh",
    "voice_format": 1,
    "needvad": 1,
    "send_speed": 3.0,
    "timeout": 120
  }
}
```

也支持环境变量 `TENCENT_ASR_APPID` / `TENCENT_ASR_SECRET_ID` /
`TENCENT_ASR_SECRET_KEY`（或标准的 `TENCENTCLOUD_SECRET_ID` / `TENCENTCLOUD_SECRET_KEY`）。

### 与百度的差别（后端已处理）

| 项 | 腾讯实时 WebSocket | 百度短语音 REST |
|---|---|---|
| 鉴权 | HMAC-SHA1 签名 | API Key + Secret Key 换 access_token |
| 上传 | 16k PCM，每 200ms / 6400 字节，1:1 实时率 | 整片 RAW POST |
| 单次上限 | 5 分钟（Preview 版） | 60 秒 |
| 时间戳 | 句级 start_time/end_time，后端换算成相对秒数 | 整片一句 |
| 凭据 | 后端放 `config.json`；App 侧经 `local.properties` → BuildConfig 注入（会进 APK，见「一·补」） | 同上 |

签名原文 = 除 `signature` 外所有参数按**字典序**排序拼成的 URL（不含 `wss://`），
`signature` 必须 urlencode（`+` `/` `=` 都要转），否则鉴权会偶发失败。
后端只带必填参数，`filter_*` 之类可选项通过 `extra_params` 传入并一起参与签名，
避免「URL 里有、签名原文没有」导致 4002。

**离线批处理的速度**：1:1 实时率意味着 1 小时录音要推 1 小时。
`send_speed` 可设 2~3 加速，但错误码 4000 明确写「1 秒内最多发送 3 秒音频」，
别超过 3，否则服务端主动断连。真要批量跑历史音频，百度短语音 REST 更快；
腾讯这个更适合近实时/想用混元大模型识别效果的场景。

### 自检

```bash
cd backend
PY="C:/Users/admin/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
$PY asr.py --backend=tencent                      # 取 test_clips 第一段
$PY asr.py test_clips/20261106_095251_2797.aac --backend=tencent
```

依次打印 引擎/降级备用、签名原文（截断）、signature urlencode 检查、
解码帧数、分片数、逐句结果；凭据不齐会直接列出缺哪几项，不发无效请求。

2026-11-06 实测输出（55.04 秒音频，3 倍速发送耗时 18.9 秒）：

```
引擎：Hy-ASR-3.0-preview（降级备用 16k_zh）
signature 已 urlencode：True
解码：55.04s → 276 帧 × 200ms，1 路流
识别：3 句
注意：Hy-ASR-3.0-preview code=4004 → 16k_zh
  [0.70~15.54] 是的，就在刚才，皇后提出要滴血验亲……
  [15.78~20.14] 与皇上情缘深重，谁知却会到如此地步。
  [20.56~47.36] 早知要被皇上疑心至此，情愿当初在凌云峰苦苦一生罢了……
```

### 常见错误码

| code | 含义 | 处理 |
|---|---|---|
| 4001 | 参数不合法（如实时接口传 `16k_zh_video`） | 换 `16k_zh` / 大模型引擎 |
| 4002 | 签名错误 / SecretId 与 SecretKey 不配对 | 核对密钥对、确认 signature 已 urlencode |
| 4003 | AppID 服务未开通 | 控制台开通语音识别 |
| 4004 / 4005 | 资源包耗尽 / 欠费 | 开通后付费或购买资源包；或让 `fallback_engine` 兜底 |
| 4007 | 音频解码失败 | 必须 16k/16bit/单声道 PCM，`voice_format=1` |
| 4008 | 超过 15 秒未发音频 | 检查 `send_speed` 与网络 |
| 6001 | 境外调用 | 关掉代理，国内站需直连 |

---

## 二·补二、Groq（备选后端，实测可用）

Groq `whisper-large-v3-turbo` 是百度的替补：**境外服务，必须能走代理**
（本机 `127.0.0.1:7897` 实测可通；沙箱内建的 `HTTP_PROXY` 会被挡成 403）。
把 `backend/config.json` 的 `asr.backend` 改成 `groq` 即启用。

### 获取 Key

1. 打开 [Groq 控制台 → API Keys](https://console.groq.com/keys)
2. 创建 Key，得到 `gsk_…` 字符串
3. 填进 `backend/config.json`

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

也支持环境变量 `GROQ_API_KEY` / `GROQ_PROXY`。

### 两个必知的坑

**1. 代理**：本机 `HTTP_PROXY` 指向沙箱代理，`api.groq.com` 会返回
`403 Forbidden {"error":{"message":"Forbidden"}}`（直连同样 403）。
实测显式走本机 Clash `http://127.0.0.1:7897` 才返回 200。
所以后端用 `Session(trust_env=False)` 绕开环境变量代理，
由 `asr.groq.proxy` 显式指定。**换机器时记得改这一项**；
留空就是纯直连（境内多半 403）。

**2. 音频格式**：Groq **不认裸 ADTS AAC**，只支持
flac / mp3 / mp4 / m4a / ogg / wav / webm。
后端 `GroqWhisper.to_wav()` 会先用 PyAV 解码成 16k/16bit/单声道 PCM
再包成 WAV 上传；服务端本来也会降采样到 16k 单声道，先做掉更小更快。

其它约束：免费 tier 单文件 **25 MB**（dev tier 100 MB）、最短 0.01 秒、
每次最低按 10 秒计费，`whisper-large-v3-turbo` $0.04/小时（216x 实时）。
本项目一片 5–60 秒、转码后不到 2 MB，天然不超限。

### 自检

```bash
cd backend
python asr.py --backend=groq
```

会打印转码后的 WAV 大小、模型、代理，并真实识别一片。
`403` 报错会直接提示配代理；`401` 提示 Key 失效。

### 2026-11-06 实测结果

| 项 | 结果 |
|---|---|
| `models` 接口 | 走 7897 → 200，可见 `whisper-large-v3-turbo` / `whisper-large-v3` |
| 转录接口 | 14.85 秒 WAV → HTTP 200，1.26 秒返回 |
| 批量 | `test_clips/` 前 8 片 **8/8 成功**，0.50–1.82 秒/片 |
| 幻觉过滤 | 拦掉 6 条（「字幕志愿者 杨茜茜」「请不吝点赞 订阅 转发…」等） |
| 端到端 | `pipeline.py --local ./test_clips --limit 5` → exit 0，生成时间线 Markdown |

Whisper 系列的中文远场仍有错字（「文档附件」→「问答复件」），
属于已知上限；作为零配置、低成本的兜底完全够用。想要更高精度，
等百度接口权限开通或阿里充值后把 `asr.backend` 切回去即可。

---

## 二·补三、AI 概要的 LLM（和转写是两套额度）

看板的「今日概要 / 每小时概要」、Markdown 的「二、AI 摘要」都走 LLM，
**和 ASR 完全是两个账号、两笔账**。所以会出现「转写好好的，但没有今日概要」。

2026-11-06 实测：阿里百炼欠费后，概要接口返回

```
HTTP 400 {"error":{"type":"Arrearage","code":"Arrearage",
"message":"Access denied, please make sure your account is in good standing"}}
```

此时转写（百度/腾讯）照常，只有概要空着。处理方式：换 LLM 后端。

### 当前配置（DeepSeek，实测可用）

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

- **统一用 `deepseek-flash`**（小时与全天同一档）。需要按任务分模型时再加
  `"models": {"hourly": "...", "daily": "..."}`，`model_for(task)` 取映射；
  没配就用后端的 `model`。
- `backends` 是**有序候选**，前一个失败自动换下一个；任一成功即返回。
- 每个后端可单独给 `api_key` / `proxy` / `max_tokens` / `timeout` /
  `thinking` / `reasoning_effort` / `extra`；`enabled:false` 可保留条目但不参与。
- 不写 `backends` 时仍兼容老的 `base_url` + `model` + `api_key_env`（单后端）。
- 一律 `trust_env=False`，只有显式配 `proxy` 才走代理 ——
  否则本机环境变量里的沙箱代理会把境外接口挡成 403。DeepSeek 国内直连，不配代理。

### ⚠️ DeepSeek 的 max_tokens 陷阱

`deepseek-flash` / `deepseek-v4-pro` **默认带思维链**，`max_tokens` 是
「推理 + 正文」的总预算。设 1200 时实测推理就吃掉 1080–1200 tokens，
`content` 返回空字符串、`finish_reason=length`，看起来像模型没响应。

两种解法（本项目用第一种）：

| 做法 | `deepseek-flash` 小时概要 | `deepseek-flash` 全天纪要 | `deepseek-v4-pro` 全天纪要 |
|---|---|---|---|
| `"thinking": {"type": "disabled"}` | 1.3–2.3 秒 | 2.3 秒 | 4.5–8.5 秒 |
| 不关思考，`max_tokens` ≥ 4000 | 6.2 秒 | 6.2 秒 | 39–47 秒 |

关闭思考后质量没有肉眼可见下降：全天纪要仍是 5 条要点 + 5 条待办，
抓到了权限、打印机、魔方图表、提醒事项、智能家居等真实事项。
返回 200 但 `content` 为空的情况已按失败处理，不会写进缓存。

### 模型选择实测（同一份 197 句全天转写）

| 模型 | 耗时 | 表现 |
|---|---|---|
| `deepseek-flash`（关思考）**本项目使用** | 1.6–2.4 秒 | 结构清晰、无废话；全天纪要 394 字 / 2.3 秒，5 条要点 + 5 条待办 |
| `deepseek-v4-pro`（关思考） | 8.5 秒 | 细节更足（带「11:50」「9号前」等时间点，待办收敛到 3 条），但不启用 |
| Groq `qwen/qwen3.8-27b` | 0.8–1.7 秒 | 中文自然，作为境外兜底；`max_tokens` 必须 ≤800（OTPM 上限 1000，1200 必 429） |
| Groq `openai/gpt-oss-120b` | 2.3 秒 | 会把电视剧/短视频噪声「脑补」成「数据库查询失败、基金融资数据」等不存在的事 |

结论：**全部任务统一 `deepseek-flash`**（快 3.7 倍，质量够用），Groq 仅作故障兜底，
`gpt-oss` 弃用。要更高细节时把后端 `model` 换成 `deepseek-v4-pro` 即可，代码不用改。

### 提示词要点

早期版本只说「忽略闲聊」，全天纪要里仍混进了「晚上吃烧烤、点水果茶」。
现行提示词额外加了两条，实测有效：一是明确「只保留工作/决策/约定/待办，
吃喝闲聊一律不写」，二是要求「每条要具体（谁、什么事、什么结论），
不要写『讨论了某事』这类空话」。

### 自检与排错

```bash
cd backend
$PY llm.py        # 打印后端链（含 thinking 状态）+ 真发一句请求
$PY summary.py    # 同上，另报 hourly/daily 各用哪个模型、缓存几份日纪要
```

看板不再「静默空白」：LLM 全挂时页面顶部会出现
「AI 概要不可用：deepseek：HTTP 401 …」，今日概要卡片显示占位文案，
每小时卡片显示「概要生成失败（见顶部提示）」。转写与时间线不受影响。

---

## 三、百度网盘 Cookie

这是最麻烦的一步。不需要申请 appKey，只要登录后的 cookie。

### 3.1 抓取

1. Chrome 登录 [pan.baidu.com](https://pan.baidu.com)
2. F12 打开开发者工具 → **Application** → **Cookies** → `https://pan.baidu.com`
3. 复制两个值：
   - `BDUSS` —— 很长一串，通常以 `9i` 开头
   - `STOKEN` —— 64 位十六进制
4. 再拿 `bdstoken`：在 Console 里执行

   ```js
   // 页面加载后，bdstoken 在全局变量里
   window.yunData ? window.yunData.MYBDSTOKEN : '没找到，试试刷新页面'
   ```

   或者看任意一个 `/api/list` 请求的 query 参数里的 `bdstoken`。

5. 存成 JSON：

   ```json
   {
     "logged_in": true,
     "bdstoken": "复制到的值",
     "cookies": {
       "BDUSS": "复制到的值",
       "STOKEN": "复制到的值"
     }
   }
   ```

   保存为 `baidu_cookies.json`，**放在仓库目录之外**（比如 `~/secrets/`）。

### 3.2 有效期

- `BDUSS` 通常几个月有效，改密码会立即失效
- `bdstoken` 会随会话变化，失效了重新抓一次
- **失效表现**：上传返回 `errno: -6`，页面显示设备离线

### 3.3 结果回写目录

同一套 cookie 还负责把解析结果送回手机：

```
<remote_dir>/<设备>/_摘要/<day>.json   App 拉取用（摘要 + 分时概要 + 时间线 + 统计）
<remote_dir>/<设备>/_摘要/<day>.md     与 output/<day>_<设备>.md 一致的备份

两台手机各读自己那一份，互不覆盖（0.2.2 起；之前是共享一份，谁后解析谁覆盖）
```

`config.json` 里 `baidu.publish_summaries` 控制（默认 `true`）。
目录由后端自动创建。

**0.2.2 起按设备隔离**：App 只读自己那一份 `<根>/<设备>/_摘要/<day>.json`，
payload 里的 `device` 字段对不上的一律不认。以前是全局共用一份，
两台手机同时录音时，谁后解析谁覆盖 —— 主力机上会看到备用机的数据。

App 侧要能读到，需要 `local.properties` 里的 `baidu.bduss` / `baidu.stoken`
与后端 `cookie_file` 是**同一个百度账号**——否则 `filemetas` 返回 `errno=-9`（文件不存在）。

### 3.4 安全提醒

`BDUSS` 等价于你的网盘登录态。一旦泄露，对方可以读写你**整个网盘**。

- 不要提交到 Git（`.gitignore` 已排除 `baidu_cookies.json`）
- 不要放在手机 APK 里分发（当前实现是 local.properties → BuildConfig，`LocalConfig.kt` 只读取（APK 可反编译提取），这是已知妥协）
- 建议单独注册一个只用于录音归档的网盘账号

---

## 四、编译与安装

### 4.1 配置凭据

后端：

```bash
cp backend/config.example.json backend/config.json
# 编辑 config.json：填 asr.groq.api_key、asr.groq.proxy 和 baidu.cookie_file 绝对路径
# 其余后端（baidu / tencent / dashscope）按需再填
```

当前默认 `asr.backend = "tencent"`（0.4.0 起，44 片网盘真实录音盲测里准确率最高，见「一·补」）。
想换百度就改成 `baidu`（最快、按次 5 万次免费，见「二」）；
想换境外 Groq 就改成 `groq` 并配好 `asr.groq.proxy`（见「二·补二」）。

App 侧不要改源码，写在根目录 `local.properties`（已被 `.gitignore` 忽略）：

```properties
sdk.dir=D:/tools/android-sdk
baidu.bduss=<你的 BDUSS>            # 192 字符，来自 cookies.BDUSS
baidu.stoken=<你的 STOKEN>          # 64 字符，来自 cookies.STOKEN
baidu.bdstoken=<你的 BDSTOKEN>      # 32 字符，来自 baidu_cookies.json 顶层 bdstoken
dashscope.key=                      # 留空 = 停用手机端即时转写
```

**必填项**（`local.properties`，构建时注入 BuildConfig，仓库里为空）：

| 键 | 用途 |
|---|---|
| `baidu.bduss` / `baidu.stoken` / `baidu.bdstoken` | 网盘上传与回读 |
| `baidu.asr.appid` / `baidu.asr.api_key` / `baidu.asr.secret_key` | **手机端自己转写**（0.3.0 起） |
| `deepseek.key` / `deepseek.model` | **手机端生成概要**（默认 `deepseek-flash`） |
| `dashscope.key` | 已欠费，仅作旧引擎兜底，可留空 |

> **取舍说明（重要）**：百度官方要求 AK/SK 不得硬编码进终端，把凭据打进 APK
> 属于已知妥协。之所以仍然这样做，是因为「手机自己解析」必须让手机直连识别服务；
> 只把凭据放后端，就退回到「电脑不开就没有文字」。
> 这个 App 是自己的私有工具、不分发，风险可控；如果将来要给别人用，
> 应该改成由后端签发短期 token（手机凭 token 调 ASR），而不是内置 AK/SK。
>
> 阿里那条旧链路（`dashscope.key`）保留但默认停用：`LocalAsr` 只在没配百度时
> 才会回落到它。

`app/build.gradle.kts` 会在构建时把这些值注入成 `BuildConfig.BAIDU_BDUSS` 等常量，
`LocalConfig` 只负责读取。这样仓库里可以公开，凭据只留在本机。

有网盘凭据时 `UPLOAD_MODE` 自动为 `baidu`，不需要手改。

### 4.1.1 给设备起名字（多台手机时必做）

网盘目录按设备隔离：`/录音记录/<设备名>/<日期>/`。默认设备名是「机型-哈希」，
想改成「备用机」「主力机」这种，装完 App 后执行：

```bash
adb shell "run-as com.daluo.alwaysrec sh -c 'echo 备用机 > files/device_name.txt'"
```

改完重启 App 生效，界面第二行会显示当前设备名。

### 4.2 编译

```bash
# 首次需要生成 wrapper
gradle wrapper --gradle-version 8.11

./gradlew assembleDebug
```

产物：`app/build/outputs/apk/debug/app-debug.apk`

### 4.3 安装（小米 / MIUI 特别注意）

`adb install` 在 MIUI 上大概率失败：

```
Failure [INSTALL_FAILED_USER_RESTRICTED: Install canceled by user]
```

即使开了「USB 安装」也可能被拦。可靠做法是绕过 adb 安装器：

```bash
adb push app/build/outputs/apk/debug/app-debug.apk /data/local/tmp/app.apk
adb shell "pm install -r -g /data/local/tmp/app.apk"
```

`-g` 会顺带授予麦克风和通知权限。

**注意**：重装后 MIUI 可能回收麦克风权限，需要 `pm grant` 或手动点授权。

---

## 五、国产 ROM 配置（必做）

不做这一步，录音会在几十分钟后被系统静默杀掉。

| 品牌 | 需要做的事 |
|---|---|
| 小米 / Redmi | 自启动、电池优化「无限制」、最近任务加锁 |
| 华为 / 荣耀 | 应用启动管理改为手动、允许后台活动 |
| OPPO / realme | 允许自启动、允许后台运行、关闭省电优化 |
| vivo / iQOO | 自启动、后台高耗电、后台运行 |

App 内置了跳转按钮（主页「打开自启动设置」「关闭电池优化」）。

**验证方法**：跑一天后看电脑看板的状态条。
如果心跳断超过 60 分钟，说明保活没过关。

---

## 六、后端部署

### 6.1 本机

```bash
cd backend
pip install -r requirements.txt
python server.py                    # http://127.0.0.1:8770
python server.py --port 9000        # 换端口
python server.py --host 0.0.0.0     # 局域网可访问（注意安全）
```

首次启动会立刻同步一次网盘，之后每 60 秒同步。

### 6.2 NAS / 服务器（可选）

```bash
# systemd 示例
[Unit]
Description=AlwaysRec Dashboard
After=network.target

[Service]
WorkingDirectory=/opt/always-rec/backend
ExecStart=/usr/bin/python3 server.py --host 0.0.0.0
Restart=always

[Install]
WantedBy=multi-user.target
```

如果暴露到公网，**必须加反向代理的 Basic Auth**，页面没有任何鉴权。

---

## 七、常见问题

**Q：页面显示「设备未上报」**
手机还没跑过带心跳的版本，或者心跳上传失败。
在手机上点「开始录音」会立刻触发一次心跳。

**Q：网盘里有 aac 但页面没有**
看「上次同步」时间。同步是 60 秒一次，也可以重启服务强制同步一次。

**Q：转写全是「Hmm.」「Cough.」**
麦克风被占用（比如在通话），或者环境噪声被当成人声。
检查是否在通话中。

**Q：小米手机录音几分钟就停**
保活没配好。见第五节。

**Q：`av.open() got an unexpected keyword argument 'metadata_errors'`**
PyAV 19 与 faster-whisper 1.2.1 不兼容。`avcompat.py` 已处理，
**但任何使用音频解码的模块必须在 import faster_whisper 之前 import 它**。

**Q：百度网盘上传失败 errno=-6**
BDUSS 失效，重新抓 cookie。

**Q：转写报 `3302 / 6: No permission to access data`**
应用没勾选语音识别接口，不是 Key 填错（能换到 token 就说明 Key 是对的）。
控制台 → 语音技术 → 应用管理 → 编辑应用 → 勾选「语音识别（短语音识别标准版）」→ 保存。
自检：换 token 的响应里 `scope` 若全是 `brain_ocr_*`，就是没勾。见第二节。

**Q：`3301` / 空结果**
这段没人说话或音频质量太差，后端按空处理，不算失败。

**Q：音频超过 60 秒会不会整段失败**
不会。后端会按静音点切成 ≤58 秒的片，逐片识别后按相对时间拼回时间线。

**Q：Groq 报 `403 Forbidden`**
`api.groq.com` 是境外服务，本机 `HTTP_PROXY` 指向的沙箱代理会拦。
在 `config.json` 里设 `asr.groq.proxy` 为可用代理（本机 Clash 是
`http://127.0.0.1:7897`），后端已用 `trust_env=False` 绕开环境变量代理。
换机器记得改这一项。`401` 则是 Key 失效，去 Groq 控制台重建。

**Q：Groq 返回空结果 / 全是字幕组结尾语**
Whisper 在纯噪声段会编出「请不吝点赞 订阅 转发」「字幕志愿者」这类文本。
后端已用 `no_speech_prob / avg_logprob / compression_ratio` + 短语黑名单
过滤，空结果代表「这段没人说话」，是有效结论，会写空缓存避免重复计费。
