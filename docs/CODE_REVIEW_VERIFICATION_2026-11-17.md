# 对 CODE_REVIEW_2026-11-17.md 的逐条核验与修复方案

> 核验日期：2026-11-17
> 基线：工作区 `3744459` + 未提交改动，`VERSION` = 0.6.1，versionCode = 12
> 核验方式：逐条打开被引用的源码位置核对（未运行 App、未调云端接口）。
> 本文件只做核验与方案，**未修改任何业务代码**。

## 〇、结论先说

113 条里，**111 条成立**（1 条部分成立、论证有误），**1 条不成立**（B-P2-4 的一半），
另有 2 条「问题成立但现象描述不准」。

三件比"哪条真哪条假"更重要的事：

1. **A-P1-1（30 分钟单片）是回归，不是新问题。** `docs/CODE_REVIEW_RESPONSE.md` 里
   2026-11-06 针对旧 P1-8「声称切片实际整段发送」的处置是「从源头限长：
   `maxSegmentMs` 300s → 120s」。0.6.0 把它改成 1800s，等于把那次修复整个推翻，
   而且这次连"限长"这层保护都没有了。
2. **P0 两条不能单独修，必须和 B-P1-1 一起改。** 现在 App 端「失败写空标记」和后端
   「失败不记账每 60 秒重试」是两个互斥的坏选择：前者永久丢内容，后者永久烧钱。
   只把 P0 改成"失败就重试"而不加记账，就是把它从丢内容换成 1440 次/天计费。
3. **A-P2-1（概要写错日期）当年被"明确不改"，理由本身是错的。**
   `CODE_REVIEW_RESPONSE.md` 写的是「页面按 URL 参数 `date` 渲染，写入也用它」，
   实际 `SummaryActivity` 用的是可变成员 `private var day`（`:40`），
   协程里 await 之后再次读它。所以这次不是"重提旧账"，是旧账当时判错了。

---

## 一、判定总表

| 级别 | 条数 | 成立 | 部分成立 | 不成立 | 说明 |
|---|---|---|---|---|---|
| P0 | 2 | 2 | 0 | 0 | 两条都会造成永久空标记，均已逐行确认 |
| P1 | 28 | 27 | 1 | 0 | A-P1-12 缺陷成立，但"1 字重叠 100% 是巧合"的论证只对豆包网页版成立 |
| P2 | 28 | 27 | 0 | 1 | B-P2-4 的「Flask 单线程 → 看板卡死」不成立 |
| P3 | 55 | 抽验 25 条全部成立 | — | — | 其余按引用位置抽查代码无矛盾，未逐条跑实测 |

---

## 二、P0 核验

### A-P0-1 豆包官方 WS 超时返回空串 → 真

`DoubaoAsr.kt:176-178` 超时 `return ""`；`:78` `text.isBlank()` → `AsrResult(true, null)`；
`Transcribe.kt:101-105` `r.ok` 分支写空文件。链路闭合，**该片段从此 `exists()` 为真，永不再试**。
注释「交给 Worker 重试」与实现相反，属实。

### A-P0-2 百度 3303/3307 当静音 → 真（App 端比后端更糟）

`BaiduAsr.kt:164` `3301, 3303, 3307 -> AsrResult(true, null)`，**且 App 端对这三个码没有任何重试**
（只有 110/111 会刷 token 重试一次）。
对照后端 `asr.py:528-541`：3303/3307 会先 `retried=True` 原样重试一次，再落 `[]`。
也就是说 App 端连后端那一层"抖一下先重试"的保护都没有。

⚠️ 注意后端那段注释写明了当初为什么返回 `[]`：
「若抛异常，pipeline 会跳过且不写空缓存，同一段每次重跑都重新计费」。
这不是疏忽，是在"丢内容"和"烧钱"之间选了一个。所以修法见第四节。

---

## 三、P1 核验（28 条）

