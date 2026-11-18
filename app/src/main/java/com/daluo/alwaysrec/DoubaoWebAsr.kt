package com.daluo.alwaysrec

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.Buffer
import okio.ByteString
import org.json.JSONObject
import java.io.File
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock
import kotlin.math.max
import kotlin.math.min

/**
 * 豆包 · 网页版（samantha）—— 落盘批量转写用的引擎实现。
 *
 * 与 [DictationActivity] 的实时听写共用同一条链路，区别是这里吃**已落盘的 aac**：
 *   解码 → 按静音切段（≤13 秒）→ 逐段建 WS 推 PCM → 聚合文本
 *
 * 已知限制（详见 REA2026.10.14/双方案互评.md §3）：
 *  - 单会话约 12–16 秒会被服务端收尾，因此必须切段；
 *  - 有软限流（671000003），失败时退避重试，仍失败则交给上层回落百度；
 *  - 只适合自己用（Cookie 鉴权、协议非官方）。
 */
object DoubaoWebAsr {

    private const val WS_BASE = "wss://ws-samantha.doubao.com/samantha/audio/asr"
    private const val ORIGIN = "https://www.doubao.com"
    private const val UA =
        "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) " +
            "Chrome/154.0.0.0 Mobile Safari/537.36"
    private const val BYTES_PER_SEC = 32000          // 16k * 2 字节
    private const val FRAME = 8192                   // 256ms 一片
    // 实测（2026-11-13）：服务端没有 16 秒上限，单会话连续识别过 101 秒；
    // 也不做 VAD 端点（中间插 2 秒纯静音照样继续）。13 秒是保守值，
    // 配合 4 倍加速推送，整段挂钟 < 4 秒，留足服务端 ~1.5 倍实时的处理时间。
    private const val MAX_CHUNK_SEC = 13
    private const val PACE_MS = 60L                  // 每片间隔 ≈ 4 倍实时

    // 不要开 pingInterval：服务端不回 pong，开了反而会在 pingInterval 到期时
    // 被 OkHttp 判死（实测 20s 发 ping、40s 断连）。单会话只活几秒，保活无意义。
    private val client = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    private val gate = ReentrantLock()               // 串行化，避免自己把自己限流

    suspend fun transcribe(ctx: Context, audio: File): BaiduAsr.AsrResult = withContext(Dispatchers.IO) {
        val cookie = LocalConfig.DOUBAO_COOKIE
        val did = LocalConfig.DOUBAO_DEVICE_ID
        val wid = LocalConfig.DOUBAO_WEB_ID
        if (cookie.isBlank() || did.isBlank() || wid.isBlank()) {
            return@withContext BaiduAsr.AsrResult(false, null, "豆包网页版未配置 Cookie，请到设置页填写")
        }

        val pcm = AacDecoder.decodeToPcm(audio)
            ?: return@withContext BaiduAsr.AsrResult(false, null, "解码失败：AAC")
        if (pcm.isEmpty()) return@withContext BaiduAsr.AsrResult(true, "", "空音频")

        val chunks = split(pcm)
        val sb = StringBuilder()
        var lastErr = ""

        for (ch in chunks) {
            var text: String? = null
            var err: String? = null
            var attempt = 0
            while (attempt < 3) {
                val r = runChunk(ch, cookie, did, wid)
                text = r.first
                err = r.second
                if (err == null) break
                if (!isRetryable(err)) break
                attempt++
                if (attempt < 3) delay(4000L * attempt)
            }
            if (err != null) lastErr = describeErr(err)
            if (!text.isNullOrBlank()) TextMerge.appendDedup(sb, text)
            // 风控封禁是账号级、与音频无关：剩下的片段再撞也是同一个结果，
            // 直接跳出，让上层尽快把引擎降权到百度（AsrSettings.markFailed）。
            if (err != null && isFatal(err)) break
        }

        val out = sb.toString().trim()
        if (out.isEmpty() && lastErr.isNotEmpty()) {
            BaiduAsr.AsrResult(false, null, "豆包网页版：$lastErr")
        } else {
            BaiduAsr.AsrResult(true, out, "豆包网页版 ${chunks.size} 段")
        }
    }

