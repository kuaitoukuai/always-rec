# AlwaysRec 代码缺陷审查 · 2026-11-17

> **审查基线**：工作区 `3744459` + 未提交改动，`VERSION` = `0.6.1`，`versionCode` = 12，
> APK `always-rec-v0.6.1-debug.apk`（2026-11-17 17:35）。
> **审查范围**：Android 客户端 38 个 Kotlin 文件、Python 后端 30 余个脚本、构建配置、清单文件。
> **审查方式**：纯静态阅读 + 交叉核对，未运行 App、未调用任何云端接口、未使用真实凭据。
> **声明**：本文档只做记录，**没有修改任何业务代码**。所有行号以本文档写就时的文件为准。
> 标注「需验证」表示依赖服务端行为 / 真机 / 运行时环境，静态阅读无法证实。

---

## 摘要：如果只修五件事

1. **两处「失败被当成静音」**——豆包官方 WS 超时、百度 3303/3307 服务端错误，都会写一个
   空转写文件当「已处理」标记，那一段录音从此**永久不再尝试**。
   （`DoubaoAsr.kt:176-178`、`BaiduAsr.kt:164`）**改 4 行，收益最大。**
2. **单片 30 分钟，但没有任何引擎/后端跟得上**——`Capture.kt:57` 在 0.6.0 把上限从几十秒
   改到 30 分钟，7 个 App 引擎和 4 条后端 ASR 的路由全部仍按「一片几十秒」假设编写。
   16k/16bit 单声道 30 分钟 = 57.6 MB PCM，逐条都会撞上限。
3. **失败片段没有任何「已尝试」记账**——`server.py` 每 60 秒对最近两天重跑一次完整转写，
   任何一段永久失败的音频**每天被重新计费约 1440 次**。这是当前最大金额风险。
4. **保活链有三个断点**——缺电池优化权限（点了没反应）、自启动跳转失败无提示、
   通知权限被丢弃导致看门狗喊不出来。三个串起来正好是「录音被杀 → 没人知道 → 不恢复」，
   与 `Watchdog.kt` 的设计目的完全相反。（A-P1-22 / A-P2-12 / A-P2-11）
5. **凭据以明文躺在 7 个 debug APK 里**——BDUSS、三家云厂商 SecretKey、DeepSeek Key、
   2151 字符的豆包登录态 Cookie，`apktool d` 即可取出。（A-P3-31 / D-10）

**统计**：共 **113 条** —— P0 2 条、P1 28 条、P2 28 条、P3 55 条；
另有 12 条文档与实现不一致单列在第五节。

其中「同一处改动能同时修掉多个问题」的最佳候选是 **A-P2-9**（豆包凭据改走 `AsrSettings`），
一次改动同时修掉 A-P3-20、D-11 和设置页的死路提示。

---

## 一、P0 —— 会让转写永久丢失

### A-P0-1　豆包官方 WS 超时返回空串，被上层判成「确认无人说话」

**位置**：`app/src/main/java/com/daluo/alwaysrec/DoubaoAsr.kt:176-178`、
`DoubaoAsr.kt:78-80`、`Transcribe.kt:101-105`

**证据**

```kotlin
// DoubaoAsr.kt:176-178  —— 注释说"交给 Worker 重试"
if (!latch.await(65, TimeUnit.SECONDS)) {
    return ""                                   // ← 返回空串，不是失败
}
```

```kotlin
// DoubaoAsr.kt:78-80
if (text.isBlank() || AliyunAsr.isJunk(text)) BaiduAsr.AsrResult(true, null)   // ok = true
```

```kotlin
// Transcribe.kt:101-105
// 调用成功但没内容：写个空文件当作"已处理"标记
r.ok -> { store.save(meta.id, ""); UploadWorker.queueText(..., " "); done++ }
```

**触发条件**：任何一次识别超过 65 秒（30 分钟音频在 `bigmodel_nostream` 上「需验证」是否必然超时，
但网络抖动、服务端排队、`writeTimeout(60s)` 与 `latch.await(65s)` 几乎同点，命中概率不低）。

**后果**：`ok=true, text=null` → `TranscriptStore.exists()` 从此为真 →
**这段 30 分钟音频的转写永久不可能重试**，而且 UI 上显示为「已解析」。
注释与实现对不上：注释写「交给 Worker 重试」，实际写的是「永久完成」。

**建议**：`recognize()` 返回 `String?`，`null` 才代表「确认没内容」；超时改 `throw`
或在 `fold` 里返回 `ok=false`。`Transcribe.kt` 不要仅凭 `ok` 就写空标记。

---

### A-P0-2　百度的「服务端错误」被当成「音频质量差」写空标记

**位置**：`app/src/main/java/com/daluo/alwaysrec/BaiduAsr.kt:143-166`（关键在 `164`）

**证据**

```kotlin
// 音频质量差/引擎识别不出 → 不是失败，当作「这段没内容」
3301, 3303, 3307 -> AsrResult(true, null)
```

**触发条件**：百度 `err_no` 语义中，**3301** 是音频质量差（可判静音），
而 **3303 / 3307 是服务端问题与后端识别出错**，属于临时性故障。
另外 `BaiduAsr.kt:39` 的 `MAX_CHUNK_SEC = 55` 与官方对 3307 的提示
（建议 16000 采样率、**时长低于 30 秒**）冲突，长片段更容易稳定命中 3307。

**后果**：与 A-P0-1 相同的**永久空标记**。一段 96kbps、21 MB 的录音，
在服务端抖一下之后被记成「没人说话」，且不再重试。

**建议**：只保留 `3301 -> ok=true, null`；`3303/3307` 改成 `AsrResult(false, null, "服务端错误 err_no=$err")`。
同时把 `MAX_CHUNK_SEC` 降到 25–28 秒。

---

## 二、P1 —— 功能错误、重复计费、无法自愈

### A-P1-1　单片上限 30 分钟，但没有任何引擎跟得上（全局根因）

**位置**：`Capture.kt:57`（30 分钟）对照以下全部假设

| 位置 | 假设 | 与 30 分钟冲突 |
|---|---|---|
| `TencentAsr.kt:36` | 「手机单片上限 55 秒，天然在 5 分钟内，不需要切片」 | 推流 10 分钟 > `WAIT_SECONDS=120` |
| `BaiduAsr.kt:39` | `MAX_CHUNK_SEC=55`（有切片） | 尚可，但见 A-P0-2 的 3307 |
| `AliyunAsr.kt:44,72` | 整份 `readBytes()` → base64 → JSON | 21.6 MB → 峰值 150 MB+，OOM |
| `GroqAsr.kt:62-95` | 整段解码 → WAV → 单次上传 | 57.6 MB > 官方 25 MB 上限，必 413 |
| `DoubaoWebAsr.kt:49` | 13 秒切段 | 139 段 × 6 s ≈ 14 分钟 > WorkManager 10 分钟 |
| `DoubaoAsr.kt:70-75` | 整段推流，不切片 | 9000 个 gzip 帧，「需验证」 |
| `backend/asr.py:269-271` | 注释写「单片上限 2 分钟，所以不需要切片」 | 与 `Capture.kt:57` 直接矛盾 |

**后果**：越长的片段（信息量越高）越必然失败；而失败的片段又会被 A-P0-1/A-P0-2
写成永久空标记，或（后端）每 60 秒重试一次。

**建议**：二选一，不要停在中间状态——
① 把 `maxSegmentMs` 改回已验证的 2–3 分钟；或
② 引入统一 `PcmSplitter`，App 端 7 个引擎与后端 4 条 ASR 全部走同一个 55 秒切片器，
   并把 sub-segment 偏移合并回 `Segment.start`。

---

### A-P1-2　豆包网页版：中途致命失败后，上半段被当完整结果提交

**位置**：`DoubaoWebAsr.kt:77-102`（`94` 的 `break`、`101` 的 `ok=true`）

**证据**

```kotlin
if (!text.isNullOrBlank()) TextMerge.appendDedup(sb, text)
if (err != null && isFatal(err)) break            // L94：第 3~N 段根本没发
...
if (out.isEmpty() && lastErr.isNotEmpty()) BaiduAsr.AsrResult(false, null, ...)
else BaiduAsr.AsrResult(true, out, "豆包网页版 ${chunks.size} 段")   // L101
```

**触发条件**：多段文件中第 2 段遇到 `710022002`（风控）或任意 fatal 错误。

**后果**：`out` 只是前 1–2 段的文本，却返回 `ok=true` →
`TranscribeWorker:85-98` 立刻落盘并 `queueText` → 后面 90% 的语音内容**永久消失，
且没有任何错误标记**。对照 `TencentAsr.kt:77` 的写法（任一片失败即整段失败）可见此处漏了回滚。

**建议**：`break` 时置 `abort=true`，判据改为「所有段都成功」，而不是「至少一段有字」。

---

### A-P1-3　豆包网页版：检不出语音时把 57.6 MB 整段推流，且忽略 `send()` 失败

**位置**：`DoubaoWebAsr.kt:141`、`198-202`

**证据**

```kotlin
if (segs.isEmpty()) return listOf(pcm)            // 整段不切
...
webSocket.send(bs(pcm.copyOfRange(i, i + n)))     // 返回值被丢弃
Thread.sleep(PACE_MS)                             // 每 8 KB 睡 60 ms
```

**后果**：57.6 MB ÷ 8192 B = 7038 片 × 60 ms ≈ **7 分钟**纯发送。
而 `latch.await(30s)`（`254`）早已返回、`ws.close()`（`255`）已执行，
发送线程仍继续 `send()` 并 sleep，白占一个线程 + 一条 TLS 连接；
最终返回 `ok=true` 空结果 → 又是一个空标记。

**建议**：`segs.isEmpty()` 时按 `MAX_CHUNK_SEC` 硬切，不要整段返回；
`if (!webSocket.send(...)) break`；发送循环里检查 `latch.count == 0L` 提前退出。

---

### A-P1-4　豆包网页版：30 分钟文件必然超过 WorkManager 10 分钟上限，且无断点

**位置**：`DoubaoWebAsr.kt:81-95` + `Transcribe.kt:67`

单段成本 = 建连 + 13 s 音频以 4.27 倍速推送 3.06 s + 空闲 2.5 s 收尾 ≈ **6 s**。
1800 s ÷ 13 s = **139 段 × 6 s ≈ 14 分钟**。`Upload.kt:254` 自己写明 WorkManager 单次上限 10 分钟。

**后果**：任务在第 ~100 段被杀；因为没有任何「已完成到第几段」的持久化，
`Result.retry()` 从第 1 段重来——重复计费，且**永远转不完**（活锁）。
`UploadWorker` 有 `BUDGET_MS`，转写这条链没有。

**建议**：加 `deadline = now + 7min`，超时返回可重试失败并把「已完成段数 + 文本」
写进 prefs，下一轮从该偏移续传。

---

### A-P1-5　`split()` 为每段复制 PCM，峰值内存翻倍

**位置**：`DoubaoWebAsr.kt:163-167`；同类放大在 `AacDecoder.kt:52,108`

```kotlin
return out.map { (a, b) -> pcm.copyOfRange(from, to) }
```