| 编号 | 判定 | 核验要点 |
|---|---|---|
| A-P1-1 | 真（回归） | `Capture.kt:57` = 1800s；`TencentAsr.kt:34` 注释仍写「单片上限 55 秒，天然在 5 分钟内」；`AliyunAsr`/`GroqAsr` 无任何时长/大小闸门；`asr.py` 的「单片 2 分钟」注释未同步 |
| A-P1-2 | 真 | `DoubaoWebAsr.kt:91-101`：`break` 后 `out` 只有前几段，仍走 `AsrResult(true, out)` |
| A-P1-3 | 真 | `:141` 检不出语音就 `return listOf(pcm)`；`:199` `send()` 返回值丢弃；`:254` 30s 后 `ws.close()` 但发送线程继续，7038 片 × 60ms ≈ 7 分钟空转 |
| A-P1-4 | 真 | 139 段 × ≈6s ≈ 14 分钟 > `Upload.kt` 自述的 WorkManager 10 分钟；无段级断点 |
| A-P1-5 | 真 | `:163-167` 逐段 `copyOfRange`；Manifest 无 `largeHeap` |
| A-P1-6 | 真 | `gotAny` 只要收到任意消息即为真（含无文本的中间包），2.5s 无新消息就收工，返回 `("", null)` |
| A-P1-7 | 真 | `DoubaoAsr.kt:106-143` 整段推流写在 `onOpen` 回调线程，无 sleep、无返回值检查 |
| A-P1-8 | 真 | 9000 帧 × 67ms ≈ 10 分钟推流 vs `WAIT_SECONDS=120`；失败还要先烧掉 120 秒 `WorkLock.asr` |
| A-P1-9 | 真 | `AliyunAsr.kt:44,72` 整份 `readBytes()` → base64 → `toString()` 再复制 |
| A-P1-10 | 真 | `GroqAsr.kt:62-87` 先解码+组包，`:88` 才校验代理；无 25MB 判断 |
| A-P1-11 | 真 | `TextMerge.kt:53` `acc.contains(add)`，而 `acc` 是整篇累积文本；`DEDUP_MIN_LEN=6` 对中文偏短 |
| A-P1-12 | **部分成立** | `overlap()` 确实无最小门槛（`k=1` 会删掉真字）。但"零重叠所以 100% 是巧合"只对 `DoubaoWebAsr`（每段独立建连）成立；`LiveText` 的段间重叠是**服务端真实回吐**，1–2 字重叠不该一律判巧合。修法要按调用方区分，不能全局 `k<3 → 0` |
| A-P1-13 | 真 | `SamanthaAsr.kt:201-210` 每 3s `rotate()`，无退避/窗口/冷却，`continue` 前无 preroll |
| A-P1-14 | 真 | `:126-144` `code != 0` 后 `wsReady` 仍为 `true` |
| A-P1-15 | 真 | `commitPartial()` 8 字窗口 + 2 字去重，与 `TextMerge` 两套参数 |
| A-P1-16 | 真 | 只有 `DoubaoWebAsr.kt:70` 是 `"AAC 解码失败"`，其余 4 处都是 `"解码失败"`；`Transcribe.kt:109` 用 `startsWith("解码")` |
| A-P1-17 | 真 | `Spool.kt:173-176` `renameTo` 返回值未看；`pending()`（`:103`）不按 `uploaded` 过滤 |
| A-P1-18 | 真 | `ensuredDirs` 是实例字段（`BaiduCookieSink.kt:219`），`Uploader.current()` 每次 new —— 单轮内有效、跨轮次失效，与注释"进程内缓存住"不符 |
| A-P1-19 | 真 | `Upload.kt:437` `wantSidecar = meta.bitrate > 0`，而 `recoverOrphans` 补的 meta 无 `bitrate` 字段 |
| A-P1-21 | 真 | `LiveText` 的 `committed`（StringBuilder）、`preroll`（ArrayDeque）、`sentInSession` 确实被录音线程 / OkHttp 线程 / 主线程同时访问 |
| A-P1-22 | 真 | Manifest 七项权限里确无 `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`；`runCatching` 把 `SecurityException` 吞掉 |
| A-P1-23 | 真 | `SettingsActivity.kt:313-332` `runCatching` 吞 `CancellationException`；`refresh()` 前无 `isDestroyed` 判断 |
| B-P1-1 | 真 | `server.py:784` `sync_loop(60, ...)`；`pipeline.py:284-288` 失败只 `print + continue`；每轮还 `asr_mod.build()` 重建 transcriber（token 缓存一并失效） |
| B-P1-2 | 真 | `publish.py:152-155` 先 `delete` 再 `upload`，中间窗口云端无文件；md 分支（`:159-161`）连 delete 返回值都不看 |
| B-P1-3 | 真 | `asr.py:321`、`563`、`812`、`894` 都是 `any(p in text ...)` 整片丢弃，词表里有「订阅」「转发」。App 端 `AliyunAsr.hallucinationReason()` 已是「整段几乎就是这句」的写法，后端没同步 |
| B-P1-4 | 真 | `pipeline.py:228` 直接 `write_text` 覆盖；`server.py` 读侧 `except: continue` 静默丢片段 |
| B-P1-5 | 真 | `save_durations` 虽是 `.tmp + replace` 原子写，但基于 `load_durations()` 的**旧快照**，并发跑批会丢条目 |
| B-P1-6 | 真（概率极低） | `db.py:37` `clip_id TEXT PRIMARY KEY`；`ON CONFLICT` 更新列里没有 `device`；`segments` 却按 clip_id 整段 DELETE 重写 |

