# Changelog

本项目遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [未发布] — 单文件数据大屏

- 新增 `backend/build_dashboard.py` + `backend/dashboard_template.html`：
  读 `alwaysrec.db` 生成**离线单文件**大屏（约 200 KB，数据内嵌，无 CDN）。
- 分析维度：6 个 KPI、全天时序（片段级柱状 + 静默缺口）、片段去向（有效/噪声/空转写）、
  按小时堆叠、时长分布、缺口 TOP8、热词 TOP20（jieba + 停用词）、话题归并、
  连续采集会话、AI 摘要/小时纪要、数据体检（覆盖率、转写成功率、判废率、音频留存、码率）。
- 明细表覆盖全部片段：搜索、状态/小时/话题联动筛选、行内展开原始转写与判废原因、CSV 导出。
- 附 `--day`（指定日期）、`--json-only`（只出 JSON）与 `check_dashboard.py`（Playwright 回归，控制台零报错）。
- 当日口径实测：288 片 / 79.9 分钟 / 197 句（保留 118）/ 空转写 98 片 / 覆盖率 25.9%。
- **多设备**：顶部设备切换 + 设备对比卡（片段/时长/覆盖率/有效句/保留率/空转写率），各设备独立统计；
  `--device` 可只导出单台。修掉小时纪要串设备：`data/hourly/` 根目录的旧缓存只在当天单设备时兜底。
- 新增 `fetch_pan_fast.py`：8 线程下载网盘音频（非会员单线程约 30KB/s，实测 85.2MB / 107s / 0.8MB/s），
  下完再 `pipeline --pan` 自动跳过已存在文件只补转写。
- 2026-11-06 数据补齐：**主力机 644 片 / 5:49:21 / 445 句有效**（09:46–22:55），
  **备用机 339 片 / 1:34:42 / 142 句有效**（11:45–17:48），共 983 片；
  复用手机上传的 179 个 `.txt`（104 个为空=确认无人说话），补转 516 片。

## [0.5.0] - 2026-11-12 — 降噪优先：砍 VAD 误采、默认转百度、历史数据落库

先把 288 片真实录音（79 分钟、179 个 aac）量了一遍，再决定改什么，不猜：

- ASR 返回空结果 91 片（32%），纯语气词 71 片（25%），合计 **56% 的片段没有可用文字**；
- 语气词占全部字符 8.7%（405/4639，其中「嗯」274 个），中位字符密度 0.46 字/秒；
- 中位信噪比 **8.0 dB**，68% 的片段低于 10 dB；
- 同源 PCM 重编码实测：32 kbps AAC 的编码失真折合 SNR 21.5 dB，64 kbps 为 42.9 dB。
  编码噪声比环境噪声低 13 dB，把码率翻倍只能把总信噪比从 7.81 抬到 7.99 dB（+0.18 dB）。

结论：**码率不是瓶颈，远场噪声和 VAD 误采才是**。所以这版重点不在编码参数，
在「别把噪声送进 ASR」和「别把语气词写进纪要」。

### 变更（App 侧）

- `RecConfig`：`bitRate` 32k → **64k**（每天多 11 MB，BT 成本换掉一个短板）；
  `prerollMs` 8000 → **2000**、`hangoverMs` 5000 → **2500**、`onsetMs` 60 → **120**。
  实测每次误触发会带出 8 秒静音，压到 2 秒后单片平均少 6 秒，
  推流时长预计 79 → 40 分钟/天。
- `AsrSettings.DEFAULT` 改为 **BAIDU**（腾讯免费额度已耗尽，握手返回 4004）；
  `FALLBACK` 顺序改为 百度 → 百度极速版 → 腾讯 → 阿里 → Groq。
- 新增 `AsrSettings.migrateDefault()`：覆盖安装会保留 SharedPreferences 里的
  `"tencent"`，光改默认值对老机器无效。首次启动做一次性迁移，之后不再干预用户选择。
- `BaiduAsr`：极速版 `pro_api` 的 `dev_pid` 从写死的 1537 改为 **80001**
  （标准版仍 1537），原来选「极速版」必然报参数错误。

### 变更（后端）

- 新增 `textclean.py`：折叠三连以上重复字（「嗯嗯嗯嗯」→「嗯」）、
  按标点切句后丢掉纯语气词分句、掐头去尾但给实词留 2 个字（「好啊」不动）。
  另有 `junk_reason()` 两条判废规则：整句只剩语气词；去语气词后 ≤2 字且片段 ≥10 秒。
- `pipeline.build_timeline()` / `collect_cached()` 接入清洗与判废，两条路径口径一致；
  跑批时打印判废条数与原因分布。实测 197 句 → **118 句**，字符减少 14%。
- 新增 `db.py`：SQLite 留档库（`data/alwaysrec.db`），三张表
  `clips` / `segments` / `daily_reports` + `meta`。
  - 导入幂等，只增不删，源文件只读不改；
  - `clips.raw_json` 额外存一份原始转写文本，文件丢了库里还有；
  - `import_disk()` 把 `data/transcripts/**`、`data/download/**/*.aac`、`data/publish/*`
    和 `output/*.md` 全量并库；
  - `backup()` 每天一份 `VACUUM INTO` 快照，保留最近 7 份；
  - 保护规则：库里成稿比磁盘文件新时，不允许被旧文件（例如 9 字节的空壳稿）覆盖。