57.6 MB 原始 PCM + 57.6 MB 分片副本同时存活，再叠加 `bs()` 的 ByteString 拷贝与
`AacDecoder` 内部 `ByteArrayOutputStream` 的扩容峰值。`AndroidManifest.xml` 未开
`largeHeap`，工作堆常见 192–256 MB。

**建议**：`split()` 改成返回 `List<IntRange>`，推流时从原 `pcm` 切片；
`runChunk` 接受 `(pcm, from, to)`。`AacDecoder` 输出加 `> 64 MB` 保护。

---

### A-P1-6　豆包网页版：看门狗把「服务端还在排队」误判为「没人说话」

**位置**：`DoubaoWebAsr.kt:240-260`（`248` 的 2.5 秒、`258` 的空响应判定）

```kotlin
if (System.currentTimeMillis() - last > 2500) break
...
if (errRef.get() == null && !gotAny.get()) errRef.set("无响应…")
return textRef.get() to errRef.get()          // 可能是 ("", null)
```

`gotAny` 只要收到**任何**一条消息就为真（包括一条空的中间 `result`）。
若服务端在中间结果后需要 >2.5 s 才发这一段最终文本（4.27 倍速推送本身就在制造积压），
这里返回的 `""` 被上层当成「确认无人说话」，又写一个空标记。

**建议**：`gotAny` 改为「收到过非空 Text」；超时且无文本时置 `err = "超时未收到结果"`。

---

### A-P1-7　豆包官方 WS：整段推送写在 OkHttp 回调线程里，零节流

**位置**：`DoubaoAsr.kt:106-143`

```kotlin
override fun onOpen(webSocket: WebSocket, response: Response) {
    while (offset < pcm.size) {
        webSocket.send(bs(pack(...)))      // 没有 sleep，没有返回值检查
        offset = end
    }
}
```

**后果**：(1) 回调线程被独占，`onMessage` 在此期间完全无法执行，服务端提前回的错误帧读不到；
(2) OkHttp 写队列无背压，30 分钟音频的 9000 个压缩帧可能整体堆在内存里；
(3) 服务端不读时阻塞到 `writeTimeout(60s)`，与 `latch.await(65s)` 几乎同点 → 落到 A-P0-1。

**建议**：与 `TencentAsr.kt:104-119` 一样起独立推流线程并按 `CHUNK_MS` 节流；
每包 `if (!webSocket.send(...)) break` 并置错。

---

### A-P1-8　腾讯：55 秒假设失效，30 分钟片段 100% 失败并白烧 120 秒

**位置**：`TencentAsr.kt:36,41-43` 对照 `Capture.kt:57`

`FRAME_SLEEP_MS=67`（3 倍速）→ 1800 s 音频需 **9000 帧 × 67 ms ≈ 10 分钟**推流，
而 `WAIT_SECONDS=120` 在第 2 分钟就超时。按腾讯单连接 5 分钟上限，无论等多久都不可能成功。

**后果**：腾讯引擎对 0.6.0 之后的所有片段 100% 失败，且每次失败先在
`WorkLock.asr` 里烧掉 120 秒——整条转写队列被它拖死。

**建议**：`transcribe()` 内按 ≤240 秒切片，每片单独建连；`WAIT_SECONDS` 按片长动态算。

---

### A-P1-9　阿里：整份 AAC base64 内联进 JSON，30 分钟片段必然 OOM

**位置**：`AliyunAsr.kt:44,72`

```kotlin
val b64 = Base64.encodeToString(audio.readBytes(), Base64.NO_WRAP)   // 21.6MB → 57.6MB(UTF-16)
... post(payload.toString().toRequestBody(JSON))                     // 再复制一份 ~58MB
```

峰值 ≈ 21.6 + 57.6 + 58 + OkHttp 编码缓冲 ≈ **150 MB+**。
`SettingsActivity.kt:315` 的「测试」按钮直接作用于最新片段（30 分钟），极易当场 OOM/ANR。

**建议**：按 20 秒切片后逐片调用；或至少 `audio.length() > 8MB` 时返回明确失败。

---

### A-P1-10　Groq：无大小检查（57.6 MB > 25 MB 上限），且先解码后校验代理

**位置**：`GroqAsr.kt:62-95`、`153-170`

```kotlin
val pcm = AacDecoder.decodeToPcm(audio) ?: ...        // 57.6MB
.addFormDataPart("file", "clip.wav", toWav(pcm)...)   // 再复制 → 峰值 115MB
...
val proxySpec = AsrSettings.groqProxy(ctx).trim()     // L88：代理校验在解码/组包之后
```

Groq 单文件上限 25 MB（免费档），57.6 MB 必 413。
而「代理格式错误」这种零成本可判的输入，却要等解码完 57.6 MB 才发现。

**建议**：`transcribe()` 开头先做代理校验 + 大小判断；`toWav` 改为流式写 header，避免整段复制。

---

### A-P1-11　`TextMerge` 的 6 字全文去重会删掉真实的重复语句

**位置**：`TextMerge.kt:52-53`

```kotlin
if (add.length >= DEDUP_MIN_LEN && acc.contains(add)) return ""
```

`acc` 是**整个文件**已累积的全文（`DoubaoWebAsr.kt:91` 在 139 段循环里持续 append）。
用户在一段 30 分钟录音里两次说「档案管理系统上线了」（10 字 ≥ 6），第二次被静默丢弃；
报手机号、念地址、复述需求时同样命中。

`TextMerge.kt:18` 的注释自己写「短片段一律保留——短重复更可能是真实口语」，
但 `DEDUP_MIN_LEN = 6` 对中文并不「短」——一个 6 字业务短语自然重复的概率很高。

**建议**：三处同时改——(1) `contains` 只在最近 ~200 字窗口内查；
(2) `DEDUP_MIN_LEN` 提到 15 以上；(3) 对「段间无音频重叠」的调用方（豆包网页版）直接关掉该规则。

---

### A-P1-12　`TextMerge.overlap()` 没有最小长度门槛，会吃掉句首真字

**位置**：`TextMerge.kt:29-36`

```kotlin
for (k in limit downTo 1) { if (acc.endsWith(next.substring(0, k))) return k }
```

上一段结尾「…他说对」，下一段「对，就是这样」→ `k=1` → `add = "，就是这样"`，**「对」被删**。
由于 `DoubaoWebAsr.split()` 切出来的音频**零重叠**，这种 1 字重叠百分之百是巧合。

**建议**：`if (k < 3) return 0`；或只在调用方声明「段间有音频重叠」时启用去重。

---

### A-P1-13　`SamanthaAsr` 断连后每 3 秒重连，无退避/冷却/限额，期间音频全丢

**位置**：`SamanthaAsr.kt:201-210`

```kotlin
if (now - lastReadyAt > 3_000) { lastReadyAt = now; rotate() }   // 每 3s 重连
continue                                                          // 前面的音频直接丢
```

对照 `LiveText.kt:176-189` 里成熟的做法（`MIN_GAP_MS` + 60 秒窗口 `MAX_PER_MIN` + `cooldownUntil`）。
Cookie 过期（709599054）或风控（710022002）时，这里会带着同一个过期 Cookie
**每 3 秒撞墙一次**，且这段时间的音频全部丢弃（`continue` 前没有 preroll 缓冲，
对比 `LiveText.kt:152-153`）。

**建议**：移植 `LiveText` 的冷却/窗口逻辑；`!wsReady` 时把帧压进 8 帧 preroll，`onOpen` 后补发。

---

### A-P1-14　`SamanthaAsr` 收到业务错误码后仍继续推送，最多白吞 13 秒

**位置**：`SamanthaAsr.kt:126-144`

```kotlin
if (code != 0) { onStatus(...); return }      // wsReady 仍为 true
```

限流/协议错误后 `wsReady` 保持 `true`，录音线程继续 `ws?.send(...)`（`212`），
服务端全部丢弃；只有 `sentInSession` 满 13 秒触发 `rotate` 才换连接。

**建议**：`code != 0` 时 `wsReady = false` + 按错误码设 `cooldownUntil`（照抄 `LiveText.kt:227-249`）。

---

### A-P1-15　`SamanthaAsr.commitPartial()` 的「2 字重复即丢」比 TextMerge 更激进

**位置**：`SamanthaAsr.kt:66-79`

```kotlin
val max = minOf(8, p.length, acc.length)                      // 硬编码 8
if (add.length >= 2 && !acc.contains(add)) committed.append(add)   // 2 字重复就丢
```

听写里「好的」「可以」「行」这类高频短语，第二次出现就被吃掉。
再叠加与 `TextMerge`（20/6）**不同的**一套参数，行为不可预测。

**建议**：删掉本方法，统一调用 `TextMerge.appendDedup(committed, p)`（`LiveText.kt:298` 已是这么做的）。

---

### A-P1-16　解码失败的文案前缀不一致，让 3 次重试机制对豆包网页版完全失效

**位置**：`DoubaoWebAsr.kt:70` 对照 `Transcribe.kt:109`

```kotlin
?: return@withContext BaiduAsr.AsrResult(false, null, "AAC 解码失败")   // 豆包网页版
...
r.note.startsWith("解码") -> { ...连续 3 次才写空标记... }              // Transcribe
```

`"AAC 解码失败"` 不以 `"解码"` 开头 → 落到 `else -> failed++` → `Result.retry()`
走 WorkManager 指数退避（最长 5 小时），耗尽后**既不留空标记也不报错**，
该片段永远停在「未转写」。其余 5 个引擎都是 `"解码失败"`，只有豆包网页版不一致。

**建议**：统一为 `"解码失败：AAC"`；更稳的是 `Transcribe.kt:109` 改用 `r.note.contains("解码")`。

---

### A-P1-17　`Spool.markAttempt` 忽略 `renameTo` 返回值，会导致同一片段无限重复上传

**位置**：`Spool.kt:173-176`，配合 `Spool.kt:103-107`

```kotlin
if (success && meta.audio.exists()) {
    meta.audio.renameTo(File(doneDir, meta.audio.name))      // 返回值没看
    metaFile.renameTo(File(doneDir, metaFile.name))          // 返回值没看
}
```

```kotlin
fun pending(): List<SegmentMeta> =
    pendingDir.listFiles { f -> f.name.endsWith(".meta") }   // 不过滤 uploaded
        ?.mapNotNull { readMeta(it) } ...
```

**触发条件**：`renameTo` 失败（目标已存在、存储配额、文件被占用——Android 上 `renameTo`
是 `rename(2)`，跨挂载点会 `EXDEV` 失败）。

**后果**：`meta` 留在 `pending/` 且 `uploaded=true`，而 `pending()` **不按 `uploaded` 过滤**，
于是这段音频每一轮上传都会被重新上传一次，永不消失、永不进 `done/`，`pruneUploaded` 也扫不到它。

**建议**：检查返回值，失败时用 `copy + delete` 兜底；同时 `pending()` 过滤 `!uploaded`。

---

### A-P1-18　上传 Sink 每次都是新实例，`ensureDir` 的目录缓存不跨轮次存活