---

## 四、判定「不成立 / 描述不准」的条目

### 1）B-P2-4 的一半不成立：Flask 不是单线程

原文：「`app.run` 未指定 `threaded=True`（Werkzeug 默认单线程），`/api/live` 的 10 秒轮询会
全部排在该请求后面 → **整个看板卡死**」。

实测本机 Flask **3.1.3** 源码（`flask/app.py::Flask.run`）：

```python
options.setdefault("threaded", True)
```

`setdefault` 意味着只要没显式传 `threaded`，它就是 **True**。所以：

- ✅ 成立的部分：`index()` 在请求线程里串行跑 `ensure_hourly`（24 次 LLM）× `ensure_daily`，
  首次打开确实可能等十几分钟，且并发的两个请求会各自重算同一份概要（重复计费）。
- ❌ 不成立的部分：`/api/live` 不会被卡住，看板不会"整个卡死"。
  严重度从"页面不可用"降到"首屏慢 + 可能重复计费"。

### 2）A-P3-16 描述不准

原文写「收到首个非空文本就 `cancel()`」。实际 `DoubaoAsr.kt:148-152` 只是 `latch.countDown()`，
`cancel()` 在 `finally` 里统一执行。**效果方向是对的**（可能把中间结果当终稿），但不是"主动 cancel"。

### 3）A-P1-22 的现象描述略过头

原文：「屏幕一闪回到原页面，没有任何提示」。实际 `runCatching` 会把
`SecurityException` 一起吞掉，多数机型上是**连页面都不闪、点了完全没反应**。
"点了等于没点"这个结论准确，"屏幕一闪"这个现象不准确。

---

## 五、修复方案

### 第 0 批：先决策一件事（不定就没法改）

**单片 30 分钟要不要保留？** 这决定了后面 7 个引擎 + 4 条后端路由怎么改：

| 方案 | 改动量 | 代价 |
|---|---|---|
| A. 回到 2–3 分钟（`maxSegmentMs = 180_000`） | 改 1 行 + 文档 3 处 | 一天从 ~48 片变 ~480 片；文件名碎片化，但所有引擎立刻全部可用，与 2026-11-06 已验证的状态一致 |
| B. 保留 30 分钟，引入统一 `PcmSplitter` | 7 个引擎 + 4 条后端都要改，约 2–3 天 | 上下文连贯（0.6.0 的产品取向）；工作量大，且豆包网页版仍有 WorkManager 10 分钟问题 |
| C. 折中：`maxSegmentMs = 300_000`（5 分钟） | 改 1 行 | 腾讯单连接 5 分钟上限刚好卡边；百度要切 5 片；阿里/Groq 仍会超限（但体积降到 9.6MB，Groq 勉强过 25MB） |

**我的建议是 A**，理由：0.6.1 当前默认引擎是豆包网页版，而它按 13 秒切段本来就把
"上下文连贯"切没了 —— 30 分钟这个值现在只带来失败面，没带来连贯性收益。
等 B 方案做完再放开才有意义。

### 第 1 批：止血（P0 + 记账，必须同批上线）

**1. `BaiduAsr.AsrResult` 增加第三态**，从"ok + text"两态扩成三态：

```kotlin
// 语义收紧：ok=true 只代表「确认这段没有语音」，不再代表「调用成功」
data class AsrResult(val ok: Boolean, val text: String?, val note: String = "")
```

改 `DoubaoAsr.kt:176-178`：

```kotlin
if (!latch.await(65, TimeUnit.SECONDS)) {
    throw RuntimeException("识别超时（65s 无结果）")   // 走 onFailure 分支 → ok=false
}
```