    // ------------------------------------------------------------------ 切段

    /** 按 100ms 帧能量找语音段，长段在能量最低处切到 ≤13 秒。 */
    private fun split(pcm: ByteArray): List<ByteArray> {
        val samples = pcm.size / 2
        val frameSamples = 1600                       // 100ms
        val frames = samples / frameSamples
        if (frames <= 0) return listOf(pcm)

        val db = FloatArray(frames)
        for (i in 0 until frames) {
            var sum = 0.0
            val base = i * frameSamples * 2
            for (j in 0 until frameSamples) {
                val idx = base + j * 2
                val v = ((pcm[idx + 1].toInt() shl 8) or (pcm[idx].toInt() and 0xFF)).toShort().toInt()
                sum += (v.toDouble() / 32768.0) * (v.toDouble() / 32768.0)
            }
            val rms = kotlin.math.sqrt(sum / frameSamples)
            db[i] = (20.0 * kotlin.math.log10(max(rms, 1e-9))).toFloat()
        }
        val sorted = db.sortedArray()
        val p95 = sorted[(sorted.size * 0.95).toInt().coerceAtMost(sorted.size - 1)]
        val thr = max(-52f, p95 - 22f)

        val segs = ArrayList<IntArray>()
        var start = -1
        for (i in 0 until frames) {
            val speech = db[i] > thr
            if (speech && start < 0) start = i
            if (!speech && start >= 0) {
                if (i - start >= 3) segs.add(intArrayOf(start, i))
                start = -1
            }
        }
        if (start >= 0) segs.add(intArrayOf(start, frames))
        if (segs.isEmpty()) return listOf(pcm)

        val maxF = MAX_CHUNK_SEC * 10                  // 100ms 帧数
        val minF = 50
        val pad = 2                                    // 前后各 200ms
        val out = ArrayList<IntArray>()
        for (s0 in segs) {
            var s = max(0, s0[0] - pad)
            val e = min(frames, s0[1] + pad)
            while (e - s > maxF) {
                val lo = s + minF
                val hi = min(e - 2, s + maxF)
                var cut = hi
                if (hi > lo) {
                    var best = Float.MAX_VALUE
                    for (k in lo until hi) if (db[k] < best) { best = db[k]; cut = k }
                }
                out.add(intArrayOf(s, cut))
                s = cut
            }
            if (e > s) out.add(intArrayOf(s, e))
        }
        return out.map { (a, b) ->
            val from = a * frameSamples * 2
            val to = min(pcm.size, b * frameSamples * 2)
            pcm.copyOfRange(from, to)
        }
    }

    // ------------------------------------------------------------------ 单段识别

    private fun bs(data: ByteArray): ByteString = Buffer().apply { write(data) }.readByteString()