**位置**：`Upload.kt:477-503`（`Uploader.current` 每次 new）对照 `BaiduCookieSink.kt:219`

```kotlin
private val ensuredDirs = ConcurrentHashMap.newKeySet<String>()   // 实例字段
...
// BaiduCookieSink.kt:216-218 注释："网盘目录在本次进程内不会消失，缓存住即可"
```

**精确描述**（避免夸大）：单次 `doWork()` 内部**是**有缓存的——一个 Sink 实例传完整批文件。
问题在**跨轮次**：`Uploader.current(ctx)` 在每个 Worker 运行、`Heartbeat.beat`（每 10 分钟）、
以及 `RecorderService` 每次触发时都重新 `new BaiduCookieSink(...)`，`ensuredDirs` 随之归零。

**后果**：每轮都要对 `/录音记录`、`/录音记录/<设备>`、`/录音记录/<设备>/<日期>`
逐级 `list + create`。按 15 分钟周期任务 + 10 分钟心跳 + 每次封片的 WiFi 触发估算，
一天会有数百次重复的目录探测请求——正是 `BaiduCookieSink.kt:216` 注释想避免的
「既慢又更容易触发风控」。注释说「进程内缓存住即可」，但实现实际只做到了「单轮内」。

**建议**：把 `ensuredDirs` 提成 `companion object` 的静态集合（按 dir 字符串），
或把 Sink 做成进程级单例。

---

### A-P1-19　`UploadWorker` 对 0.6.0 之前的老片段永不补传 `<id>.json`

**位置**：`Upload.kt:437-447`

```kotlin
val wantSidecar = meta.bitrate > 0      // 老片段的 meta 里没有 bitrate
val sideOk = when {
    !audioOk -> false
    !sink.supportsCompanion -> true
    !wantSidecar -> true                // ← 老片段直接当"元数据已传"通过
    else -> ...
}
```

**后果**：`Spool.recoverOrphans`（`Spool.kt:148-157`）补写的 meta **没有 `bitrate` 字段**，
`commit()` 之前录的片段也没有。这些片段在网盘上只有 `.aac`、没有 `.json`，
后端只能从文件名猜时间——这与 0.6.0 自己的设计目标（「时间信息不会只存在于手机里」）冲突。
注释说这是为了「一千多条历史积压少一半请求」，属于有意的取舍，但**恢复出来的孤儿片段
恰恰是最需要时间信息的那些**。

**建议**：`wantSidecar` 改为 `meta.bitrate > 0 || meta.recovered`；
或给 `recoverOrphans` 补一个 `bitrate=0` 之外的显式 `recovered=true` 分支单独处理。

---

### B-P1-1　后端：转写失败没有任何「已尝试」记账，看板每 60 秒重试一次

**位置**：`backend/server.py:373-388`、`326-335`；`backend/pipeline.py:282-291`

```python
# server.py：同步线程每 60 秒跑一轮
r = sync_once(recent_dates(days))
time.sleep(interval)
```

```python
# pipeline.py：失败只 continue，不写任何标记
try:
    segs = transcriber.transcribe(str(clip.path))
except Exception as e:
    print(f" 失败: {e}")
    continue                # ← 下一轮还会再转一次、再计费一次
```

**后果**：任何**永久性失败**的片段（AAC 损坏、30 分钟超限、欠费、`dev_pid` 不被接受）
都会在之后每个 60 秒周期被重新解码并重新调用云端 API，**一天约 1440 次**。
而且 `server.py:333` 每轮都 `asr_mod.build()` 新建 transcriber，token 缓存也一并失效。

**建议**：写一份 `data/transcripts/_failed/<clip>.<device>.json`（含 `error/attempts/next_retry_at`），
指数退避（5m/30m/2h/12h，上限 5 次），超过上限只在页面提示「N 片需人工处理」。

---

### B-P1-2　后端：回写网盘「先删后传」，删除成功而上传失败时手机端该日纪要直接消失

**位置**：`backend/publish.py:149-161`

```python
if not pan.delete(f"{remote_dir}/{day}.json"):
    raise RuntimeError(...)
pan.upload(str(json_path), remote_dir, f"{day}.json")
```

**后果**：删除成功、`upload` 因网络抖动/配额失败时，`<设备>/_摘要/<day>.json`
在云端**已经不存在**；App 下次打开显示「无内容」，且旧内容不可从云端恢复。
这个窗口每次回写都出现；App 恰好在此期间拉取也会读到 404。
`md` 分支（`160-161`）更隐蔽：`pan.delete` 的返回值被忽略。

**建议**：改为「上传到临时名 → 删旧 → 改名」，让远端任何时刻都有一份完整文件。

---

### B-P1-3　后端：幻觉词按整段文本匹配，「订阅/转发」会整片吞掉真实业务对话

**位置**：`backend/asr.py:26-30` 及 `321-323`、`563-565`、`894-896`、`810-814`

```python
HALLUCINATION_PATTERNS = ("请不吝点赞", "订阅", "转发", "打赏", "明镜", ...)
...
if any(p in text for p in HALLUCINATION_PATTERNS):
    self.dropped.append(("hallucination", text[:40]))
    return []            # ← 整片丢弃
```

**触发条件**：整片输出的引擎（DashScope / 豆包 / 百度切片）里出现
「你帮我**转发**一下那份合同」「公众号**订阅**号推文」这类真实业务语句。

**后果**：整段 30 分钟的转写结果被丢弃 → `save_cached` 写入空数组 →
该片段**永久判定为「没人说话」**，日报少了整段内容且不再重试。
注意 App 端 `AliyunAsr.isJunk()`（`AliyunAsr.kt:167-172`）已经改成「整段几乎就是这句」的判定，
后端这一处是**旧实现，未同步**。

**建议**：改为句级/子串级剔除（`re.sub` 掉命中片段而不是整片丢弃），
或只在「命中词位于文本开头/结尾且文本 < 30 字」时判为幻觉。

---

### B-P1-4　后端：转写缓存非原子写，看板会静默丢片段

**位置**：`backend/pipeline.py:223-231`（写）、`backend/server.py:102-124`（读）

```python
(target / f"{clip_id}.json").write_text(json.dumps(...))   # 直接覆盖，非原子
```

```python
try:
    segs = json.loads(f.read_text(encoding="utf-8"))
except Exception:
    continue        # 半截 JSON → 该片段从看板消失，无任何提示
```

**后果**：`sync_loop` 后台线程正在写大片段（数百句）时，`GET /` 或 `/api/live`
（每 10 秒一次）读到半截 JSON → `except: continue`。用户看到「对话条数 / 最近 5 条 /
时段分布」在两次刷新之间抖动、片段数对不上。若进程在写一半时被杀，
缓存文件损坏 → 下次 `load_cached` 解析失败 → 重新付费转写（见 B-P2-5）。

**建议**：`save_cached` 改成 `.tmp` + `os.replace`（与 `save_durations` 一致）；
`load_lines` / `collect_cached` 对 `JSONDecodeError` 单独打日志并计数，在页面提示「N 个缓存损坏」。

---

### B-P1-5　后端：`durations.json` 读-改-写无锁，并发跑批会永久丢失真实时长

**位置**：`backend/pipeline.py:440-455`、`421-437`

```python
d = load_durations(work_dir)          # ① 读（快照）
...
tmp.write_text(json.dumps(d, ...))
tmp.replace(f)                        # 原子，但基于过期快照
```

**触发条件**：看板 `sync_loop` 与手工 `python pipeline.py --pan` 同时运行（本项目日常操作）。

**后果**：后写者用**旧快照**整体覆盖，丢掉对方新增的时长条目。
音频被清理后 `durations.json` 是唯一时长来源（`collect_cached:506` 才回落到 `end_max`，
而整片输出的后端 `end` 恒为 0），于是日报「录音总时长」永久变成 0/估算值，
页面显示「0 分钟」——**不可恢复**。

**建议**：加文件锁（`msvcrt.locking` / `filelock`）或约定单写者；退一步至少加
「读-比-写」二次校验并在冲突时重试 3 次。

---

### B-P1-6　后端：`clips` 表以 `clip_id` 为唯一主键，两台设备同名片段互相覆盖

**位置**：`backend/db.py:37-50`（PK）、`183-198`（upsert 不更新 `device`）、`202`

```sql
clip_id TEXT PRIMARY KEY,          -- 没有 device
...
ON CONFLICT(clip_id) DO UPDATE SET seconds = MAX(...), audio_path = ...   -- device 不在更新列里
```

`Spool.newId()` 是「秒级时间戳 + 1000..9999 随机数」（`Spool.kt:67-69`），
两台手机同秒触发、末 4 位相同时会撞号（概率低但存在，全天录音两台设备同时触发很常见）。

**后果**：`clips` 行保留先导入设备的 `device`，但 `segments` 已被第二台整体 `DELETE`
并按其 `device` 重写 → 库内 `clips`(device=主力机) 与 `segments`(device=备用机) 不一致，
JOIN 结果设备标签错、一半句子消失。

**建议**：主键改为 `(clip_id, device)`，或 `clip_id` 加设备前缀；
`ON CONFLICT` 中补 `device = excluded.device`。越晚改，历史库越难迁。

---

### A-P1-21　`LiveText` 的 `StringBuilder` / `ArrayDeque` / 计数器被三个线程同时读写

**位置**：`LiveText.kt:79-85`、`150-153`、`210-221`、`294-305`、`112-116`

```kotlin
private var ws: WebSocket? = null
private val committed = StringBuilder()        // 非线程安全，且非 @Volatile
private val preroll = ArrayDeque<ByteArray>()  // 非线程安全
```

**三个线程**：
- **录音线程**：`RecorderService` → `LiveText.onPcm` → `onFrame` → `commit()` → `committed.append/delete`
- **OkHttp WS 线程**：`onMessage` → `emit()` → `committed.toString()`；`onOpen` → `preroll.removeFirst()`
- **主线程**：`MainActivity` 按钮 → `LiveText.clear()` → `committed.setLength(0)`

**后果**：说话期间（`ready=false`，`preroll` 正被录音线程 `addLast`）恰好 WS 握手完成 →
`onOpen` 在 OkHttp 线程遍历同一条 `ArrayDeque`，可能抛 `NoSuchElementException`；
异常从 listener 抛出会让连接直接关闭，表现为实时文字「莫名断流」。
`committed` 的 `append` 与 `toString()` 并发时可能读到半截内容。
`sentInSession += f.size` 也在两个线程上自增。**具体表现需真机验证，竞态本身是确定的。**

**建议**：给 `committed` / `preroll` 加同一把锁，或把
`onPcm`/`onFrame`/`onOpen`/`onMessage`/`clear` 全部投递到
`Dispatchers.Default.limitedParallelism(1)` 上串行化；`sentInSession` 改 `AtomicInteger`。

---

### A-P1-22　缺 `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` 权限，「关闭电池优化」点了等于没点

**位置**：`RomHelper.kt:66-77`；`AndroidManifest.xml:4-13`（无该权限）；
`SettingsActivity.kt:192-196`；`MainActivity.kt:298-303`