改 `BaiduAsr.kt:164`：

```kotlin
3301 -> AsrResult(true, null)                                    // 音频质量差，确认无内容
3303, 3307 -> AsrResult(false, null, "百度服务端错误 err_no=$err")  // 临时故障，要重试
```

**2. `Transcribe.kt` 不要只凭 `ok` 写空标记**，把失败也记账：

```kotlin
// 新增：失败计数 + 退避，替代现在「无限 Result.retry()」
private fun recordFailure(ctx: Context, id: String): Int   // prefs: fail_<id> = n, next_<id> = ts
```

规则：`n < 5` → 按 5m/30m/2h/12h/24h 退避重试；`n >= 5` → 写
`transcripts/_failed/<id>.json`（含 error/attempts），页面提示「N 片需人工处理」，
**不再重试，也不写空标记**（空标记与失败标记必须分开，否则统计会骗人）。

**3. 顺手统一解码文案**：`DoubaoWebAsr.kt:70` → `"解码失败：AAC"`，
并把 `Transcribe.kt:109` 的判据从 `startsWith("解码")` 改成 `contains("解码")`（双保险）。

**4. 后端 B-P1-1 同批改**：`pipeline.build_timeline` 的 `except` 分支写
`_failed/<clip>.<device>.json`（error / attempts / next_retry_at），`sync_once` 跳过未到期的；
`sync_loop` 的 `transcriber` 提到进程级单例（同时消掉 B-P2-6 的每分钟取 token）。

### 第 2 批：判据收紧（防"部分成功当成功"）

| 改动 | 位置 | 具体做法 |
|---|---|---|
| 部分成功不算成功 | `DoubaoWebAsr.kt:91-101` | 加 `var aborted = false`，`break` 时置 true；`if (aborted \|\| out.isEmpty() && lastErr.isNotEmpty()) → ok=false` |
| 切不出段不要整段推 | `:141` | `segs.isEmpty()` 时按 `MAX_CHUNK_SEC` 硬切，不 `return listOf(pcm)` |
| 看门狗判据 | `:258` | `gotAny` 改成「收到过非空 Text」；超时且无文本 → `err = "超时未收到结果"` |
| 幻觉词改句级 | `asr.py:321/563/812/894` | 用 App 端 `AliyunAsr.hallucinationReason()` 的口径：`t == phrase \|\| (t.startsWith(phrase) && t.length <= phrase.length + 4)`；整片输出场景改成 `re.sub` 剔除命中片段而不是丢弃整片 |

### 第 3 批：数据不丢（P1 剩余）

- `Spool.markAttempt`：检查 `renameTo` 返回值，失败回落 `copy + delete`；`pending()` 补 `filter { !it.uploaded }`。
- `BaiduCookieSink`：`ensuredDirs` 提到 `companion object`（进程级），顺手把 A-P1-18 一并消掉。
- `Upload.kt:437`：`wantSidecar = meta.bitrate > 0 || meta.recovered`。
- `pipeline.save_cached`：`.tmp + os.replace`；`load_cached` 的 `except` 改 `continue` + 计数。
- `publish.py`：改「传临时名 → 删旧 → 改名」，消除"云端短暂无文件"的窗口。
- `save_durations`：加 `msvcrt.locking` 或单写者约定。
- `db.py`：主键改 `(clip_id, device)`（要写一次迁移；越晚越贵）。

### 第 4 批：UI 层同一个病一次性治（可变 `day`）

`SummaryActivity` 这四处是**同一个错误模式的四个副本**，建议一次改完：

```kotlin
// 统一改法：进协程先冻结目标日期，之后全程用它
val target = day
lifecycleScope.launch {
    ...
    if (target != day) return@launch   // 用户已经翻页了，只写缓存不动 UI
}
```

涉及：`autoSyncIfStale()`（`:87-101`）、`syncRemote()`（`:378-413`）、`render()` 的加载协程
（`:145-151`）、`generateSummary()`（`:519-548`，同时把 `summarizing: Boolean` 改成
`mutableSetOf<String>()` 按日期记），外加 `onResume` 里判断"今天是否变了"重置 `day`（A-P2-15）。

### 第 5 批：保活链三个断点（一起修才有意义）

1. Manifest 补 `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`；`requestIgnoreBatteryOptimization`
   返回 `Boolean`，失败回落 `ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS`（列表页，无需权限）。