- `pipeline` 每天成稿后立即 `upsert_report()` 落库，跑批结束再全量同步一次。
- `config.json`：`asr.backend` 由 `tencent` 改为 **`baidu`**；腾讯的
  `extra_params` 预置 `filter_modal=2` / `noise_threshold=1.0`，等额度恢复可直接用。

### 验证

- Gradle 离线构建通过，APK `always-rec-v0.5.0-debug.apk`（versionCode 8）。
- `python db.py --import`：288 片 / 197 句 / 79.9 分钟 / 2 份日报入库，备份已生成。
- `python pipeline.py --from-cache`：时间线 197 → 118 句，成稿标点正常，落库成功。
- **未验证**：新码率与 VAD 参数的真机效果（要装机后跑一天对比）；
  百度 `dev_pid=80001` 需控制台勾选极速版接口才会生效。

### 验证（续）：百度远场模型 1936 不可用

2026-11-12 按「1936 是普通话远场、值得一试」的假设做了实测，结论是**这条路走不通**，别再来回试：

| dev_pid | server_api | pro_api | 结论 |
|---|---|---|---|
| 1537 普通话（默认） | `err_no=0` 正常 | — | 可用，保持默认 |
| 1536 搜索模型 | `err_no=0` | — | 可用但**严重截断**：25~30 秒的音频只出 0~6 个字，6 段里 5 段如此，不适合长片段 |
| 1737 英语 / 1637 粤语 / 1837 四川话 | `err_no=0` | — | 可用（语种不对） |
| **1936 普通话远场** | **`3302 100: Invalid parameter`** | 同左 | **被拒** |
| 80001 极速版 | `3302 6: No permission` | `3302 6: No permission` | 接口未勾选，需控制台开通 |
| 1937/1938/15372/80003/80006 | `3300 param dev_pid not support` | — | 不存在 |

1936 的排除过程（避免下次重复劳动）：RAW + `Content-Type` 上传、query 参数 + RAW、
纯 JSON + base64，三种请求方式都试过；补 `lan=zh`、`ptt=1`、`format=wav` 也都返回同一个错。
对照组 1537 用完全相同的请求成功，所以不是请求格式或 token 的问题。
注意 1936 返回的是 `3302`，而不是 1937 那种 `3300` —— 模型被接口「认识但拒绝」，
换参数无效，只能等百度侧开通/恢复。

**预处理实验（不采纳）**：既然远场模型用不了，就试了在送 ASR 前做增益/降噪。
用有标准答案的 50 秒业务对话算 CER：原始 0.210，峰值归一 0.163，+15 dB 固定增益 0.135，
看起来很好；但换到一段峰值 −19 dBFS 的真实录音，**+3 dB 就把原本通顺的句子变成胡话**
（「这么可以学我，就是我们的不是我们的」→「再来再来一个，那么这些你就是不想说」）。
说明百度的前端对电平变化极不稳定，固定增益是在赌运气，因此**不采纳**，
音频仍然原样送 ASR。`asr.py` 里把 3302 拆成「参数不被接受」和「没权限」两种提示，
并补了 3300 的提示，避免下次把「模型不支持」误判成「没勾选接口」。

## [0.4.0] - 2026-11-07 — 默认引擎改为盲测最优 + 手机端可选 API

先做了两轮真实录音评测，再按结果改 App，不是拍脑袋换默认。

**评测依据**（详见根目录 `ASR三引擎对比评测报告.html`）：
- 第一轮 10 片同片盲测 + 三家官网 API 文档调研：腾讯 16k_zh 锚点词 11/12、百度 9/12、Groq 5/12。
- 第二轮从**百度网盘**取 44 片跨设备跨日期样本（备用机/主力机 11-06、旧布局、新设备 11-07），
  改用「留一法外部共识 + 跨引擎 CER」口径。腾讯跨引擎 CER **0.9686**，
  百度 1.3978、Groq 3.2027；四个来源分层里腾讯全部最低，结论稳定。
  Groq 在 44 片里有 28 片字幕组幻觉，且触发过 14 次 429 限流。

### 变更（App 侧）

- 新增 `AsrSettings.kt`：`AsrEngine` 枚举 + 引擎选择持久化 + 凭据运行时覆盖。
  **默认 `TENCENT`（16k_zh）**；选中引擎缺凭据时按推荐顺序自动回落，不让转写链停摆。
- 新增 `TencentAsr.kt`：腾讯云实时识别 WebSocket 客户端，HMAC-SHA1 签名（字典序 → Base64 → URLEncoder）、
  200ms/6400B 推流、`slice_type=2` 稳态句收集、`4004` 自动降级到 `16k_zh`、错误码给可操作提示。
- 新增 `GroqAsr.kt`：PCM → WAV、multipart POST、`verbose_json` 逐段过滤提示词回声与字幕组幻觉；
  OkHttp 可配代理；默认 `whisper-large-v3` + 业务专名 prompt。