    private fun runChunk(
        pcm: ByteArray, cookie: String, did: String, wid: String,
    ): Pair<String?, String?> {
        gate.withLock {
            val latch = CountDownLatch(1)
            val textRef = AtomicReference("")
            val errRef = AtomicReference<String?>(null)
            val lastMsgAt = AtomicReference(0L)
            val sendDoneAt = AtomicReference(0L)
            val gotAny = AtomicBoolean(false)
            val url = buildUrl(did, wid)
            val req = Request.Builder()
                .url(url)
                .header("Cookie", cookie)
                .header("Origin", ORIGIN)
                .header("User-Agent", UA)
                .build()

            val ws = client.newWebSocket(req, object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: Response) {
                    Thread {
                        try {
                            var i = 0
                            while (i < pcm.size) {
                                val n = min(FRAME, pcm.size - i)
                                webSocket.send(bs(pcm.copyOfRange(i, i + n)))
                                i += n
                                Thread.sleep(PACE_MS)
                            }
                            sendDoneAt.set(System.currentTimeMillis())
                        } catch (e: Exception) {
                            errRef.set("发送失败：${e.message}")
                            latch.countDown()
                        }
                    }.start()
                }

                override fun onMessage(webSocket: WebSocket, text: String) {
                    lastMsgAt.set(System.currentTimeMillis())
                    gotAny.set(true)
                    try {
                        val j = JSONObject(text)
                        val code = j.optInt("code", 0)
                        if (code != 0) {
                            errRef.set("$code:${j.optString("message")}")
                            latch.countDown()
                            return
                        }
                        if (j.optString("event") == "result") {
                            val t = j.optJSONObject("result")?.optString("Text", "") ?: ""
                            if (t.isNotEmpty()) textRef.set(t)
                        }
                    } catch (_: Exception) {
                    }
                }

                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    errRef.set("连接失败：${t.message ?: t.javaClass.simpleName}")
                    latch.countDown()
                }

                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                    latch.countDown()
                }
            })

            // 看门狗：发送完成后再静默 2.5 秒就收工（服务端有积压，不能发完立刻断）
            val watchdog = Thread {
                val hardDeadline = System.currentTimeMillis() + 25000
                while (System.currentTimeMillis() < hardDeadline) {
                    Thread.sleep(200)
                    val done = sendDoneAt.get()
                    if (done == 0L) continue
                    val last = maxOf(done, lastMsgAt.get())
                    if (System.currentTimeMillis() - last > 2500) break
                }
                latch.countDown()
            }
            watchdog.start()

            latch.await(30, TimeUnit.SECONDS)
            try { ws.close(1000, "done") } catch (_: Exception) {}
            // 一个消息都没收到 = 连接没真正工作，必须报错让 Worker 重试；
            // 否则会被当成「这段没人说话」写进空转写，内容永久丢失。
            if (errRef.get() == null && !gotAny.get()) {
                errRef.set("无响应（连接建立后没有任何返回）")
            }
            return textRef.get() to errRef.get()
        }
    }

    /**
     * 服务端错误能否靠退避重试解决。
     *
     * 只有 671000003（软限流，等一会儿会好）值得重试；其余都是确定性错误，重试只会再错一次。
     * 特别是 710020702（协议错误：发了非法事件），实测重试必错，还会白白多占一次限流额度。
     */
    private fun isRetryable(err: String): Boolean =
        err.contains("671000003") || err.contains("rate limited")

    /**
     * 账号级封禁：重试、换片段、换时段都没用，只能停手。
     * 710022002 的 message 就是 "block"（2026-11-15 实测：握手成功即回，收不到任何音频）。
     */
    private fun isFatal(err: String): Boolean =
        err.contains("710022002") || err.contains("block")

    /** 把错误码翻译成人话，保留原始码方便排查。 */
    private fun describeErr(err: String): String = when {
        err.contains("671000003") -> "限流（$err）"
        err.contains("709599054") -> "鉴权失效，Cookie 需重新抓取（$err）"
        err.contains("710020702") -> "协议错误，请求不被接受（$err）"
        err.contains("710022002") -> "风控封禁（$err），请改用百度引擎"
        else -> err
    }

    private fun buildUrl(did: String, wid: String): String {
        val q = linkedMapOf(
            "version_code" to "20800",
            "language" to "zh",
            "device_platform" to "web",
            "doubao_device_platform" to "web",
            "aid" to "497858",
            "real_aid" to "497858",
            "pkg_type" to "release_version",
            "pc_version" to "3.45.5",
            "doubao_pc_version" to "3.45.5",
            "device_id" to did,
            "web_id" to wid,
            "tea_uuid" to wid,
            "web_tab_id" to UUID.randomUUID().toString(),
            "region" to "CN",
            "sys_region" to "CN",
            "samantha_web" to "1",
            "web_platform" to "browser",
            "use-olympus-account" to "1",
            "format" to "pcm",
        )
        val qs = q.entries.joinToString("&") {
            "${it.key}=${java.net.URLEncoder.encode(it.value, "UTF-8")}"
        }
        return "$WS_BASE?$qs"
    }
}