2. `RomHelper.openAutoStart` 返回 false 时 toast 指路；按 `Build.BRAND` 只挑 2–3 个候选。
3. `permLauncher` 回调判断 `RomHelper.hasNotificationPermission()`，未授予时首页加一行红字 +
   「去开启通知」；`WatchdogWorker` 无权限时退化为 `Archive.markError(...)`。

### 第 6 批：可观测性 / 清理

A-P2-8（历史记录页主线程扫盘）、A-P2-13（网盘失败提示误导）、A-P2-14（假成功 toast）、
A-P2-2（首页每 5 秒主线程扫盘）、B-P2-1/2/3（summary 双轨 + 串台 + 重复计费）、
A-P3-1（删 `BaiduPanSink` 死代码）、A-P3-24（测试取最老片段 → `lastOrNull()`）、
A-P3-30（`secret()` 补 `\n` `\t` `$` 转义）、D-1/D-4/D-5/D-9（文档与 gradlew）。

---

## 六、我不建议照原方案改的地方

| 原建议 | 为什么不照做 |
|---|---|
| A-P1-12：`if (k < 3) return 0` 全局生效 | 会连 `LiveText` 的真实重叠一起关掉。正确做法是给 `appendDedup` 加参数 `minOverlap`，只有 `DoubaoWebAsr` 这种"每段独立建连、零音频重叠"的调用方传 3，`LiveText` 保持 1 |
| A-P1-11：对豆包网页版"直接关掉该规则" | 豆包网页版在同一文件内仍会跨段回吐，规则该留、只该把窗口从"整篇"收到"最近 200 字" |
| B-P2-4：加 `threaded=True` | 已经是 True（Flask ≥1.0 默认），加了是空操作。这条的真问题是**首屏串行生成概要**，应该把 `ensure_hourly/ensure_daily` 挪到 `sync_loop` 线程、`index()` 只读缓存 |
| A-P0-2：`3303/3307 → AsrResult(false, ...)` 单独上线 | 不配记账就是无限重试。必须和第 1 批的 `_failed/` 记账一起上 |
| A-P3-31：release 签名 | 现在是自用 debug 包，加 keystore 属发版流程决定，不建议顺手做；但那 7 个 APK 确实不该继续留在可共享目录 |
| B-P2-8 / B-P2-9（路径穿越 / token 落盘） | 真正成立，但前提是"网盘里有别人写的恶意目录名"，当前是单人自用网盘。建议排到最后，用 `safe_component()` + 脱敏正则一次做掉即可 |

---

## 七、核验方式与未覆盖

**做了**：逐个打开被引用的文件与行号（App 端 26 个文件、后端 11 个脚本），
对 P0/P1 全部 30 条逐行确认；P2 全部 28 条确认；P3 抽验 25 条；
用本机 Flask 3.1.3 源码核实 B-P2-4；用 `env | grep -i proxy` 确认 B-P2-7 在本机可复现
（`HTTP_PROXY=127.0.0.1:53117`）。

**没做**：未运行 App、未在真机验证 30 分钟片段的失败形态、未调用任何云端接口、
未启动 `server.py` 复现首屏卡顿时长。

**仍属"需验证"**：A-P1-6（服务端 2.5s 静默是否常见）、A-P1-21（竞态的真实表现）、
A-P2-17（`SimpleDateFormat` 并发的实际后果）、B-P1-6（两台设备撞号概率）。
这几条的**代码层面缺陷是确定的**，只是"多大程度上会撞上"要真机数据。

---

## 八、实施记录（0.6.2，2026-11-17）

决策：**第 0 批选 A（单片回到 3 分钟）**，第 1 批（P0 + 记账）同批上线。

版本：`VERSION` 0.6.1 → **0.6.2**，`versionCode` 12 → **13**。

### 1. A 方案：单片 30 分钟 → 3 分钟