- `BaiduAsr.transcribe(..., fast)` 支持极速版 `https://vop.baidu.com/pro_api`（需控制台勾选接口）。
- `LocalAsr` 改为按 `AsrSettings.effective()` 分发五个引擎；`available` 改成需要 Context，
  两个 Worker 同步改调用点，仍然共用同一套引擎选择与 `WorkLock.asr` 互斥。
- 新增 `SettingsActivity`：引擎单选、当前生效/回落状态、运行时填凭据（不回显已有值）、
  腾讯引擎模型切换（16k_zh ↔ Hy-ASR-3.0-preview）、**「用最近一段录音测试」**一次真实调用。
- `MainActivity` 显示当前生效引擎，新增设置入口。
- `build.gradle.kts`：versionCode 7 / 0.4.0，新增 5 个 BuildConfig 凭据字段；
  `local.properties.example` 同步列出 `tencent.asr.*` / `groq.*`。

### 安全提醒（未解决，沿用 EVALUATION P0-1）

凭据仍由 `local.properties` → BuildConfig 打进 APK，反编译可读。
设置页支持运行时输入覆盖（存本机 SharedPreferences），对外发布前
必须改成「只走运行时输入 + EncryptedSharedPreferences」，并移除 BuildConfig 注入。

### 验证

- 百度网盘：cookie 有效，`/录音记录` 下列出 7 个目录；合计约 **1426 段 aac / 680 个 txt**，
  最新文件上传到 2026-11-07 18:10。
- 全面评测：44 片 × 3 家 + 7 组增强实验，全部真实 API 调用，结果缓存在 `backend/eval_results/`。
- Android：Gradle 9.3.1 + AGP 8.13.1 离线出包（见下方构建记录）。

### 全面对抗性自查（同日晚，Loop 50）

三路并行审查（Android 25 个 Kotlin 文件 / backend 16 个 Python 文件 / 配置文档密钥专项），
逐条复核后修掉 **24 类真缺陷**，详见根目录 `对抗性审查报告.html`。
最要紧的是四条「失败被伪装成成功」的静默丢数据路径：

1. 腾讯 WebSocket 提前关闭（`onClosed` 而非 `onFailure`）被判「成功但没人说话」→ 写空 txt 永久跳过；
2. 后端识别期错误只记 `dropped` 并返回空 segs → pipeline 写空缓存 → 该片永不重转；
3. 转写失败但 aac 上传成功仍 `markAttempt(true)` → 云端永远缺 txt；
4. `isJunk()` 用 `contains` 匹配「订阅/转发/打赏」，把「公众号订阅数」这类真实业务对话整段当幻觉丢掉。

其余包括：`return@withLock` 跳过第二遍扫描、引擎运行时欠费不降级、Groq 回声误杀且不回退 text、
百度 token 换号不生效、解码失败一律写空、设置页测试无锁无防重入、WebSocket recv 无超时挂死同步线程、
`build_url` 参数未编码、网盘 `exists` 翻页风暴与无长度下载校验、看板脏数据 500、
`durations` 非原子写、回写 delete 失败仍上传、小时概要恒空、评测脚本除零/429/报告容错，
以及 CHANGELOG 里真实密钥片段脱敏、VERSION/徽章/主引擎/多处文档过时表述。

**检查方式**：`backend/adversarial_check.py` 42 条回归规则 × 50 轮，
每轮随机做一次「反向变异」（把修复还原成 bug，断言规则能抓到）+ 奇数轮 3 个运行时故障注入，
并固化「关键代码块重复检测」。最终 **50/50 全绿、2225 项检查、0 发现、第 1 轮收敛**。

**审查过程自己抓到的 bug**：批量补丁 `adversarial_fix.py` 的幂等判断只看「new 在 / old 不在」，
插入型补丁的 new 包含 old，连跑三次把 ADTS 校验段、小时概要回落段、`_ts` 定义各叠加了 3 份。
已清理到 1 份、改为哨兵式幂等，并把重复检测变成每轮必查项。

**遗留**（未擅自改动，见报告第五节）：凭据进 APK（P0-1）、真机未验证、
`recent(2)` 时间窗、切换引擎不重转旧片、publish 去重双口径、概要缓存只比 mtime 等。

## [0.3.1] - 2026-11-06 — 对抗性自查后修的六个问题

0.3.0 把解析搬回手机之后做的针对性审查（不是功能迭代，都是真 bug）：

1. **上传链路还在调欠费的阿里**：`UploadWorker` 在上传前"补齐文本"的代码里
   硬编码了 `AliyunAsr`，与转写 Worker 各写一套。结果每片都要白等一次失败的请求
   （约 1 秒），且百度配好了也不生效。抽出 `LocalAsr`，两个 Worker 共用同一个引擎选择。
2. **55 秒硬切会重复 8 秒**：预缓冲在"说满上限被切"时没有清空，
   下一段又把同样的 8 秒录进去，转写出来是重复句。单片上限改成 55 秒后，
   连续说话每分钟都会触发一次。修法：`close(byLength=true)` 时清空 ring。
3. **解码可能死锁**：损坏的 aac（进程被杀时写了一半）可能永远等不到 EOS，
   把 Worker 卡死、后面所有片段都排不上。加 60 秒期限，超时就按已解出的部分继续；
   解出不到 0.1 秒的直接判失败，避免无限重试。
