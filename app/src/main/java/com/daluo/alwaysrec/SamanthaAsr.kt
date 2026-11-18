package com.daluo.alwaysrec

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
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

/**
 * 豆包网页版（samantha）实时听写客户端。
 *
 * 协议要点（详见 REA2026.10.14/双方案互评.md）：
 * - 端点 wss://ws-samantha.doubao.com/samantha/audio/asr
 * - 裸 PCM：16kHz / 单声道 / s16le，直接丢 binary frame，无 Opus、无 Protobuf
 * - 只认 Cookie（sessionid / sid_tt / sid_guard），请求头需带 Origin
 * - 单会话约 12–16 秒会被服务端收尾，所以每 13 秒轮换一次连接并做尾ba去重
 *
 * 仅用于近场（对着手机说）。远场/小声请走原有的落盘转写链路。
 */
class SamanthaAsr(
    private val cookie: String,
    private val deviceId: String,
    private val webId: String,
    private val onText: (String) -> Unit,
    private val onStatus: (String) -> Unit,
) {
    companion object {
        private const val SR = 16000
        private const val BYTES_PER_SEC = SR * 2
        private const val FRAME = 8192                    // 256ms 一片
        private const val ROTATE_BYTES = 13 * BYTES_PER_SEC // 13 秒轮换，避开 16 秒上限
        private const val WS_BASE = "wss://ws-samantha.doubao.com/samantha/audio/asr"
        private const val ORIGIN = "https://www.doubao.com"
    }

    @Volatile private var running = false
    @Volatile private var wsReady = false
    private var record: AudioRecord? = null
    private var ws: WebSocket? = null
    private var thread: Thread? = null
    private var sentInSession = 0
    @Volatile private var lastReadyAt = 0L

    private val committed = StringBuilder()
    @Volatile private var partial = ""
    private val client = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    private fun emit() {
        val t = committed.toString() + partial
        onText(t)
    }

    private fun commitPartial() {
        val p = partial.trim()
        partial = ""
        if (p.isEmpty()) return
        val acc = committed.toString()
        var overlap = 0
        val max = minOf(8, p.length, acc.length)
        for (k in max downTo 1) {
            if (acc.endsWith(p.substring(0, k))) { overlap = k; break }
        }
        val add = p.substring(overlap)
        if (add.length >= 2 && !acc.contains(add)) committed.append(add)
        emit()
    }

    private fun bs(data: ByteArray, len: Int): ByteString =
        Buffer().apply { write(data, 0, len) }.readByteString()

    private fun newUrl(): String {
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
            "device_id" to deviceId,
            "web_id" to webId,
            "tea_uuid" to webId,
            "web_tab_id" to UUID.randomUUID().toString(),
            "region" to "CN",
            "sys_region" to "CN",
            "samantha_web" to "1",
            "web_platform" to "browser",
            "use-olympus-account" to "1",
            "format" to "pcm",
        )
        val qs = q.entries.joinToString("&") { "${it.key}=${java.net.URLEncoder.encode(it.value, "UTF-8")}" }
        return "$WS_BASE?$qs"
    }

    private fun openSocket() {
        wsReady = false
        sentInSession = 0
        val req = Request.Builder()
            .url(newUrl())
            .header("Cookie", cookie)
            .header("Origin", ORIGIN)
            .header("User-Agent", "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 " +
                "(KHTML, like Gecko) Chrome/154.0.0.0 Mobile Safari/537.36")
            .build()
        ws = client.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                wsReady = true
                onStatus("已连接")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                try {
                    val j = JSONObject(text)
                    val code = j.optInt("code", 0)
                    if (code != 0) {
                        val msg = j.optString("message", "")
                        onStatus(if (code == 671000003) "限流中，稍等再继续" else "服务端错误 $code $msg")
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
                wsReady = false
                onStatus("连接断开：${t.message ?: t.javaClass.simpleName}")
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                wsReady = false
            }
        })
    }

    private fun rotate() {
        commitPartial()
        try { ws?.close(1000, "rotate") } catch (_: Exception) {}
        if (running) openSocket()
    }

    @SuppressLint("MissingPermission")
    fun start() {
        if (running) return
        running = true
        openSocket()
        thread = Thread {
            val minBuf = AudioRecord.getMinBufferSize(
                SR, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
            )
            val bufSize = maxOf(minBuf, BYTES_PER_SEC)
            val ar = try {
                AudioRecord(
                    MediaRecorder.AudioSource.VOICE_RECOGNITION, SR,
                    AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, bufSize,
                )
            } catch (e: Exception) {
                onStatus("初始化麦克风失败：${e.message}")
                running = false
                return@Thread
            }
            if (ar.state != AudioRecord.STATE_INITIALIZED) {
                onStatus("麦克风不可用（检查录音权限）")
                running = false
                ar.release()
                return@Thread
            }
            record = ar
            ar.startRecording()
            onStatus("正在听…")

            val frame = ByteArray(FRAME)
            var fill = 0
            while (running) {
                val n = ar.read(frame, fill, frame.size - fill)
                if (n <= 0) continue
                fill += n
                if (fill < frame.size) continue
                fill = 0
                if (!wsReady) {
                    // 连接断了（限流/网络抖动）不能一直丢帧，否则整段听写静默失效
                    val now = System.currentTimeMillis()
                    if (lastReadyAt == 0L) lastReadyAt = now
                    if (now - lastReadyAt > 3_000) {
                        lastReadyAt = now
                        rotate()
                    }
                    continue
                }
                lastReadyAt = System.currentTimeMillis()
                ws?.send(bs(frame, FRAME))
                sentInSession += FRAME
                if (sentInSession >= ROTATE_BYTES) rotate()
            }
            try { ar.stop() } catch (_: Exception) {}
            ar.release()
            record = null
        }.apply { priority = Thread.MAX_PRIORITY; start() }
    }

    fun stop() {
        running = false
        try { thread?.join(1200) } catch (_: Exception) {}
        thread = null
        commitPartial()
        try { ws?.close(1000, "bye") } catch (_: Exception) {}
        ws = null
        wsReady = false
        onStatus("已停止")
    }

    fun currentText(): String = committed.toString() + partial
}