```kotlin
fun requestIgnoreBatteryOptimization(activity: Activity) {
    if (pm.isIgnoringBatteryOptimizations(activity.packageName)) return   // 已白名单：静默返回
    runCatching {
        activity.startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
            data = Uri.parse("package:${activity.packageName}")           // 缺权限：系统直接结束
        })
    }                                                                     // 异常也被吞掉
}
```

Manifest 里全部权限只有 `RECORD_AUDIO / FOREGROUND_SERVICE /
FOREGROUND_SERVICE_MICROPHONE / POST_NOTIFICATIONS / INTERNET /
ACCESS_NETWORK_STATE / WAKE_LOCK`，**没有 `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`**。

**后果**：国产 ROM 上点「关闭电池优化」→ 屏幕一闪回到原页面，没有任何提示，
电池优化仍开启 → 录音几十分钟后被系统杀掉。**这正是 `Watchdog.kt:20-27` 注释里
11-15 那次事故的成因**，而保活链的第一步本身就没有接通。

**建议**：Manifest 补 `<uses-permission android:name="android.permission.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS" />`
（走 Google Play 需评估政策）；`requestIgnoreBatteryOptimization` 改成返回 `Boolean`，
失败时回落到 `Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS`（列表页，无需权限），
并在设置页按返回值给提示；已是白名单时也别静默，回一句「已经是无限制」。

---

### A-P1-23　`SettingsActivity` 的 `runCatching` 吞掉 `CancellationException`，退出页面后仍占着 `WorkLock.asr`

**位置**：`SettingsActivity.kt:308-333`（尤其 `313-319`、`332`）

```kotlin
lifecycleScope.launch {
    try {
        val r = WorkLock.asr.withLock {
            runCatching { LocalAsr.transcribe(this@SettingsActivity, meta.audio) }   // 吞 CancellationException
                .getOrElse { BaiduAsr.AsrResult(false, null, "异常 ...") }
        }
        lastResult = buildString { ... }      // 页面已销毁仍会执行
    } finally { testing = false }
    refresh()                                  // setContentView 在已销毁 Activity 上执行
}
```

`runCatching` 捕获 `Throwable`，**包含协程取消时从 `withContext(Dispatchers.IO)` 抛出的
`CancellationException`**。被吞掉后「取消」变成「正常返回」，后续照常执行。

**后果**：点「用最近一段录音测试当前引擎」后立刻按返回 → 测试协程不结束
（`LocalAsr` 内部是阻塞 OkHttp，最长 120 秒读超时），继续**占着 `WorkLock.asr`** →
后台 `TranscribeWorker` 整轮排队卡住，而这期间又可能有新片段积压。
返回后 `refresh()` 对已 `onDestroy` 的 Activity 调 `setContentView`，可能抛
`IllegalStateException` 或泄漏窗口。

**建议**：`runCatching` 换成显式 `catch (e: Exception)` 并 `if (e is CancellationException) throw e`；
`refresh()` 前加 `if (isFinishing || isDestroyed) return@launch`
（`CloudActivity.kt:65` 已有正确写法可参照）。

---

## 三、P2 —— 中等 / 边界 / 可观测性

### A-P2-1　日期竞态：概要/同步结果会写进「另一个日期」

**位置**：`SummaryActivity.kt:89-99`（`autoSyncIfStale`）、`540-547`（`generateSummary`）、
`145-151`（`render` 的加载协程）

```kotlin
lifecycleScope.launch {
    val path = BaiduPanReader.remotePath(day, ...)      // 用的是当前 day
    val text = ... downloadText(path) ...
    store.saveRemote(day, text)                         // await 之后 day 可能已被改
}
```

`day` 是可变成员（`SummaryActivity.kt:40`），顶栏「‹ ›」会改它。
`docs/CODE_REVIEW.md` 的 P2-2 在 2026-11-06 就记过同一个模式，**至今未修**，
且 0.6.0 新加的 `autoSyncIfStale` 又复制了一份。

**后果**：用户在等待期间切换日期，日期 A 的概要/同步结果被保存成日期 B，
`store.saveSummary` / `saveRemote` 会**覆盖**B 的旧内容。

**建议**：启动协程时 `val requestedDay = day`，全程用它；返回后若 `requestedDay != day`
则只写缓存、不刷新当前视图。

---

### A-P2-2　首页在主线程扫上千个文件

**位置**：`MainActivity.kt:125-129`、`131-139`、`147-149`；`Spool.kt:103-107`、`220-228`

```kotlin
if (System.currentTimeMillis() - lastArchiveAt > 5_000) {
    refreshQueue()      // Spool.pendingStats() → listFiles + 逐个读 .meta
    refreshArchive()    // Spool.statsForDay() 再扫一遍 pending + done
}
```

`pendingStats()` 会对每个 `.meta` 做 `Properties().load()`，`statsForDay` 再扫一遍
`pending/` + `done/` 并逐文件读 meta。0.6.1 的实测数据是 10285 段，
即使 `done/` 只保留 3 天（~500 段），**每 5 秒在主线程做数百次文件 IO**也是明显卡顿源。

**建议**：改到 `Dispatchers.IO` + `StateFlow`；或让 `Spool` 维护一个由
`markAttempt` / `commit` 增量更新的计数缓存。

---

### A-P2-3　`BaiduCookieSink` 把 `errno=-8`（文件已存在）当成秒传成功

**位置**：`BaiduCookieSink.kt:149-153`

```kotlin
val errno = pre.optInt("errno", -1)
if (errno != 0 && errno != -8) return fail("预创建失败：${describe(errno)}")
val uploadId = pre.optString("uploadid")
if (uploadId.isEmpty()) return true      // 秒传命中，文件已在网盘上
```

**触发条件**：重传一个同名的修正版（例如本地重新封装修复了尾部）。

**后果**：`errno=-8` 意味着**目标路径已有文件**，此时通常没有 `uploadid`；
代码把它当成「秒传成功」返回 `true`，`markAttempt` 把本地音频移进 `done/`，
而**云端保存的仍是旧内容**——本地「已上传」与云端实际内容不一致，且无任何提示。

注意区分：`errno=0` 且无 `uploadid` 才是真秒传（首次上传时云端已有同 MD5 文件）；
`errno=-8` 是「同名但内容不一定相同」。

**建议**：`errno=-8` 时先 `delete` 远端同名文件再重试 precreate；
或只把「`errno=0` + 无 uploadid」判为秒传，`errno=-8` 单独走覆盖流程。

---

### A-P2-4　`PanIndex.listAll` 的错误判断依赖异常文本，且有一个未使用变量

**位置**：`PanIndex.kt:300-304`、`131-133`、`195-202`

```kotlin
if (errno != 0) {
    if (errno == -9) return emptyList()
    throw IllegalStateException("list($dir) errno=$errno")
}
...
} catch (t: Throwable) {
    val msg = when {
        t.message?.contains("errno=-6") == true -> ...   // 靠字符串匹配
```

```kotlin
val today = dayFmt.format(java.util.Date())    // 声明了但从未使用（用了 yesterday）
```

**后果**：`errno=-6` 分支只在异常文本恰好包含该串时生效，任何包装层改动都会静默退化；
`today` 是 Kotlin 编译警告，不影响运行但说明这段逻辑改过之后没清理。

**建议**：定义 `PanListException(val errno: Int)`，用类型而非字符串分派；删掉 `today`。

---

### A-P2-5　「今日记录」页对每个日期各触发一次概要生成，且 `summarizing` 是单例闸门

**位置**：`SummaryActivity.kt:44`、`275-302`、`519-548`

```kotlin
private var summarizing = false          // 整个 Activity 一个布尔
...
} else if (day in summaryTried) { ... }
else {
    if (store.isSummaryStale(day)) generateSummary(items)   // 用的 items 是「当前 day」
}
```

```kotlin
private fun generateSummary(items: List<Transcript>) {
    if (summarizing) return
    summarizing = true
    summaryTried += day                  // ← 记的是 await 之前的 day
    lifecycleScope.launch {
        val result = PhoneSummary.daily(day, lines)   // ← 用的是 await 之后的 day
```

**问题 1（闸门过宽）**：`summarizing` 是页面级单值。用户切到另一个未生成概要的日期时，
`generateSummary` 直接 `return`，而 `summaryTried` 又没记这个新日期——
于是新日期既不显示「正在生成」，也不在「点这里重试」的分支里，
只会一直停在「本机正在生成概要…」直到用户离开页面。**用户会以为卡死了。**

**问题 2（与 A-P2-1 同一处竞态）**：`summaryTried += day` 在 await 之前读 `day`，
`PhoneSummary.daily(day, ...)` 在 await 之后才读 `day`。两者可以不是同一个日期。

**建议**：把 `summarizing` 改成 `mutableSetOf<String>()`（按日期记）；
`generateSummary(requestedDay, items)` 把日期作为参数传入，协程内不再读成员 `day`。

---

### A-P2-6　`SettingsActivity.onResume` 无条件重建整个界面，会把正在进行的测试结果冲掉

**位置**：`SettingsActivity.kt:47-54`、`297-333`

```kotlin
override fun onResume() {
    super.onResume()
    setContentView(buildUi())      // 每次回来都重建
}
```

`runTest()` 通过 `refresh()` 重建界面来展示「正在测试…」，
随后 `lifecycleScope.launch` 里网络返回再 `refresh()` 一次。
但 `onResume` 在「弹出权限对话框」「切后台再回来」时也会触发 `setContentView`——
若此刻测试协程还在跑，界面被重建后 `testing=true` 而 UI 上没有任何「正在测试」的提示，
用户以为没反应就会再点一次（被 `if (testing) return` 静默吞掉）。

**副作用（更实际）**：`setContentView` 每次都重建全部 View 和事件监听，
而这个页面有 8 个引擎按钮 + 若干对话框入口，切换引擎时的闪动与滚动位置丢失都来自这里。

**建议**：`onResume` 只在「引擎选择/凭据/BuildConfig 可能变化」时刷新；
更稳的是把可变部分拆成独立的 `LinearLayout`，刷新时只 `removeAllViews + rebuild` 该容器。

---

### A-P2-7　云盘归档会把「旧 bug 留下的日期带时间戳目录」重复计入

**位置**：`PanIndex.kt:50`（`dateRe`）、`168-172`

```kotlin
private val dateRe = Regex("""(20\d{2}-\d{2}-\d{2})""")
...
val m = dateRe.find(name)                     // ← find，不是 fullmatch
if (m != null) { consume(p, p, m.groupValues[1], ...) }
```

**触发条件**：网盘上残留 0.5.1 产生的目录，如
`/录音记录/<设备>/2026-11-13_20261115_120844/` —— `CHANGELOG` 0.6.0 已记录过这个 bug
（「会把同一天拆成好几份」），源码在 0.5.2 修了，但**网盘上的历史目录不会自己消失**。

**后果**：`dateRe.find` 取到 `2026-11-13`，该目录被当成 11-13 的另一份数据
`acc["2026-11-13"]` 再累加一次 → 「共 N 段」虚高，
而 `consume` 的缓存 key 是完整路径，两次扫描之间无法去重抵消。