4. **概要失败后 UI 一直转圈**：`summarizing` 闸门挡住了重复请求，但页面仍显示
   「正在生成…」。改为「概要没生成出来，点这里重试」。
5. **百度的 HTTP/2 不稳**：`vop.baidu.com` 偶发 RST_STREAM，强制 HTTP/1.1，
   与电脑端 requests 行为一致。
6. **收尾漏片**：转写跑完就退出，期间刚好封片的片段要等下一次触发。
   现在结束时自查一遍，还有未转写的就追加一次任务。

顺带把 `TranscribeWorker` 的网络约束改成 `UNMETERED`（只在 WiFi 转写），
与上传保持一致：PCM 是 aac 的 4 倍体积，蜂窝期间排队、连上 WiFi 自动补齐。

## [0.3.0] - 2026-11-06 — 手机端自己转写 + 自己出概要（不依赖电脑）

0.2.1 起「今日记录」只认电脑回写的结果，根因是手机端转写一直挂在阿里
qwen3-asr-flash 上，而那个账号欠费了：2026-11-06 实测手机录了 122 段、
已解析 0 段，页面提示「转写依赖阿里额度」。电脑关掉后整条链路就没有文字。

本版把解析搬回手机：录音封片 → 本机解码 → 百度短语音识别 → 本地 txt，
概要同样在手机上直接调 DeepSeek。电脑只是可选的「更强版本」，不再是前置条件。

### 变更

- 新增 `BaiduAsr.kt`：手机端直连百度短语音识别（与 backend/asr.py 同一套接口和凭据）
  - API Key + Secret Key 换 access_token，缓存在 SharedPreferences（提前 1 小时过期）
  - 裸 PCM POST，不做 base64，省 1/3 流量
  - 单次 ≤55 秒；超长按「最安静的 20ms 帧」切开（老版本 2 分钟的片段也能处理）
  - err_no 110/111 自动刷 token 重试；3301/3303/3307 视为「这段没内容」而不是失败
- 新增 `AacDecoder.kt`：MediaExtractor + MediaCodec 把 ADTS AAC 解成 16k 单声道 PCM
  （百度不吃 aac，手机上没有 ffmpeg，只能走系统解码器）
- 新增 `PhoneSummary.kt`：DeepSeek `deepseek-flash` 生成全天纪要
  （`thinking=disabled`，否则推理吃满 max_tokens、正文返回空串）
- `TranscribeWorker`：引擎改为「百度优先、阿里兜底」；
  待转写范围从 `pending` 改为 `recent(2)`，修掉「先上传后转写」的片段永远轮不到的问题
- `RecConfig.maxSegmentMs` 120s → **55s**：对齐百度单次 60 秒上限，
  不用切片、一段话一次请求，文字出现更快（最长等 55 秒）
- 「今日记录」：没有电脑结果时自动在本机生成概要；空态提示改为说明本机识别机制
- `build.gradle.kts` 新增 `baidu.asr.*` / `deepseek.*` 注入（写在 local.properties）
- **转写只在 WiFi（`NetworkType.UNMETERED`）下进行**：PCM 是 aac 的 4 倍体积，
  蜂窝期间片段照录照存、任务排队，一进 WiFi 自动补齐；
  打开 App 时也会补排一次，防止跨天积压漏掉

### 已知

- 手机端只做「全天纪要」，分时概要仍由电脑端看板生成

## [0.2.2] - 2026-11-06 — 解析按设备隔离（修两台手机数据串台）

两台手机同时录音时，网盘上只有一份 `<remote_dir>/_摘要/<day>.json`，
谁最后解析谁覆盖；App 也不分设备地读它。结果：主力机上显示的是
**备用机**的 288 段（时间起点 11:45:47 正是备用机首片），而主力机当天实际
有 484 段（含 12:01 之前的老目录 109 段），数据完全对不上。

### 变更

- 回写路径改为 **按设备分目录**：`<remote_dir>/<设备>/_摘要/<day>.json`，
  App 只读自己那份；payload 新增 `device` 字段，App 侧对不上设备的一律不认
- `pipeline.py`：
  - 新增 `--devices 主力机,备用机` 与 `--no-publish`（试跑时避免手机读到残缺摘要）
  - 解析、Markdown、AI 纪要、回写全程按 `Clip.device` 分组，互不覆盖
  - `output/<day>_<设备>.md`（多设备时），单设备仍为 `output/<day>.md`
  - `--pan` 时旧布局 `<remote_dir>/<日期>/` 里的音频按 `baidu.legacy_device` 认领
  - `collect_cached()` 支持设备子目录与过滤
- `summary.py` / `publish.load_hours()`：小时概要与全天纪要按设备分目录缓存
  （`data/hourly/<设备>/`、`data/daily/<设备>/`）
- `server.py`：同步线程改为逐设备生成纪要并回写各自目录
- `config.example.json`：新增 `baidu.legacy_device`（默认「主力机」）

### 已知

- `_摘要`、`_状态` 里已有若干 `*_20261106_17xxxx.json` 重复副本：百度 `/api/create`
  遇到同名文件默认新建副本，未做覆盖处理，历史垃圾待清理
