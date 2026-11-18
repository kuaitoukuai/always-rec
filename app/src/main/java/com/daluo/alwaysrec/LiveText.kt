package com.daluo.alwaysrec

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.Buffer
import okio.ByteString
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.TimeUnit
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/**
 * 主界面的「实时文字」。
 *
 * 设计要点：
 *  1. **只在检测到人声时才开 WS**。全天录音会跑 8 小时，一直推流既没意义又会被限流；
 *     这里用 100ms 帧能量做简易 VAD，说话了才连，静音 1.5 秒就收尾。
 *  2. 单会话 25 秒轮换（实测服务端没有 16 秒上限，见 2026-11-13 实验），
 *     轮换时按「最长公共前后缀」去重（[TextMerge]）。
 *  3. 触到软限流（671000003）就冷却 90 秒，并在 UI 上说明，不静默失败。
 *
 * 它只是「预览」：真正的落盘文本仍由 [TranscribeWorker] 逐片写进 transcripts。
 */
object LiveText {

    private const val WS_BASE = "wss://ws-samantha.doubao.com/samantha/audio/asr"
    private const val ORIGIN = "https://www.doubao.com"
    private const val UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 " +
        "(KHTML, like Gecko) Chrome/154.0.0.0 Mobile Safari/537.36"
    private const val FRAME = 8192                 // 256ms
    private const val BYTES_PER_SEC = 32000
    // 轮换阈值。实测服务端没有 16 秒上限（单会话连续识别过 101 秒），也不做 VAD 端点，
    // 所以 13 秒纯属保守。改 25 秒：建连次数直接减半，限流压力跟着减半；
    // 又远小于 40 秒那个「客户端心跳自杀点」（pingInterval 已删，这里只是留余量）。
    private const val ROTATE_BYTES = 25 * BYTES_PER_SEC
    private const val SILENCE_MS = 1500L
    private const val SPEECH_DB = -46f
    private const val MAX_CHARS = 1200

    private val _text = MutableStateFlow("")
    val text: StateFlow<String> = _text.asStateFlow()

    private val _status = MutableStateFlow("待命")
    val status: StateFlow<String> = _status.asStateFlow()

    // 不要开 pingInterval：samantha 服务端收 ping 但不回 pong，OkHttp 会在一个
    // pingInterval 后以「sent ping but didn't receive pong」主动断开（实测 20s 发
    // ping、40s 判死，与音频内容无关）。本会话最长 13 秒，保活没有意义；
    // 真死了由 ROTATE_BYTES 轮换 + 静音 1500ms 收尾兜住。
    private val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    @Volatile private var enabled = false
    /** 只在主界面可见时才推流：没人看的时候没必要消耗会话额度。 */
    @Volatile private var foreground = false
    @Volatile private var ready = false
    @Volatile private var cooldownUntil = 0L
    @Volatile private var sessionOpen = false
    @Volatile private var lastVoiceAt = 0L
    @Volatile private var sentInSession = 0

    // 节流：连续说话会不停建连，容易被判成滥用；两段之间至少隔 700ms，每分钟最多 20 段
    private const val MIN_GAP_MS = 700L
    private const val MAX_PER_MIN = 20
    @Volatile private var lastSessionEndAt = 0L
    @Volatile private var windowStart = 0L
    @Volatile private var windowCount = 0

    private var ws: WebSocket? = null
    private val frame = ByteArray(FRAME)
    private var fill = 0
    private val committed = StringBuilder()
    @Volatile private var partial = ""
    /** 建连前的语音先存着：WS 握手要几百毫秒，不补发就会丢掉开头。 */
    private val preroll = ArrayDeque<ByteArray>()

    fun setForeground(f: Boolean) {
        foreground = f
        if (!f && sessionOpen) {
            commit()
            closeSocket()
            sessionOpen = false
            _status.value = "后台已暂停实时文字"
        }
    }

    fun start() {
        if (enabled) return
        enabled = true
        fill = 0
        partial = ""
        _status.value = "等待人声…"
    }

    fun stop() {
        enabled = false
        commit()
        closeSocket()
        _status.value = "已停止"
    }

    fun clear() {
        committed.setLength(0)
        partial = ""
        _text.value = ""
    }

    /** 由 [RecorderService] 的采集循环调用（录音线程）。 */
    fun onPcm(buf: ByteArray, n: Int) {
        if (!enabled || !foreground || n <= 0) return
        var off = 0
        while (off < n) {
            val take = min(FRAME - fill, n - off)
            System.arraycopy(buf, off, frame, fill, take)
            fill += take
            off += take
            if (fill == FRAME) {
                onFrame(frame)
                fill = 0
            }
        }
    }

    private fun onFrame(f: ByteArray) {
        val now = System.currentTimeMillis()
        if (now < cooldownUntil) return

        val db = rmsDb(f)
        if (db > SPEECH_DB) {
            lastVoiceAt = now
            // 会话标记还在但连接已经没了（限流/断开）→ 重新建连，否则会永久停摆
            if (!sessionOpen || ws == null) {
                sessionOpen = false
                openSession()
            }
            if (ready) {
                ws?.send(bs(f))
                sentInSession += f.size
                if (sentInSession >= ROTATE_BYTES) rotate()
            } else {
                // 还没连上：留着，onOpen 时补发
                preroll.addLast(f.copyOf())
                while (preroll.size > 8) preroll.removeFirst()
            }
        } else if (sessionOpen && now - lastVoiceAt > SILENCE_MS) {
            commit()
            closeSocket()
            sessionOpen = false
            _status.value = "听到一段，继续…"
        }
    }