**建议**：只接受 `Regex("""^\d{4}-\d{2}-\d{2}$""")` 的目录名作为日期目录
（与 `backend/pipeline.py:135` 的 `re.fullmatch` 写法保持一致）；
带后缀的目录单独归入「异常目录」并提示用户清理。

---

### B-P2-1　后端：小时概要目录写死 `backend/data`，`payload["hours"]` 永远为空

**位置**：`backend/summary.py:21-24` 对照 `pipeline.py:535`、`publish.py:65`、`db.py:32`

```python
# summary.py
HERE = Path(__file__).resolve().parent
WORK = HERE / "data"          # 永远 backend/data
```

```python
# pipeline.py
work_dir = Path(cfg["work_dir"]).resolve()   # 相对于 CWD，而不是 HERE
```

`config.json` 里 `work_dir` 是 `"./data"`（相对路径）。在仓库根目录执行
`python backend/pipeline.py --pan` 时，transcripts/download/durations/db 全落在 `<repo>/data/`，
而 `summary.py` 的 hourly/daily 仍写 `backend/data/hourly`；
`publish.load_hours(day, work_dir/"hourly", dev)` 于是**永远读不到小时概要**，
回写给 App 的 `payload["hours"]` 恒为 `[]`——App 里「分时概要」整块空白。
DB 也会分裂成两个文件。

**建议**：统一由 `load_config()` 注入绝对路径（`(HERE / cfg["work_dir"]).resolve()`），
让 `summary` / `db` 接受 `work_dir` 参数，禁止模块级常量。

---

### B-P2-2　后端：看板生成概要不分设备，两台手机的内容会串台

**位置**：`backend/server.py:699-720` 对照 `341-370`、`publish.py:60-64`

```python
# server.py index()：所有设备的 lines 混在一起
for h, ls in sorted(by_hour.items(), reverse=True):
    s = ensure_hourly(date, h, ls)          # 没有 device= 参数
daily = ensure_daily(date, lines)           # 同上
```

```python
# publish.py：按设备取 hourly，取不到就回落到根目录
if device and not src.is_dir():
    src = hourly_dir        # ← 根目录里是两台设备混合的概要
```

`pipeline.py:625` 明确按设备分别生成日摘要并写入 `daily/<设备>/`，
而看板这条路径把两台手机的句子混成一份写在 `hourly/` 根目录。
随后 `publish_day_from_cache` 为「备用机」打包时，`hours` 来自这份混合文件 →
**主力机的对话内容出现在备用机的日报里**——正是 `server.py:341-345` 注释说要避免的串台。

**建议**：`index()` 先按 `Line.device` 分组再分别 `ensure_hourly(..., device=dev)`；
删掉 `publish.load_hours` 回落到根目录的分支（宁可空着）。

---

### B-P2-3　后端：`pipeline` 每次跑批都用 `stamp=0` 重算日摘要

**位置**：`backend/pipeline.py:624-625`、`summary.py:41-44`

```python
ai_summary = summary.daily(day, day_lines, 0, device=dev)   # stamp=0 → 总是重算
```

调参/补数据期间一天跑 10 次 pipeline，就为同一份输入付 10 次日摘要费用（每次还带 3 路重试）；
且覆盖 `daily/<day>.md` 后看板的 `_cached` 会认为「比转写文件新」，下次刷新不再重算，
页面内容被悄悄换成最后一次跑批的结果。

**建议**：`stamp` 传 `newest_mtime(day)`（该函数已在 `server.py:262` 实现），
或在 prompt 里加内容指纹，指纹相同直接复用。

---

### B-P2-4　后端：LLM 调用在请求线程里串行执行，且 Flask 单线程 → 看板可被卡死

**位置**：`backend/server.py:696-720`、`772-787`、`summary.py:61-87`

```python
for h, ls in sorted(by_hour.items(), reverse=True):
    s = ensure_hourly(date, h, ls)      # 每个小时一次 LLM
...
app.run(host=..., port=..., debug=False, use_reloader=False)   # 未指定 threaded=True
```

`ensure_hourly` 内部 `llm.chat` 会按 `backends` 顺序重试，单小时最坏 6 分钟；
一天 24 小时尚无缓存时，一次页面加载可能阻塞十几分钟。
`app.run` 未指定 `threaded=True`（Werkzeug 默认单线程），
页面 `/api/live` 的 10 秒轮询会全部排在该请求后面 → **整个看板卡死**。

**建议**：概要生成移到后台线程（与 `sync_loop` 同线程即可），`index()` 只读缓存；
加 `threaded=True`；`summary._cached` 的「查-生成-写」用按 key 的锁包住。

---

### B-P2-5　后端：`load_cached` 解析失败直接 `return`，放弃后续候选缓存

**位置**：`backend/pipeline.py:204-220`

```python
for f in candidates:
    if not f.exists(): continue
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return [...]
    except Exception:
        return None            # ← 应 continue，让根目录老缓存兜底
```

设备子目录缓存损坏（B-P1-4 的半截写）时立刻返回 `None`，
即使 `cache_dir/<clip_id>.json`（旧版平铺缓存）完好也不再使用 → 重新付费转写；
而且调用方无法区分「没有缓存」和「缓存坏了」，无法统计损坏率。

**建议**：`except` 里 `continue` 并计数；全部候选都失败才返回 `None`，
把损坏文件改名为 `.corrupt` 保留证据。

---

### B-P2-6　后端：`transcriber` 每轮同步都新建，百度/腾讯 token 缓存形同虚设

**位置**：`backend/server.py:333`、`asr.py:376-407`

```python
transcriber = asr_mod.build(CFG["asr"])   # 每 60 秒一次
```

`BaiduShortASR` 的 `access_token`（30 天有效）本应复用，但对象每轮重建 →
**每分钟向 `aip.baidubce.com/oauth/2.0/token` 取一次新 token**。
百度对 token 接口有频率限制，长期运行可能被限流，进而所有转写失败 →
又触发 B-P1-1 的重试风暴。

**建议**：`asr_mod.build` 改成进程级单例（配置指纹作 key），与 `LocalWhisper._cache` 同一模式。

---

### B-P2-7　后端：百度网盘/百度短语音会话未关 `trust_env`，环境代理会劫持请求

**位置**：`backend/baidu_pan.py:46`、`asr.py:376`、`383-396`

```python
self.sess = requests.Session()        # baidu_pan：trust_env 默认 True
```

`llm.py:177` 与 `asr.py:190` 都显式 `trust_env = False` 并注明
「本机 `HTTP_PROXY` 指向沙箱代理会把境外接口挡成 403」，
但百度网盘、百度短语音、腾讯 token 这几条链路仍读取 `HTTP_PROXY/HTTPS_PROXY`。

**后果**：同一环境下会出现「LLM 能用、网盘同步 502/超时」「百度 ASR 连接失败」，
且 `BaiduPan` 的请求可能把 `BDUSS` cookie 发给代理。**需在目标机器验证**。

**建议**：统一 `session.trust_env = False`，代理改为显式配置项。

---

### B-P2-8　后端：远端文件名/设备名未清洗就拼接本地路径

**位置**：`backend/server.py:306-313`、`pipeline.py:132-138,185,226`、`summary.py:52-58`

```python
pan.download(f"{remote_status}/{name}", str(STATUS_DIR / name))   # name 来自远端
target = cache_dir / device if device else cache_dir              # device 来自远端目录名
```

设备目录名会同时成为 `data/download/<dev>/`、`data/transcripts/<dev>/`、
`data/hourly/<dev>/` 的路径分量。若网盘上出现名为 `..`、`a/..` 或含 `\`
（Windows 分隔符）的目录，写盘会跑到 `data/` 之外——最坏情况覆盖 `backend/config.json`。

**建议**：加 `safe_component(name)`（拒绝 `/ \ : ..` 与保留名，长度上限），
在 `collect_pan` / 心跳下载 / `summary._path` 三处统一调用。

---

### B-P2-9　后端：错误文本未经脱敏就落盘并在页面渲染，可能泄露 `bdstoken`

**位置**：`backend/baidu_pan.py:88-96`、`server.py:377-381,717-718,768`

```python
raise BaiduPanError(f"list({remote_dir}) errno={j.get('errno')} {r.text[:200]}")
```

```python
(WORK / "last_sync.txt").write_text(f"... {r['error']}", ...)
last_sync = ls_file.read_text(...)     # 直接进页面模板
```

`requests` 的网络异常字符串通常包含**完整请求 URL**，而 `list_dir` 的 URL 带 `bdstoken=...`
→ 断网/超时时把 `bdstoken` 写进 `data/last_sync.txt` 并显示在网页上
（本机文件 + 任何能访问 `--host 0.0.0.0` 的人）。**需验证**具体异常类型是否携带 URL。

**建议**：落盘/渲染前统一脱敏（正则剔除 `bdstoken= / BDUSS= / STOKEN= / token= / access_token=`）。

---

### B-P2-10　后端：`doubao_ime` 依赖未声明且用固定临时文件

**位置**：`backend/doubao_ime.py:161-164`、`98`、`asr.py:915-917`、`requirements.txt`

```python
tmp = HERE / ".doubao_chunk.wav"
import soundfile as sf
```

`requirements.txt` 只列 Flask/requests/zhconv/websocket-client/av，
未包含 `soundfile`、`miniaudio`、`opuslib`、`pydantic`、`websockets`。
`asr.backend="doubao_ime"` 时 `import doubao_ime` 直接 `ModuleNotFoundError`，
而 `pipeline.main:568` 的 `asr_mod.build()` **不在任何 try 里** → 打印 traceback 退出。

`/.doubao_chunk.wav` 是仓库内固定文件名（当前目录里已存在 ~219 KB 残留），
两个进程并发跑批会互相覆盖 → 转写结果错乱；异常退出时永不清理。

**建议**：临时文件改 `tempfile.NamedTemporaryFile(delete=False)` + `try/finally`；
`build()` 里 `try/except ImportError` 转成明确提示。

---

### A-P2-8　「今日记录」页在主线程做 5 次目录遍历 + 上千次 `.meta` 读取 + 全天 txt 全文读取

**位置**：`SummaryActivity.kt:106`、`158`、`159`、`167`、`441-443`；
`TranscriptStore.kt:46-65`、`115-120`；`Spool.kt:254-269`

```kotlin
// :106  onCreate 与 onResume 各调一次
val merged = (store.availableDays() + store.remoteDays() + Spool(this).days())

// :159 → :441-443
val s = Spool(this).statsForDay(day)      // listFiles + 每个 .aac 读一遍 .meta
val parsed = store.parsedCount(day)       // listFiles
val lines = store.lineCount(day)          // → byDay(day)：列全目录 + 读当天所有 txt 全文