- 手机端仍带 `dashscope.key`，会继续向阿里发起注定失败的转写请求（欠费）

## [0.2.1] - 2026-11-06 — 电脑解析结果显示到 App（网盘回写）

此前 App 只看自己用阿里转写的结果，阿里欠费后「今日记录」基本是空的，
而电脑上（百度 ASR + DeepSeek 摘要）已经有完整结果却传不过去。
本版把当天结果**经网盘回写**，App 自动拉取并优先展示。

### 变更

- 后端新增 `publish.py`：把当天结果写成
  `<remote_dir>/_摘要/<day>.json`（App 用）和 `<day>.md`（备份），
  字段含 `stats / summary / hours / timeline`，`schema=1`
- `pipeline.py`：生成完 Markdown 后立即回写；失败只打印一行，不影响本地产出
- `server.py` 同步线程：每 5 分钟对有日概要的日期检查一次，内容变了才回写
- 去重：`data/publish/.<day>.sha` 存内容指纹（**排除 `generated_at`**，
  否则每次算都不同、去重失效——这是实测踩到的坑）
- `config.json` / `config.example.json` 新增 `baidu.publish_summaries`（默认 true）
- App 新增 `BaiduPanReader.kt`：`filemetas?dlink=1` 取直链 → GET 下载文本
- `TranscriptStore` 增加 `files/remote/<day>.json` 的存取与 mtime 查询
- `SummaryActivity` 改为**优先电脑**：
  - 统计用电脑的（288 段 / 1 小时 19 分 / 197 条），并显示时间范围
  - 概要显示电脑摘要 + 来源标注（「来自电脑 · 2026-11-06 17:46 · deepseek-flash」）
  - 新增「分时概要」区（电脑才有的每小时概要）
  - 时间线标题区分「电脑解析 / 手机解析」
  - 进入页面**自动同步**（10 分钟内不重复拉），顶部另有「同步」手动按钮
  - 拉不到时回落到本地转写，并提示先在电脑跑 pipeline
- `gradle.properties` 加 `android.overridePathCheck=true`（项目路径含中文时 AGP 默认拒建）
- 版本 0.2.0 → 0.2.1（versionCode 3）

### 验证

- 后端回写：当天 288 片 / 197 句 → JSON **28,184 字节**、MD 19,002 字节，
  网盘 `/录音记录/_摘要/` 目录可列出；`pan.download()` 回读校验
  `day/model/schema/stats/摘要 394 字/6 个小时概要/197 条时间线` 全部正确
- 去重：连续调用 3 次，第 1 次上传、后 2 次「内容未变，跳过」
- App 真机（小米 22041211AC / Android 16）：
  - 点「同步」后 `files/remote/2026-11-06.json` 落盘 28,184 字节，无崩溃日志
  - 页面显示 288 段 / 1 小时 19 分 / 197 条 + 电脑摘要 + 分时概要
  - 时间线标题为「时间线 · 电脑解析」，含 16:53 等手机从未转写的时段
  - 清空缓存后重进页面，6 秒内自动拉回（无需手点）
  - 安装包 versionName 0.2.1 / versionCode 3
- 构建：Gradle 9.3.1 + AGP 8.13.1 + Kotlin 2.2.21 + SDK 36 可离线出包（6.7 MB）

## [Unreleased] — 多云 ASR 后端与默认切换

阿里云额度耗尽，先后接入百度、腾讯、Groq 三条云端转写链路；手机端不动。
**当前默认 `baidu`** —— 新建的「20261106」应用勾选语音接口后已实测跑通（8/8）；
Groq 同样实测可用（境外、需代理）；腾讯换新密钥后**签名与识别均已实测通过**
（标准引擎直连、大模型引擎缺资源包时自动降级）。
AI 概要（与转写额度独立）在阿里百炼欠费后切到 **DeepSeek**，
统一用 `deepseek-flash`（小时与全天同一档），Groq 仅作故障兜底。

### 变更

- `backend/asr.py` 新增 `BaiduShortASR`：
  - API Key + Secret Key 换 `access_token`（30 天有效，进程内缓存、提前刷新）
  - PyAV 把 ADTS AAC 解码成 16kHz/16bit/单声道 PCM，不启 ffmpeg 子进程
  - 单次 60 秒上限：超长在末尾 6 秒窗口找最安静的 20ms 帧切开（默认 58 秒/片），
    每片带相对起点时间戳，时间线不错位
  - RAW 上传（不做 base64）、`3301` 按空结果、`3303`/`110`/`111` 刷新 token 重试、
    `3302` 给出控制台操作指引、按 5 QPS 节流
- `asr.backend` 默认改为 `baidu`；`dashscope` / `local` / `groq` 保留可随时切回
- `config.example.json` 新增 `asr.baidu` 凭据段；本机 `config.json` 已填入应用凭据
- README / backend/README / docs/SETUP 同步，SETUP 新增「创建应用必须勾选语音识别接口」
  与 3302 / -3004 排错、`dashscope.key` 留空停用手机端转写的说明