| 文件 | 改动 |
|---|---|
| `Capture.kt:65` | `maxSegmentMs = 3 * 60_000`，并把"为什么是 3 分钟"写成下游 5 条链路的**最小口径**（腾讯 5 分钟 / 百度 60 秒 / WorkManager 10 分钟 / 阿里 10MB / Groq 25MB） |
| `Capture.kt` 注释 4 处 | 顶部取向说明、状态机、续段、`close(byLength)`、落盘回调 |
| `TencentAsr.kt:34` | 原注释「单片上限 55 秒」（其实是百度的切片值）改为「3 分钟按 3 倍速推流约 60 秒」 |
| `AsrSettings.kt:110` | 「30 分钟一段切成 30 次请求」→「每段按 55 秒再切」 |
| `Upload.kt:94`、`BaiduCookieSink.kt:132` | 体积说明改为 2.2MB；**逐块 MD5 保留**（网盘上还有 0.6.0/0.6.1 录的 21MB 片段） |
| `Spool.kt:63`、`RecorderService.kt:242` | 「30 分钟续段」→「到点续段」 |
| `MainActivity.kt:359` | 首页说明改 `0.6.2：3 分钟一段` |
| `README.md`、`docs/ARCHITECTURE.md` | 版本徽章、"30 分钟一段"→"3 分钟一段"、`err_no` 语义表 |
| `backend/asr.py:270` | 「压到 2 分钟」→「压到 3 分钟」 |

### 2. P0-1 豆包官方 WS 超时

`DoubaoAsr.kt:176`：`return ""` → `throw RuntimeException("识别超时（65s 无结果）")`。
原来超时会被 `transcribe()` 的 `text.isBlank()` 判成「这段没人说话」，
写一个空 txt 后 `exists()` 永久为真 —— 一次超时 = 这段永久丢失。

### 3. P0-2 百度 3303/3307

`BaiduAsr.kt`：拆成 `3301 → ok=true`（确认无内容）、`3303/3307 → 先原样重试一次，
仍失败 → ok=false + note`（对齐 `backend/asr.py` 的 `retried` 口径）。
后端 `asr.py` 同步收紧：3303/3307 重试后 **raise**，不再 `return []`。

### 4. 记账与退避（新增 `TranscriptionRetry.kt`）

- prefs `asr_retry`：`n_<id>` 次数、`t_<id>` 下次可试时间、`e_<id>` 原因；
- 退避 **5m → 30m → 2h → 12h → 24h**；普通失败 5 次、解码失败 3 次（`DECODE_ATTEMPTS`）；
- 到顶写 `files/transcripts/_failed/<id>.json`（clipId/attempts/lastError/engine/failedAt/hint），
  **不写空标记、不再重试**；
- `TranscribeWorker`：`Result.retry()` 改成「自己算下次到期时间 + `enqueue(delayMs)`」，
  避免 WorkManager 30 秒起的指数退避和 5m/30m 两套节奏打架；
- 空标记与失败标记彻底分离：只有 `ok=true, text=null` 才写空 txt；
- 页面可见：概要页统计块加红字「全机另有 N 段转写连续失败」，
  设置页加「重新排队这 N 段」按钮（`retryAllAbandoned`）。

### 5. 后端 B-P1-1

- `pipeline.py` 新增 `failed_dir / asr_deferred / note_asr_failure / clear_failure / count_failed`；
  失败分支不再 `print + continue`，成功分支清账；
- `_failed` 刻意放在 `transcripts` 的**同级**：`collect_cached()` 会 `rglob("*.json")`，
  放在里面会被当成转写缓存解析；
- `server.py`：`get_transcriber()` 进程级单例（每 60 秒重建一次、百度 token 缓存跟着失效的问题消掉），
  `sync_once` 返回 `failed` 计数并写进 `last_sync.txt`。

### 6. 验证

| 项 | 结果 |
|---|---|
| Kotlin 编译 `:app:compileDebugKotlin` | **BUILD SUCCESSFUL**（Gradle 9.3.1 + AGP 8.13.1 + JDK 21，`--offline`） |
| 后端 `py_compile server.py pipeline.py asr.py` | 通过 |
| 记账逻辑功能测试（临时目录 + 假 transcriber） | 5 次退避时间递增、第 5 次 `gave_up=true`、下一轮直接跳过、成功一次后只调 1 次 API、失败记录被清除、`_failed` 不出现在 `cache.rglob("*.json")` |

**没做**：未装真机跑一轮真实录音；未调用任何云端接口（豆包/百度均为语义改动，未验证真实返回）；
未跑 `assembleDebug` 出包。

**已知不可追溯**：0.6.1 已经被写成空 txt 的片段**无法区分**「真静音」和「超时丢的」，
这批历史损失只能靠人工抽查（空 txt 且时长 > 30 秒的片段最可疑）。