// :167 空态又扫一遍
val st = Spool(this).statsForDay(day)
```

**后果**：只要当天录音有几百段（项目自己记录过 11-13 单日 2400 个文件），
`onResume` 就会做 5 次目录遍历 + 数百到上千次 `File.inputStream().readLines()`
+ 一次全天 txt 全文读取 + 一次可达数 MB 的 JSON 解析。
表现是进「今日记录」卡 1–3 秒甚至 ANR；翻日期、点「加载更早」每次 `render()` 都重来一遍。

**值得注意**：`SummaryActivity.kt:145-148` 已经把 `store.byDay(day)` 放进了
`withContext(Dispatchers.IO)`，但随后又在主线程做了**更重**的磁盘操作——等于白改。
另外空态（`:167`）与统计（`:441`）对同一天 `statsForDay` 算了两次。

**建议**：把 `refreshDays()` 整块、`renderStats()` 里的三个统计、`remoteOf(day)`
全部搬进 `withContext(Dispatchers.IO)`；`lineCount` 改用 `dayCache` 里已有的内容而不是重新 `byDay`；
空态复用 `renderStats` 已经算出的 `SpoolStats`，删掉 `:167` 的第二次扫描。

---

### A-P2-9　`LiveText` 的 Cookie 失效提示把用户引向一个走不通的地方

**位置**：`LiveText.kt:236`；`DoubaoWebAsr.kt:62`；`AsrSettings.kt:283-310`（`DOUBAO_WEB -> emptyList()`）；
`SettingsActivity.kt:231-238`

```kotlin
// LiveText.kt:236
709599054 -> { cooldownUntil = ...; _status.value = "Cookie 失效，请到设置页重新抓取" }

// DoubaoWebAsr.kt:62  只用编译期内置值，不读运行时覆盖
val cookie = LocalConfig.DOUBAO_COOKIE

// AsrSettings.kt:308-309  设置页对豆包网页版没有任何可填字段
AsrEngine.DOUBAO_WEB -> emptyList()

// SettingsActivity.kt:235
lastResult = "「${engine.label}」的凭据是编译期内置的（local.properties），这里不需要填写。"
```

**后果**：Cookie 约 30 天过期（`DictationActivity.kt:190` 自己写了）。过期后 `LiveText`
提示「请到设置页重新抓取」，但设置页点「填写/修改凭据」只弹一行「编译期内置，这里不需要填写」。
**唯一能输入 Cookie 的地方是「实时听写」页的私有 prefs（`DictationActivity.kt:205-231`），
而那份 prefs 只有 `SamanthaAsr` 读**——批量转写 `DoubaoWebAsr` 与实时文字 `LiveText` 都不读。
于是不改 `local.properties` 重编就一直报鉴权失败，而提示把用户引向死路。

这与 A-P3-20（`DoubaoWebAsr` 直读 `LocalConfig`）是同一个根因，
`LocalConfig.kt:75-76` 的注释「设置页仍可运行时覆盖」并不成立。

**建议**：给 `AsrEngine.DOUBAO_WEB` 在 `credentialFields` 里加上
`doubao_cookie / doubao_device_id / doubao_web_id` 三个字段，
让 `DoubaoWebAsr`、`LiveText`、`SamanthaAsr` 统一走 `AsrSettings` 的 `pick()`；
`isConfigured(DOUBAO_WEB)` 同步改。**这是本次审查里「一处改动修三个问题」的最佳候选。**

---

### A-P2-10　「失败自动回落百度」不成立；回落成功后反而清掉失败引擎的抑制，形成交替撞墙

**位置**：`SettingsActivity.kt:70`；`AsrSettings.kt:152-166`、`195-200`；`LocalAsr.kt:49-50`

```kotlin
// SettingsActivity.kt:70  UI 文案
"默认豆包·网页版（流式，凭据已内置；失败自动回落百度）。…"

// AsrSettings.kt:155-159  只有命中这些关键词才降权
val fatal = listOf("欠费","Arrearage","401","403","4005","未配置","API Key","无效","Key","710022002")

// LocalAsr.kt:49  任何引擎成功都清掉全局失败标记
if (r.ok) AsrSettings.clearFailure(ctx) else AsrSettings.markFailed(ctx, engine, r.note)
```

**两个问题**：

1. **该降权的不降**：豆包最常见的失败「无响应（连接建立后没有任何返回）」
   （`DoubaoWebAsr.kt:259`）不含任何 fatal 关键词 → 不降权 →
   同一片反复重试同一引擎，与「失败自动回落百度」的承诺不符。
2. **降权了又被清掉**：豆包真被风控（710022002）而降权到百度后，
   百度**成功**时 `clearFailure` 清掉的是**全局**标记 → 下一片又先试豆包 → 失败 → 再降权……
   每条录音都白付一次 WS 握手 + 一次服务端错误响应。

**建议**：抑制状态按引擎分别存（`fail_<engine>_at` / `fail_<engine>_note`），
`clearFailure(ctx, engine)` 只清当前引擎；文案改成「凭据缺失时自动回落」避免过度承诺；
为「无响应 / 超时」这类可判定失败补上降权。

---

### A-P2-11　通知权限结果被丢弃，看门狗「已停止」提醒会无声失效

**位置**：`MainActivity.kt:34-35`、`108-114`；`RomHelper.kt:98-102`（全项目无调用者）；`Watchdog.kt:54-60`

```kotlin
// MainActivity.kt:35  结果直接丢弃
registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { }

// RomHelper.kt:98  定义了但没有任何地方使用
fun hasNotificationPermission(ctx: Context): Boolean { ... }