- 手机端即时转写仍指向阿里云：阿里额度耗尽时把 `dashscope.key` 留空，
  音频照常上传，由后端统一转写（云端 AK/SK 均不进 APK）
- 新增第五个后端 `TencentRealtimeASR`（`backend=tencent`）：
  腾讯云实时语音识别 WebSocket + `Hy-ASR-3.0-preview`（混元），
  HMAC-SHA1 签名（字典序拼 URL → base64 → urlencode）、
  16k PCM 按 200ms/6400 字节推流、收集 `slice_type=2` 稳态句子并换算
  句级时间戳、错误码 4002/4003/4007 等给可操作提示
- `TencentRealtimeASR` 新增**引擎自动降级**：`build_url(engine)` 支持换引擎重签，
  `_open()` 拆出握手，`_connect()` 在 `4003/4004` 时用 `fallback_engine`（默认 `16k_zh`）
  重连一次，写 `engine_used` / `engine_note`，stderr 只提示一次（多片长音频不刷屏）；
  `fallback_engine` 置空即关闭降级
- `asr.tencent.send_speed` 默认 1.0 → 3.0（错误码 4000 允许的上限，批处理提速 3 倍）
- `backend=baidu` 仍是默认；腾讯为可选。`config.example.json` 新增 `asr.tencent` 段，
  `requirements.txt` 增加 `websocket-client`，`asr.py` 自检支持
  `python asr.py --backend=tencent`
- SETUP 新增「二·补 腾讯云实时语音识别」章节（三件套凭据、签名、实时率、错误码）
- **Groq 后端修好并设为默认**（`backend=groq`）：
  - 原实现把 `.aac` 以 `audio/aac` 直传，而 Groq 不支持裸 AAC →
    `to_wav()` 用 PyAV 解码成 16k/16bit/单声道 PCM 再包 WAV
  - 本机 `HTTP_PROXY` 沙箱代理会把 `api.groq.com` 挡成 403 →
    `Session(trust_env=False)` + `asr.groq.proxy` 显式走 Clash 7897
  - `verbose_json` 的 `no_speech_prob / avg_logprob / compression_ratio`
    喂给 `_is_junk()`（`_is_junk` 现同时支持对象与 dict），复用幻觉过滤；
    黑名单补上实测出现的「字幕志愿者」
  - 403 / 401 给出可操作提示；`config.json` / `config.example.json` 新增 `asr.groq` 段
- `pipeline.py` 修概览时长显示：不足 1 分钟不再显示「0 分」，改为秒/分秒
- `pipeline.py` 新增 AI 摘要章节与 `--from-cache`：
  - 输出 Markdown 变为「一、概览 / 二、AI 摘要 / 三、时间线」，摘要缺失时写明原因
  - `--from-cache` 只读 `data/transcripts` 重建，不需要音频文件；
    时长优先取新增的 `data/durations.json`（跑批时自动累积真实 `durationMs`），
    缺失才用「最后一句 end」估算并在概览标「（估算）」
- LLM 层重写以解决「转写正常但没有今日概要」：
  - `llm.py` 支持 `backends` 有序候选链（逐级回落）、每后端独立 key/proxy/timeout，
    兼容旧的扁平字段；统一 `trust_env=False`，只在显式配 `proxy` 时走代理
  - 非 200 不再静默返回 `None`：解析 `error.code/message` 存入 `last_error()`，
    看板顶部横幅 + 今日概要卡片占位显示，每小时卡片显示「概要生成失败」
  - 抽出 `summary.py`（小时/日概要 + 磁盘缓存），`server.py` 与 `pipeline.py` 共用
  - 阿里百炼欠费（`Arrearage`）后切到 Groq：主 `qwen/qwen3.8-27b`、备 `openai/gpt-oss-120b`，
    `config.json` / `config.example.json` 改为 `llm.backends` 数组
- SETUP 新增「二·补二 Groq」章节（Key、代理、格式、实测、FAQ）
- LLM 主后端切到 **DeepSeek**（国内直连），Groq 退居兜底：
  - `llm.backends` 新增 `deepseek`（`https://api.deepseek.com`），Groq 顺延为第二路，
    `dashscope` 标记 `enabled:false` 保留
  - 新增 `llm.models` **按任务选模型**的能力（`{"hourly": ..., "daily": ...}`，
    `llm.model_for(task)` 取映射，`chat(model=...)` 只替换第一路后端的 model）；
    **实际配置统一用 `deepseek-flash`**，不设映射，保持最简
  - 后端条目支持 `thinking` / `reasoning_effort` / `extra` 透传进请求体
  - **修 DeepSeek 的 `max_tokens` 陷阱**：思维链与正文共用预算，1200 时推理吃光、
    `content` 返回空串（`finish_reason=length`）。配置统一 `"thinking": {"type": "disabled"}`；
    空内容按失败处理（不写缓存），`last_error()` 写明「推理已用 N tokens，请调大
    max_tokens 或关闭思考」
  - 修 Groq 兜底链的隐形坑：`qwen/qwen3.8-27b` 的 OTPM 上限 1000，`max_tokens=1200`
    必然 429（兜底等于失效），固定降为 800
  - 小时/日概要提示词收紧：明确「吃喝闲聊、电视短视频一律不写」「每条要具体，
    不写『讨论了某事』这类空话」，修复全天纪要混入「烧烤、水果茶」的问题