    private fun rmsDb(f: ByteArray): Float {
        var sum = 0.0
        var i = 0
        while (i + 1 < f.size) {
            val v = ((f[i + 1].toInt() shl 8) or (f[i].toInt() and 0xFF)).toShort().toInt()
            val x = v / 32768.0
            sum += x * x
            i += 2
        }
        val rms = sqrt(sum / (f.size / 2).coerceAtLeast(1))
        return (20.0 * kotlin.math.log10(max(rms, 1e-9))).toFloat()
    }

    private fun openSession(force: Boolean = false) {
        if (ws != null) return
        val nowMs = System.currentTimeMillis()
        if (!force) {
            if (nowMs - lastSessionEndAt < MIN_GAP_MS) return
            if (nowMs - windowStart > 60_000L) {
                windowStart = nowMs
                windowCount = 0
            }
            if (windowCount >= MAX_PER_MIN) {
                _status.value = "说话太密，实时文字稍后继续"
                return
            }
        }
        windowCount++
        preroll.clear()
        val cookie = LocalConfig.DOUBAO_COOKIE
        if (cookie.isBlank() || LocalConfig.DOUBAO_DEVICE_ID.isBlank()) {
            _status.value = "未配置豆包凭据"
            cooldownUntil = System.currentTimeMillis() + 600_000
            return
        }
        sessionOpen = true
        sentInSession = 0
        ready = false
        _status.value = "连接中…"

        val req = Request.Builder()
            .url(buildUrl(LocalConfig.DOUBAO_DEVICE_ID, LocalConfig.DOUBAO_WEB_ID))
            .header("Cookie", cookie)
            .header("Origin", ORIGIN)
            .header("User-Agent", UA)
            .build()

        ws = client.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                // 先补 200ms 静音，让服务端 VAD 有个起点
                webSocket.send(bs(ByteArray(6400)))
                while (preroll.isNotEmpty()) {
                    val f = preroll.removeFirst()
                    webSocket.send(bs(f))
                    sentInSession += f.size
                }
                ready = true
                _status.value = "实时识别中"
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                try {
                    val j = JSONObject(text)
                    val code = j.optInt("code", 0)
                    if (code != 0) {
                        when (code) {
                            671000003 -> {
                                cooldownUntil = System.currentTimeMillis() + 90_000
                                _status.value = "限流，暂停 90 秒"
                            }
                            709599054 -> {
                                // 鉴权失效：重连也没用，长时间冷却避免反复打服务端
                                cooldownUntil = System.currentTimeMillis() + 600_000
                                _status.value = "Cookie 失效，请到设置页重新抓取"
                            }
                            710020702 -> {
                                // 协议错误。本端只发二进制 PCM，正常不该出现；出现即请求被拒
                                cooldownUntil = System.currentTimeMillis() + 60_000
                                _status.value = "请求被拒（710020702）"
                            }
                            710022002 -> {
                                // 服务端风控拦截（message = "block"）。2026-11-15 实测：
                                // 握手成功、0.3 秒内就回这个码，一个字节音频都不收；
                                // 持续两天以上，属账号/设备级封禁，重连只会反复撞墙。
                                cooldownUntil = System.currentTimeMillis() + 300_000
                                _status.value = "豆包风控拦截（710022002），实时文字暂停 5 分钟，可到设置改用百度"
                            }
                            else -> _status.value = "服务端错误 $code"
                        }
                        sessionOpen = false
                        closeSocket()
                        return
                    }
                    if (j.optString("event") == "result") {
                        val t = j.optJSONObject("result")?.optString("Text", "") ?: ""
                        if (t.isNotEmpty() && t != partial) {
                            partial = t
                            emit()
                        }
                    }
                } catch (_: Exception) {
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                ready = false
                ws = null
                _status.value = "断开：${t.message ?: t.javaClass.simpleName}"
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                ready = false
                ws = null
            }
        })
    }

    private fun rotate() {
        commit()
        closeSocket(markEnd = false)
        sessionOpen = false
        if (enabled) openSession(force = true)
    }

    private fun closeSocket(markEnd: Boolean = true) {
        ready = false
        if (markEnd) lastSessionEndAt = System.currentTimeMillis()
        try { ws?.close(1000, "tap") } catch (_: Exception) {}
        ws = null
    }

    private fun commit() {
        val p = partial.trim()
        partial = ""
        if (p.isEmpty()) return
        TextMerge.appendDedup(committed, p)
        if (committed.length > MAX_CHARS) committed.delete(0, committed.length - MAX_CHARS)
        emit()
    }

    private fun emit() {
        _text.value = committed.toString() + partial
    }

    private fun bs(data: ByteArray): ByteString = Buffer().apply { write(data) }.readByteString()

    private fun buildUrl(did: String, wid: String): String {
        val q = linkedMapOf(
            "version_code" to "20800", "language" to "zh",
            "device_platform" to "web", "doubao_device_platform" to "web",
            "aid" to "497858", "real_aid" to "497858",
            "pkg_type" to "release_version",
            "pc_version" to "3.45.5", "doubao_pc_version" to "3.45.5",
            "device_id" to did, "web_id" to wid, "tea_uuid" to wid,
            "web_tab_id" to UUID.randomUUID().toString(),
            "region" to "CN", "sys_region" to "CN",
            "samantha_web" to "1", "web_platform" to "browser",
            "use-olympus-account" to "1", "format" to "pcm",
        )
        val qs = q.entries.joinToString("&") {
            "${it.key}=${java.net.URLEncoder.encode(it.value, "UTF-8")}"
        }
        return "$WS_BASE?$qs"
    }
}