// Watchdog.kt:55-60  没权限就直接 return，用户毫无感知
if (... != PackageManager.PERMISSION_GRANTED) return
```

**后果**：用户在 Android 13+ 拒绝通知权限后，`Watchdog` 每 30 分钟检测到「服务已停止」
却什么都不做，首页也没有任何提示。**`Watchdog.kt:22-32` 的整段设计目的
（「被静默杀死时喊一声」）就此落空**，而用户以为「出问题会提醒我」。

**建议**：`permLauncher` 回调里判断通知权限，未授予时在首页归档卡上方加一行红字 +
「去开启通知」按钮（`Settings.ACTION_APP_NOTIFICATION_SETTINGS`）；
`WatchdogWorker` 在无权限时退化为 `Archive.markError("录音已停止，但通知权限未开启，无法提醒")`。

---

### A-P2-12　「打开自启动设置」的返回值被丢弃，全部 ROM 页不匹配时静默无反应

**位置**：`RomHelper.kt:43-63`；`SettingsActivity.kt:187-191`

```kotlin
setOnClickListener { RomHelper.openAutoStart(this@SettingsActivity) }   // 返回 false 也不提示
```

**后果**：ROM 组件名变更（新版本 HyperOS、ColorOS 换包名）时，`autoStartPages`
全部 `ActivityNotFoundException`，兜底的 `ACTION_APPLICATION_DETAILS_SETTINGS`
会把用户丢到「应用信息」页而非自启动页。`false` 被忽略 → 用户不知道操作没生效。
**这与 A-P1-22 是保活链上相邻的两个断点。**

**建议**：`if (!RomHelper.openAutoStart(this))` 时给 toast
「没找到本机自启动页，请手动在『手机管家 → 自启动』里放行」；
`autoStartPages` 建议按 `Build.BRAND` 只挑 2–3 个，而不是在未知 ROM 上连续抛 10 次异常。

---

### A-P2-13　网盘读取把所有失败压成 `null`，鉴权失效被提示成「网盘上没有」

**位置**：`BaiduPanReader.kt:44-76`（`58`、`63`、`75`）；`SummaryActivity.kt:390-399`

```kotlin
if (j.optInt("errno", -1) != 0) return@use null      // errno -6 = cookie 失效；被丢掉
...
}.getOrNull()                                         // 网络异常 → null
```

```kotlin
text.isNullOrBlank() -> Toast.makeText(..., "网盘上没有 $day · $dev 的结果，先在电脑上跑一次 pipeline --pan", ...)
```

**后果**：BDUSS 过期（最常见）、手机没网、`_摘要` 目录权限不对，
都会让用户看到「网盘上没有这一天的结果，去电脑上跑 pipeline」——**方向完全错了**，
用户会去电脑反复重跑 pipeline 而问题在手机上。

**建议**：`downloadText` 返回带错误码的结果类型，把 `errno`（-6 登录失效 / -9 不存在 / -7 文件名非法）
与网络异常分开；`SummaryActivity` 按类型给提示。

---

### A-P2-14　「已同步电脑结果」会在数据其实没显示时弹出

**位置**：`SummaryActivity.kt:406-411`；过滤逻辑 `118-122`

```kotlin
else -> {
    store.saveRemote(day, text); refreshDays(); render()
    Toast.makeText(this@SummaryActivity, "已同步电脑结果", ...).show()
}
// :118-122
val dev = obj.optString("device")
return if (dev == DeviceInfo.folder(this)) obj else null
```

**后果**：网盘上是 `<设备>/_摘要/<day>.json`，但文件里的 `device` 与本机
`DeviceInfo.folder()` 不一致（改过 `device_name.txt` 别名，或后端用了旧布局 `device=""`）
→ 下载成功、缓存写成功、toast 说「已同步」，但页面依旧空白。用户会反复点同步。
`device=""` 的老文件（`backend/publish.py:92` 允许）必然中招。

**建议**：`render()` 后判断 `remoteOf(day) == null`，为 null 时改提示「已下载，但它属于设备 X / 旧格式，未显示」；
或在保存前就校验。

---

### A-P2-15　`day` 只在创建时取一次时间，跨过 0 点后页面停在昨天

**位置**：`SummaryActivity.kt:40`、`125`

```kotlin
private var day: String = dayFmt.format(Date())        // 只在 Activity 创建时算一次
...
dateLabel.text = if (day == dayFmt.format(Date())) "今天 · $day" else day
```

**后果**：录音 App 是常驻、常回前台的场景。晚上打开页面停在 11-16，次日早上回来
（进程未被杀、Activity 未重建）：`day` 仍在 `days` 列表内，`if (day !in days)` 不会纠正 →
顶部只显示裸日期 `2026-11-16`，**首页「今日记录」进去看到的其实是昨天的数据**，
而当天新增的片段在默认视图里看不到。

**建议**：`onResume` 里记住 `lastToday`，若今天变了则把 `day` 归位到今天并清 `dayCache`；
或让 `day` 用 `null` 表示「跟随今天」。

---

### A-P2-16　自动同步对「从未成功过」完全无节流，每次 `onResume` 都打网络

**位置**：`SummaryActivity.kt:87-101`（`89`）

```kotlin
val age = System.currentTimeMillis() - store.remoteModified(day)   // 从未同步 → 0 → age 巨大
if (age < 10 * 60 * 1000L) return                                  // 对"从未成功"无效
```

**后果**：网盘凭据已配但后端还没跑过（或 BDUSS 失效、手机没网）时，
每次进出页面（含每次息屏回来）都触发一次 `downloadText`，内含 20 秒连接超时；
离线场景下页面反复卡在「正在加载…」并后台烧电，10 分钟节流形同虚设。

**建议**：记录「上次尝试时间 + 上次结果」（内存或 prefs），失败后同样尊重冷却；
失败时在概要区显示一行「自动同步失败，点『同步』重试」，不要全静默。

---

### A-P2-17　`TranscriptStore.idTime` 被主线程与 IO 线程共用

**位置**：`TranscriptStore.kt:28`、`127-130`；调用侧 `SummaryActivity.kt:146-148`（IO）与 `443`（主线程）

```kotlin
private val idTime = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US)   // 非线程安全
private fun parseStart(clipId: String): Long? = runCatching { idTime.parse(...)?.time }.getOrNull()
```

**后果**：`SummaryActivity` 只有一个 `store` 实例。上次 `render()` 在 `Dispatchers.IO` 里跑
`store.byDay(day)` 时，用户点 `‹`/`›` 触发 `renderStats() → lineCount() → byDay()` 在主线程执行，
两线程共用同一个 `SimpleDateFormat`。已知后果是返回**错误的时间戳**（片段归到别的日期）
或抛 `ArrayIndexOutOfBoundsException`。**复现概率需真机验证，共享本身是确定的。**

**建议**：换 `DateTimeFormatter.ofPattern(...)`（不可变、线程安全）；
`byDay`/`availableDays` 里两处每次新建的 `SimpleDateFormat` 一并换掉。

---

### A-P2-18　加载协程用可变 `day` 写缓存，切日期会闪烁并产生重复 IO

**位置**：`SummaryActivity.kt:135-153`（`145-151`）

```kotlin
lifecycleScope.launch {
    val items = withContext(Dispatchers.IO) { runCatching { store.byDay(day) }... }
    dayCache[day] = items      // 挂起返回后 day 可能已变
    render()
}
```

**后果**：加载 A 天期间切到 B 天 → `byDay(day)` 在协程开始时求值、`dayCache[day]` 在返回后求值，
两次读数可能不同 → 最坏情况把 A 的时间线缓存成 B 的；即使不错位，
也会出现「B 显示正在加载 → 协程回来再 render → 又 cache miss → 又显示正在加载」的抖动，
多天快速翻页时产生 N 个并发目录遍历。

**建议**：与 A-P2-1 同一修法——捕获 `target`，`render()` 入口判 `if (target != day) return`；
对同一 target 复用 in-flight `Job`（`HashMap<String, Job>`）。

---

## 四、P3 —— 代码质量与长期风险

| 编号 | 位置 | 问题 |
|---|---|---|
| A-P3-1 | `Upload.kt:98-232` | `BaiduPanSink`（开放平台 OAuth 版）是**死代码**：`Uploader.current` 从不返回它，且它仍用 0.5.x 的「整文件 MD5 单块上传」（`Upload.kt:118`），正是 CHANGELOG 说必须改掉的那个 bug。建议删除，避免后人误用。 |
| A-P3-2 | `TextMerge.kt:53` | `acc.contains(add)` 是 O(n·m) 的子串扫描，30 分钟全文里每段都做一次。 |
| A-P3-3 | `PanIndex.kt:22` | `PanDay.txts` 统计了但从未在任何界面展示。 |
| A-P3-4 | `CloudActivity.kt:99-101` | `padH` 计算后未使用（`row()` 里另算了一遍）。 |
| A-P3-5 | `Spool.kt:58,67-75` | `SimpleDateFormat` 非线程安全；目前只被录音线程与 `recoverOrphans` 调用（都在 IO 线程），风险低但应加 `@Synchronized` 或改 `DateTimeFormatter`。 |
| A-P3-6 | `Spool.kt:142` | `recoverOrphans` 对 `length() < 2048` 的孤儿**静默跳过**，既不删也不记账，磁盘上会长期残留不可见的碎片。 |
| A-P3-7 | `AacDecoder.kt:113-114` | `catch (_: Throwable)` 把 `OutOfMemoryError`、`SecurityException` 全吞成 `null`，无法区分可重试与永久失败（与 A-P1-16 同源）。 |
| A-P3-8 | `BaiduAsr.kt:98` | `client_secret` 放在 URL 查询串里（百度要求的取 token 方式），会进入 `Request.url`、代理/网关访问日志、`IOException` message。当前无日志拦截器，未落 Logcat，但属结构性暴露面。 |
| A-P3-9 | `AliyunAsr.kt:181` | `lower.length <= 5 && all { it.code < 128 }` 会把 `hello`、`ok` 这类真实英文内容判为噪声，整段写空标记。 |
| A-P3-10 | `GroqAsr.kt:42-56` | `cachedClient` / `cachedProxySpec` 是两个独立 `@Volatile` 字段，并发下可能返回配错代理的 client；被覆盖的旧 client 从不 `shutdown()`，连接池泄漏。 |
| A-P3-11 | `SamanthaAsr.kt:55-59` | 开了 `pingInterval(20s)`，与同一端点的 `DoubaoWebAsr.kt:52-53`「实测不能开 ping，40s 会被判死」直接矛盾。 |
| A-P3-12 | `SamanthaAsr.kt:151-161` | 旧连接的 `onClosed` 会把新连接标记为断开（无代次校验）。 |
| A-P3-13 | `SamanthaAsr.kt:222-231` | `stop()` 期间 `openSocket()` 已赋值新 `ws` → 一条带有效 Cookie 的连接泄漏。 |
| A-P3-14 | `DoubaoAsr.kt:191-208` | 每 200 ms 音频做一次独立 GZIP 流（9000 个 gzip 头），6 KB 级别压缩比几乎为零；音频包应走 `C_NONE`。 |
| A-P3-15 | `DoubaoAsr.kt:220-228` | `parse()` 读长度字段前边界检查不足（`frame.size < 8` 不够，`T_SERVER_ERROR` 时越界），把服务端错误帧误报成「解析失败」。 |
| A-P3-16 | `DoubaoAsr.kt:147-155,181-183` | 收到首个非空文本就 `cancel()`，可能把中间结果当终稿。 |
| A-P3-17 | `DoubaoWebAsr.kt:126-141` | 全文件 p95 定阈值：文件内音量起伏大时，小声段整段判「无人声」；<300 ms 的短应答（「嗯」「对」）被丢。 |
| A-P3-18 | `TencentAsr.kt:141-144` | `slice_type==2` 的片段用半角空格拼接，污染中文句级切分。 |
| A-P3-19 | `TencentAsr.kt:104-119` | 错误码到达后推流线程仍发到底，`InterruptedException` 被吞且不恢复中断标志。 |
| A-P3-20 | `DoubaoWebAsr.kt:62-64` | 直读 `LocalConfig`，与设置页/听写页的运行时覆盖脱钩：用户在听写页换了 Cookie，批量转写仍用编译期那条。`AsrSettings.kt:266,309` 也只看 `LocalConfig`。 |
| A-P3-21 | `DoubaoWebAsr.kt:33,44,46-48` | 注释/常量/UI 三方互相矛盾（「12–16 秒会被收尾」vs「实测没有 16 秒上限，连续识别过 101 秒」）；`BYTES_PER_SEC` 全文件未使用。 |
| B-P3-1 | `pipeline.py:160-166` | 旧布局设备过滤用了 `break` 而非 `continue`；当前等价，但 `legacy_days` 本就是列表，将来支持多日期会静默跳过。 |
| B-P3-2 | `pipeline.py:622-623` | 跨午夜片段（现在可达 30 分钟）统计归属错：句子按自身时间戳归日，片段按开始时间归日 → 「时间线有内容但片段数 0」。 |
| B-P3-3 | `pipeline.py:631-636` | Markdown 成稿非原子写；`Ctrl-C` 留下半截文件，下次 `db.import_disk` 因 mtime 更新反而**覆盖库里的完整成稿**。 |
| B-P3-4 | `pipeline.py:124-166` | 旧布局与新布局若同时存在同一份音频，会被下载并转写两次，计费两次。 |
| B-P3-5 | `pipeline.py:78` | `ID_RE.search` 用 `search` 而非 `fullmatch`，`xx20261106_130552_7643.aac` 也算合法；解析失败一律 `continue`，用户看到「缓存 300 个文件、看板只显示 280 条」而无从排查。 |
| B-P3-6 | `asr.py:96` 等 | `dropped` 列表在长驻进程里无限增长且不清空，日志里的「已过滤 N 条」是累积值。 |
| B-P3-7 | `db.py:96-105` | `connect()` 每次调用都 `executescript(SCHEMA)`（无谓 IO）。 |
| B-P3-8 | `db.py:300-310` | `daily_reports` 回填对 `device=''` 用 `daily_reports.device='' OR device=...` 口径，会把所有设备的片段数算进「旧数据」日报。 |
| B-P3-9 | `doubao_asr.py:100-109` | 未 `resampler.resample(None)` 冲刷尾部，丢最后几毫秒；未收到 final 帧时把 interim 文本当终稿写入缓存。 |
| B-P3-10 | `vendor/doubaoime_asr/asr.py:144-166` | 10 秒收包超时静默截断，把半句文本当完整结果返回。 |
| B-P3-11 | `server.py:687,747` | `?date=` 查询参数未校验格式，`?date=../../..` 会进 `DL_DIR / date`；目前因「无句子即返回」而偶然被挡住，属未设计防御。 |
| B-P3-12 | `baidu_pan.py:105-110` | `exists()` 把 `BaiduPanError` 全部吞成 `False`，cookie 过期被误判成「目录不存在」，进而在每次回写时重建目录并失败。 |
| B-P3-13 | `baidu_pan.py:68` | `max_items=50_000` 是静默硬上限，超出后末尾文件凭空消失且无告警。 |
| B-P3-14 | `baidu_pan.py:329` | `os.remove(tmp)` 在 `except OSError` 之外，文件被占用时会抛 `PermissionError` 覆盖掉原本更有意义的错误。 |
| B-P3-15 | `llm.py:113,129` | 某路 LLM 后端漏填 `api_key` 时会**静默复用 `asr.api_key`（DashScope key）** 并发给该后端 base_url；配错指向 `api.deepseek.com` 时阿里密钥就给了第三方。 |
| B-P3-16 | `llm.py:56` | `llm`/`summary`/`db` 只认 `backend/config.json`，`pipeline.py --config <其它路径>` 对它们无效。 |
| B-P3-17 | `llm.py:51,155,237-259` | `_LAST_ERROR` 是进程级全局，后台线程失败会污染页面报错（`server.py:722`）。 |
| B-P3-18 | `summary.py:97` | 日摘要缓存路径含 `day` 但未校验，靠「无句子提前返回」挡住路径穿越，属偶然防御。 |
| B-P3-19 | `server.py:206-217` | `/api/live` 每 10 秒对当天每段音频重新 `av.open` 取时长；`data/download/` 无保留策略时单日上千片会让每次轮询耗时数秒。 |
| B-P3-20 | `server.py:293-297` | `sync_once()` 无参默认仍是 `recent_dates(1)`，任何其它调用方拿到的还是「只有今天」。 |
| A-P3-22 | `SummaryActivity.kt:247-267` | `addTimelineRow` 是**死代码**（已被 `:222-237` 的 Spannable 渲染取代），`Typeface` 仅被它使用；`:197-198` 的 `pad` 算了也没用。 |
| A-P3-23 | `SummaryActivity.kt:502-507` | 不足 60 秒显示「0 分」（`55 秒 → "0 分"`），用户会怀疑没录上。 |
| A-P3-24 | `SettingsActivity.kt:299` | 「用最近一段录音测试」实际测的是**最老**一段：`Spool.recent(1)` 内部 `sortedBy { startedAt }` 是升序，`firstOrNull()` 取到最早那条。换引擎后测的是历史坏片，结论具误导性。应改 `lastOrNull()`。 |
| A-P3-25 | `DictationActivity.kt:204-232` | 第一次听写就把**内置 Cookie 存成运行时覆盖值**。之后重编换上新 Cookie，`ifBlank` 不再生效 → 一直用旧的过期值，而 UI 仍显示「凭据：已内置」。 |
| A-P3-26 | `DictationActivity.kt:287-297` | 「另存」在主线程 `mkdirs + writeText`，无 try/catch：磁盘满或不可写时直接崩，且「已保存」提示根本没机会弹。文件名精确到秒，同秒两次会覆盖。 |
| A-P3-27 | `PhoneSummary.kt:102` | 非 2xx 全部静默 `null`：402 欠费、401 Key 失效、429 限流在 UI 上都是「概要没生成出来，点这里重试」，用户不知道该去充钱。 |
| A-P3-28 | `PhoneSummary.kt:55` | `joined.take(20_000)` 按 UTF-16 截断，可能切断 emoji 代理对，也可能把最后一句从中间切断，模型据此输出残缺纪要。应按码点或按行截断。 |
| A-P3-29 | `PhoneSummary.kt:115-116` | `hhmm()` 每行新建一个 `SimpleDateFormat`；一天 2400 行就是 2400 个对象。改 `DateTimeFormatter` 单例。 |
| A-P3-30 | `app/build.gradle.kts:32-35` | `secret()` 只转义 `\\` 和 `"`，**不转义换行/制表符**。从浏览器复制的 Cookie（2151 字符）里若含换行，生成的 `buildConfigField` 是非法 Kotlin 字面量 → `generateDebugBuildConfig` 直接失败，报错位置在生成文件里，极难定位。 |
| A-P3-31 | `app/build.gradle.kts:74-79` | `release` 无 `signingConfig`（`assembleRelease` 只出 unsigned）、`isMinifyEnabled=false`、`proguard-rules.pro` 完全空转。实际分发的 7 个包全是 debug（`debuggable=true`）。 |
| A-P3-32 | `gradle.properties:7` | `android.overridePathCheck=true` 掩盖了中文路径这个雷；一旦换机器/CI 或 AGP 升级移除该属性，`AAPT2` 阶段会报奇怪错误。且项目无 gradle wrapper，构建依赖本机 Gradle 版本。 |
| B-P3-21 | `server.py:699-720` | `by_hour` 用 `Line.ts.hour` 分组，跨午夜片段被拆到两天；与时区处理无关（全部用本地 `datetime.now()`），但和后端 P3-2 的归日口径不一致。 |
| B-P3-22 | `publish.py:35-39` | `_digest()` 排除 `generated_at` 但**包含 `timeline` 顺序**；`lines.sort()` 稳定但若两个片段时间戳完全相同，顺序依赖文件遍历顺序 → 内容未变也会算出不同指纹，重复上传。 |
| B-P3-23 | `db.py:33-34` | `REPORT_RE` 用 `(.+)` 匹配设备名，设备名含 `.md` 或 `.json` 时会切错分组。 |