### 验证

- 鉴权：换 token 成功，`expires_in=2592000`
- 解码：14.68 秒 AAC → 14.85 秒 PCM（AAC 帧填充误差）
- 切片：150 秒合成音频 → 56/56/38 秒三片，切点均落在能量为 0 的静音帧，无损覆盖
- 真实调用：短语音 REST 返回 `3302`、实时 WebSocket 返回 `-3004`，
  两者都是 `6: No permission to access data` —— 应用未勾选语音接口，
  链路可达、错误可诊断
- 腾讯链路：签名参数字典序、`signature` urlencode、签名原文与 URL 完全一致；
  14.85 秒 → 75 帧 × 200ms；400 秒 → 286/114 秒两路流且无损
- 腾讯真实握手（旧密钥）：服务端正确解析请求并返回结构化 `code=4002 签名错误`
  → 端点与格式无误，问题在密钥
- ✅ **腾讯完整实测通过**（2026-11-06 新建密钥，具体值已脱敏）：
  - 握手 `code 0 success`，一次通过，不再 4002
  - 引擎分账实测：`Hy-ASR-3.0-preview` / `16k_zh_large` → `4004 资源包耗尽`（大模型版无免费额度）；
    `16k_zh` → `code 0`（标准版每月 5 小时免费）；`16k_zh_video` → `4001`（实时接口不支持）
  - 55.04 秒远场音频 → 3 句、句级时间戳 `0.70~15.54 / 15.78~20.14 / 20.56~47.36`，
    3 倍速发送耗时 18.9 秒；语义连贯带标点，人名术语有错（与百度同档）
  - `pipeline.py --local test_clips --limit 3` 端到端 exit 0，自动降级提示正常，
    临时输出目录已清理，未污染正式 `output/2026-11-06.md`
  - 计费参考：大模型版实时 0.017 元/分钟（≈1.02 元/小时）比标准版 0.08 元/分钟（≈4.8 元/小时）
    便宜约 4.7 倍 —— 长期跑量应开通后付费用大模型引擎，免费额度那档反而贵
- ✅ **DeepSeek 概要实测通过**（2026-11-06 晚，Key 已脱敏）：
  - `GET /models` 返回 `deepseek-flash`、`deepseek-v4-pro`，**国内直连 0.1 秒**，不需要代理
  - **最终配置：全部任务统一 `deepseek-flash`**（关思考）
    - 全天纪要（197 句 / 8100 字输入）：**2.3 秒 / 394 字**，5 条要点 + 5 条待办
    - 小时概要：6 个小时共 **8.3 秒**（13、14 时正确判为「无有效内容」）
  - 选型对比：`deepseek-v4-pro` 关思考 8.5 秒 / 433 字，细节更足（带「11:50」「9号前」
    等时间点、待办收敛到 3 条），慢 3.7 倍，不启用；需要时改后端 `model` 即可
  - 开思考的代价实测：`deepseek-v4-pro` 39–47 秒、`deepseek-flash` 6.2 秒（质量提升有限）
  - 排错路径实测：坏 Key → `HTTP 401 invalid_request_error`；极小 `max_tokens` + 开思考 →
    「返回空内容（finish=length，推理已用 40 tokens，请调大 max_tokens 或关闭思考）」；
    坏 Key 全链路 → 0.5 秒内落到 Groq 成功
  - 看板首屏 0.26 秒、二次 0.23 秒（缓存命中），今日概要卡片有内容、无失败横幅；
    `pipeline.py --from-cache` 重建 Markdown，概览仍为「1 小时 19 分 / 197 句」
- ✅ **LLM 概要切换实测通过**（原阿里百炼欠费）：
  - 原接口实锤欠费：`HTTP 400 {"type":"Arrearage","code":"Arrearage"}`，
    转写不受影响，只缺概要 —— 与用户观察到的「没有今日概要」一致
  - `llm.py` 自检通过；`summary.py` 生成 2026-11-06 全天纪要 **370 字 / 1.7 秒**，
    内容命中真实事项（权限配置、报价描述、魔方图表、华为手环久坐提醒）
  - 看板 `test_client` 渲染：今日概要卡片有内容、无失败横幅，7 个小时卡片无失败占位，
    `data/hourly/` 落地 6 份、`data/daily/` 1 份
  - 失败路径实测：指向欠费的阿里后端时 `last_error()` 返回
    `dashscope：HTTP 400 Arrearage Access denied…`，不再静默
  - `pipeline.py --from-cache` 用 288 片缓存重建，概览「1 小时 19 分」与真实时长一致
    （时长从手机 `files/rec/done/*.meta` 的 `durationMs` 经 adb 捞回，共 304 片）
- ✅ **百度完整实测通过**（新建应用「20261106」，AppID 124636780，创建时勾选语音技术）：
  - 50.94 秒音频 1.52 秒返回整段带标点文本；`test_clips/` 前 8 片 **8/8 成功**
  - 超长切片实测：69.89 秒 → 55.04 + 14.85 两片，3.19 秒返回，时间戳连续
  - 端到端 `pipeline.py --local ./test_clips --limit 8` → exit 0；
    二次运行「复用缓存 8 片，新转写 0 片」
  - 修 `3307`（服务端识别出错/音频质量差）不再当致命异常，避免该片反复计费