---

## 五、文档与实现不一致（会直接误导修改者）

| # | 文档位置 | 文档说 | 代码实际 |
|---|---|---|---|
| D-1 | `README.md:7` | badge 写 `version-0.6.0` | `VERSION` = `0.6.1`、`build.gradle.kts:46` = `0.6.1` |
| D-2 | `README.md:63,80,81` | 「录音按 30 分钟一段、96kbps」 | 与代码一致，但**没有一处提示各 ASR 引擎跟不上这个时长**（见 A-P1-1） |
| D-3 | `README.md:91` | 「本机转写可选、默认关闭」 | 代码一致（`AsrSettings.kt:115` 默认 false）；但 `AsrSettings.kt:76` 的 `DEFAULT = DOUBAO_WEB` 与「默认关闭」并存，容易让读者以为豆包在跑 |
| D-4 | `backend/asr.py:269-271` | 「单片上限压到 2 分钟，所以不需要切片」 | `Capture.kt:57` 是 **30 分钟** |
| D-5 | `backend/README.md:108` | 「手机端单片上限 2 分钟」 | 同上 |
| D-6 | `backend/README.md:28` | DashScope「约 2 分钟」 | App 侧 `AliyunAsr` 无任何时长/大小检查 |
| D-7 | `docs/CODE_REVIEW.md:177-191`（P1-8） | 已提出「声称切片实际整段发送」 | 该问题**未修**，且因 30 分钟上限而放大 |
| D-8 | `docs/CODE_REVIEW.md:203`（P2-2） | 已提出「概要保存到错误日期」 | **未修**（A-P2-1） |
| D-9 | `docs/CODE_REVIEW.md:233`（六-7） | 仓库没有 `gradlew`/`gradlew.bat` | **仍未提供**，干净环境不能直接 `./gradlew assembleDebug` |
| D-10 | `app/build.gradle.kts:23-25` | 注释承认「凭据会打进 APK」 | 现状如此，且 `BuildConfig` 里同时有 BDUSS、各云厂商 SecretKey、DeepSeek Key、豆包 Cookie |
| D-11 | `LocalConfig.kt:75-76` | 「设置页仍可运行时覆盖」豆包凭据 | `AsrSettings.credentialFields(DOUBAO_WEB)` 返回 `emptyList()`，无法覆盖（A-P2-9 / A-P3-20） |
| D-12 | `CHANGELOG.md:29-32` | 0.6.1「按目录 `server_mtime` 做增量缓存，实测 25 秒内完成」 | 代码一致，但未提及 A-P2-7（旧目录重复计入会把「段数」算错） |

---

## 六、建议修复顺序

**第 1 批：止血（改的是「钱」和「数据」）**

1. A-P0-1 / A-P0-2 —— 把「超时」和「服务端错误」从「静音」里拆出来。**改 4 行，收益最大。**
2. B-P1-1 —— 失败片段加 `_failed/` 记账与退避。不做这个，下面所有失败都会被放大 1440 倍/天。
3. A-P1-1 —— 单片时长与引擎上限二选一对齐（建议先改回 2–3 分钟，成本最低）。
4. A-P1-2 / A-P1-3 / A-P1-6 / B-P1-3 —— 把「部分成功当成功」「切不出段当整段」「整片幻觉词」三处判据收紧。

**第 2 批：防丢数据**

5. A-P1-17（renameTo）、A-P1-18（ensuredDirs）、A-P1-19（recovered 无 sidecar）
6. B-P1-4（缓存原子写）、B-P1-5（durations 锁）、B-P1-2（先删后传）
7. B-P1-6（clips 复合主键，越晚越难迁）

**第 3 批：明显错误但影响面小**

8. A-P2-1 / A-P2-5 / A-P2-18 / A-P2-15 —— 全部是「用可变 `day` 或在 await 之后读 `day`」，
   可以一次性统一改法：进协程先 `val target = day`，之后全程用 `target`。
9. A-P1-11/12/15（去重三处参数）、A-P1-16（文案前缀）
10. B-P2-1/2/3（summary 双轨 + 串台 + 重复计费，一起改最省时间）
11. A-P1-9/10（阿里/Groq 的大小闸门）、A-P1-5（PCM 复制）

**第 4 批：保活链完整性（这条链现在有三个断点）**

12. A-P1-22（缺电池优化权限）→ A-P2-12（自启动跳转无反馈）→ A-P2-11（通知权限被丢弃）
    —— 三个断点串起来就是「录音被杀 → 没人知道 → 不恢复」的完整事故路径，
    与 `Watchdog.kt` 的设计目的完全相反，建议一起修。

**第 5 批：可观测性与清理**

13. A-P2-8（今日记录主线程扫盘）、A-P2-13（网盘失败提示误导）、A-P2-14（假成功 toast）
14. B-P2-4（LLM 移出请求线程）、B-P2-6（transcriber 单例）
15. A-P1-21（LiveText 三线程）、A-P1-23（CancellationException）、A-P2-17（SimpleDateFormat）
16. A-P3-1（删死代码 BaiduPanSink）、A-P3-24（测试取最老片段）、其余 P3
17. D-1、D-4、D-5、D-9 —— 文档与构建收尾

**关于「安全」单列一条**：A-P3-31 + D-10 —— 7 个 debug APK 散落在桌面目录，
每个都可用 `apktool d` 直接读出 BDUSS、各云厂商 SecretKey、DeepSeek Key
和 2151 字符的豆包登录态 Cookie。**这些 APK 不应继续留存或分发**；
在改成运行时输入之前，建议至少先把旧 APK 移出可共享位置。

---

## 七、本次验证方式与未覆盖范围

**做了什么**

- 逐行静态阅读 App 端 38 个 Kotlin 文件、`AndroidManifest.xml`、`build.gradle.kts`、`settings.gradle.kts`
- 逐行静态阅读后端 12 个核心脚本（`pipeline/server/asr/baidu_pan/llm/summary/db/publish/textclean/doubao_asr/doubao_ime` + vendor）
- 三方交叉核对：`Capture.kt` 的采集参数 ↔ 7 个引擎的时长假设 ↔ 后端 4 条 ASR 的路由
- 核对 `docs/CODE_REVIEW.md`（2026-11-06）列出的 8 条 P1 + 5 条 P2 在新代码中的状态
- 核对了火山二进制帧头、腾讯签名算法这两处最容易写错的地方——**逐项无误**，问题在时序与收尾判定

**没有做什么（因此以下结论都需真机复核）**

- 未运行 App，未在真机上验证 30 分钟片段的实际失败形态
- 未调用任何云端接口（百度/腾讯/阿里/豆包/Groq），未消耗额度
- 未启动 `server.py`，未验证 Flask 单线程下的实际卡顿时长
- 未修改、未删除任何项目文件
- 「需验证」标记的条目依赖服务端回包节奏、机型 heap 限额、MediaCodec 输出采样率

**建议补的验证**

1. 用一段**故意损坏**的 AAC + 一段 **40 分钟**音频各跑一轮，观察 3 分钟内是否出现重复 ASR 请求（验证 A-P0-1/A-P0-2/B-P1-1/A-P1-1）
2. 两台设备各放 1 个片段，打开看板并触发回写，检查 `data/publish/<day>_<dev>.json` 的 `hours` 是否含另一台设备的内容（验证 B-P2-2）
3. 在 `HTTP_PROXY` 指向无效代理的环境下分别跑 `python llm.py`、`python asr.py --backend=baidu`、一次网盘同步，确认三者行为是否一致（验证 B-P2-7）
4. 从仓库根目录执行一次 `python backend/pipeline.py --from-cache`，检查 `backend/data/hourly` 是否被读到（验证 B-P2-1）
5. 强杀一次正在写大缓存的看板进程，重启后核对 `data/transcripts` 是否出现无法解析的文件（验证 B-P1-4/B-P2-5）
6. 手动在 `pending/` 造一个 `renameTo` 失败场景（目标目录只读），确认是否无限重复上传（验证 A-P1-17）

---

*本文档由静态审查生成，仅记录问题，未修改任何业务代码。*