- 📌 腾讯早期卡点（已解决）：先前提供的两把 `AKID…` 都是 SecretId，
  交叉互担当 SecretKey 均返回 `4002`。根因是**腾讯云自 2023-11-30 起关闭
  SecretKey 查询、仅创建时可见**，旧密钥（2020-12-18 / 2024-07-15 创建）的
  SecretKey 无法取回，必须新建密钥当场保存 —— 2026-11-06 新建密钥后一次通过。
- ✅ **Groq 完整实测通过**：
  - `models` 接口走 7897 → 200（可见两个 whisper 模型）；默认走 env 代理 → 403
  - 14.85 秒音频转 475 KB WAV → 转录 HTTP 200，1.26 秒返回
  - `test_clips/` 前 8 片 **8/8 成功**，0.50–1.82 秒/片；
    幻觉过滤拦掉 6 条（字幕志愿者 / 请不吝点赞 / 字幕提供 / 嘿…）
  - `pipeline.py --local ./test_clips --limit 5` → exit 0，生成带时间线 Markdown
  - 质量：中文远场可用但有错字（「文档附件」→「问答复件」），符合 whisper 已知上限

## [0.2.0] - 2026-11-06

多设备支持 + 一轮对抗性评审后的修复。已在两台真机同时运行验证
（小米 25060RK16C / Android 16、Redmi 22041211AC / Android 14）。

### 新功能

- **多设备隔离**：网盘按 `/录音记录/<设备名>/<日期>/` 存储，心跳为
  `_状态/<设备名>.json`；看板顶部按设备列状态、指标按设备拆分、每条记录带设备标签
- 设备名可用 `files/device_name.txt` 自定义（默认「机型-短哈希」）
- 旧布局 `/录音记录/<日期>/` 自动兼容，按机型归为同一台设备
- 今日记录页新增五项统计（采集片段 / 录音时长 / 已解析 / 对话条数 / 音频体积）

### 修复（来源：docs/CODE_REVIEW.md）

- **后端复用手机转写文本**：同步同名 `.txt`，命中即不调 ASR；空文本也写空缓存，
  避免"已确认没人说话"的片段被反复计费
- **文本上传失败可补传**：音频成功后若 `.txt` 未传成功，落一份待补传文件，
  下轮优先补传（之前会永久停在"有音频没文本"）
- **下载原子化**：先写 `.part`、校验字节数再改名，残缺文件不再被当成完整音频
- **孤儿片段抢救**：启动时扫描只有 `.aac` 没有 `.meta` 的片段并补 meta，
  进程被杀留下的录音不会永远传不出去
- **跨天补同步**：同步窗口默认回看 2 天（`--days N`），昨日尾段自动补齐
- **并发收敛**：转写/上传共用协程级互斥锁（`WorkLock`），
  避免同一段被两次 ASR；转写任务改为 `APPEND_OR_REPLACE` 并在结束时二次扫描
- **时间戳回扣预缓冲**：片段开始时间减去实际预缓冲时长，消除最多 8 秒的系统性偏移
- **单片上限 5 分钟 → 2 分钟**：云端单次识别有时长上限，5 分钟会整段失败
- **`llm.enabled` 真正生效**：之前配置写了但没判断，关不掉概要调用

### 文档

- 凭据改为 `local.properties` 注入 `BuildConfig`，源码里不再有明文；
  README / SETUP / ARCHITECTURE 同步更新多设备布局与配置方式

## [0.1.0] - 2026-11-06

首个可运行版本。端到端链路已在真机（小米 25060RK16C / Android 16）验证。

### 手机端（Android）

- 前台服务常驻录音，`AudioRecord` 16kHz 单声道，服务类型 `microphone`
- 能量 VAD + 8 秒环形预缓冲，避免切掉话头
- AAC-LC 32kbps 编码，ADTS 封装，单片上限 5 分钟
- 本地队列：先落盘、上传成功才标记，绝不提前删
- 百度网盘上传（网页版接口 + BDUSS cookie），音频与转写文本成对上传
- 阿里云 `qwen3-asr-flash` 转写，直接吃 ADTS AAC，无需转码
- 连上 WiFi 自动触发上传；转写完成后立即推动上传
- 每 10 分钟写心跳到网盘，供电脑端判断服务是否存活
- 「今日记录」页：统计卡片 + AI 概要 + 时间倒序原文
- 国产 ROM 保活引导（自启动 / 电池优化）

### 后端（Python）

- 从网盘增量同步录音，转写结果按片段 id 缓存，重跑不重复计费
- Whisper 幻觉三层过滤（概率阈值 + 短语黑名单 + 句子级重复折叠）
- 繁简统一、纯标点剔除
- 电脑端看板（Flask）：设备状态、采集/解析统计、最近 5 条实时、时段分布、每小时 AI 概要、当日总览

### 已知问题

见 `docs/EVALUATION.md`，该文档专门用于对抗性审查。
