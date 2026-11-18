package com.daluo.alwaysrec

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.Buffer
import okio.ByteString
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import java.util.zip.GZIPInputStream
import java.util.zip.GZIPOutputStream

/**
 * 豆包流式语音识别大模型（Seed ASR 2.0）—— 火山引擎公开接口。
 *
 * 来源：2026-11-12 对豆包输入法 Android 1.5.5 / Windows 1.0.0.23 的逆向。
 * 输入法内部走的是私有 Frontier 网关（wss://frontier-audio-ime-*.doubao.com），
 * 需要 AppLog did / iid / x-tt-token / 签名 query 与 native 二进制组包，
 * 既不能稳定复用也不适合搬到第三方应用。这里改为调用**同一个模型**的官方开放接口：
 *   wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream
 * 音频规格与输入法完全一致：16kHz / 单声道 / 16bit PCM，200ms 分包。
 *
 * 选 nostream（流式输入 / 一句话）而不是 bigmodel 双向流式：全天录音是封片后转写，
 * nostream 在最后一包用非流式模型重识别，准确率最高，正好对应「豆包输入法很准」。
 *
 * 凭据：设置页填 X-Api-Key；资源包默认 volc.seedasr.sauc.duration（模型 2.0 小时版）。
 */
object DoubaoAsr {

    private const val WS_URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"
    private const val RESOURCE_DEFAULT = "volc.seedasr.sauc.duration"

    private const val BYTES_PER_SEC = 32_000            // 16k * 2字节 * 单声道
    private const val CHUNK_MS = 200                    // 官方建议 100~200ms

    // 二进制帧常量（火山 6561/1354869）
    private const val HEADER_V1 = 0x11                  // version=1, header size=1(4字节)
    private const val T_FULL_CLIENT_REQUEST = 0b0001
    private const val T_AUDIO_ONLY_REQUEST = 0b0010
    private const val T_FULL_SERVER_RESPONSE = 0b1001
    private const val T_SERVER_ERROR = 0b1111
    private const val F_SEQ = 0b0001
    private const val F_LAST_PACKET = 0b0010
    private const val S_JSON = 0b0001
    private const val S_NONE = 0b0000
    private const val C_GZIP = 0b0001

    private val client = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .writeTimeout(60, TimeUnit.SECONDS)
        .build()

    /** 与 [BaiduAsr.AsrResult] 共用一套返回语义，方便 LocalAsr 统一分发。 */
    suspend fun transcribe(ctx: Context, audio: java.io.File): BaiduAsr.AsrResult =
        withContext(Dispatchers.IO) {
            val key = AsrSettings.doubaoKey(ctx)
            if (key.isBlank()) return@withContext BaiduAsr.AsrResult(false, null, "未配置火山 X-Api-Key")

            val pcm = AacDecoder.decodeToPcm(audio)
                ?: return@withContext BaiduAsr.AsrResult(false, null, "解码失败")
            if (pcm.isEmpty()) return@withContext BaiduAsr.AsrResult(true, null)

            val resourceId = AsrSettings.doubaoResourceId(ctx).ifBlank { RESOURCE_DEFAULT }
            runCatching { recognize(pcm, key, resourceId) }
                .fold(
                    onSuccess = { text ->
                        if (text.isBlank() || AliyunAsr.isJunk(text)) {
                            BaiduAsr.AsrResult(true, null)
                        } else {
                            BaiduAsr.AsrResult(true, text)
                        }
                    },
                    onFailure = { e ->
                        BaiduAsr.AsrResult(false, null, e.message ?: "豆包识别失败")
                    },
                )
        }

    // ------------------------------------------------------------------ WebSocket
    private fun recognize(pcm: ByteArray, key: String, resourceId: String): String {
        val latch = CountDownLatch(1)
        val textRef = AtomicReference("")
        val errRef = AtomicReference<String?>(null)

        val request = Request.Builder()
            .url(WS_URL)
            .header("X-Api-Key", key)
            .header("X-Api-Resource-Id", resourceId)
            .header("X-Api-Request-Id", UUID.randomUUID().toString())
            .header("X-Api-Sequence", "-1")
            .header("X-Api-Connect-Id", UUID.randomUUID().toString())
            .build()

        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                try {
                    val init = JSONObject().apply {
                        put("user", JSONObject().put("uid", "alwaysrec"))
                        put("audio", JSONObject().apply {
                            put("format", "pcm")
                            put("codec", "raw")
                            put("rate", 16000)
                            put("bits", 16)
                            put("channel", 1)
                        })
                        put("request", JSONObject().apply {
                            put("model_name", "bigmodel")
                            put("enable_punc", true)
                            put("enable_itn", true)
                            put("enable_ddc", false)
                            put("show_utterances", true)
                        })
                    }
                    webSocket.send(bs(pack(T_FULL_CLIENT_REQUEST, 0, S_JSON, C_GZIP,
                        init.toString().toByteArray(Charsets.UTF_8))))

                    // 200ms 一片；最后一包用 F_LAST_PACKET（负包）触发非流式重识别
                    val step = CHUNK_MS * BYTES_PER_SEC / 1000
                    var offset = 0
                    while (offset < pcm.size) {
                        val end = minOf(offset + step, pcm.size)
                        val chunk = pcm.copyOfRange(offset, end)
                        val last = end >= pcm.size
                        val flags = if (last) F_LAST_PACKET else 0
                        webSocket.send(bs(pack(T_AUDIO_ONLY_REQUEST, flags, S_NONE, C_GZIP, chunk)))
                        offset = end
                    }
                } catch (e: Exception) {
                    errRef.set("发包失败：${e.message}")
                    latch.countDown()
                }
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                try {
                    val (text, isFinal) = parse(bytes.toByteArray())
                    if (!text.isNullOrBlank()) {
                        textRef.set(text)
                        // nostream 只在最后一包（负包）给完整结果，中间包通常为空。
                        // 拿到非空文本就收尾，避免服务端不打 final 标记时白等到超时。
                        latch.countDown()
                    } else if (isFinal) {
                        latch.countDown()
                    }
                } catch (e: Exception) {
                    errRef.set(e.message ?: "响应解析失败")
                    latch.countDown()
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                val code = response?.code?.let { " HTTP $it" } ?: ""
                errRef.set("豆包 WebSocket 失败$code：${t.message}")
                latch.countDown()
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (textRef.get().isBlank()) errRef.set("连接被关闭($code)且无结果")
                latch.countDown()
            }
        }

        val ws = client.newWebSocket(request, listener)
        try {
            if (!latch.await(65, TimeUnit.SECONDS)) {
                // 0.6.2 修正：原来是 `return ""`，调用方 `text.isBlank()` 会把它当成
                // 「这段确实没人说话」，于是写一个空标记，从此 exists()=true 永不再试 ——
                // 一次超时就等于这段音频永久丢失。超时是「没有结论」，必须走失败分支，
                // 由 TranscribeWorker 记账退避重试（见 TranscriptionRetry）。
                throw RuntimeException("识别超时（65s 无结果）")
            }
            errRef.get()?.let { throw RuntimeException(it) }
            return textRef.get().trim()
        } finally {
            runCatching { ws.cancel() }
        }
    }

    // ------------------------------------------------------------------ 帧编解码
    /** OkHttp WebSocket.send 需要 okio.ByteString；用 Buffer 转换，避免依赖 KMP 扩展。 */
    private fun bs(data: ByteArray): ByteString =
        Buffer().apply { write(data) }.readByteString()

    private fun pack(type: Int, flags: Int, serialization: Int, compression: Int,
                     payload: ByteArray): ByteArray {
        val body = if (compression == C_GZIP) gzip(payload) else payload
        val hasSeq = flags and F_SEQ != 0
        val headerLen = 4 + if (hasSeq) 4 else 0
        val out = ByteArray(headerLen + 4 + body.size)
        out[0] = HEADER_V1.toByte()
        out[1] = ((type shl 4) or flags).toByte()
        out[2] = ((serialization shl 4) or compression).toByte()
        out[3] = 0
        var pos = headerLen
        out[pos++] = (body.size ushr 24).toByte()
        out[pos++] = (body.size ushr 16).toByte()
        out[pos++] = (body.size ushr 8).toByte()
        out[pos++] = body.size.toByte()
        System.arraycopy(body, 0, out, pos, body.size)
        return out
    }

    /** 返回 (文本, 是否最终包)。 */
    private fun parse(frame: ByteArray): Pair<String?, Boolean> {
        if (frame.size < 8) return null to false
        val b1 = frame[1].toInt() and 0xff
        val b2 = frame[2].toInt() and 0xff
        val type = b1 shr 4
        val flags = b1 and 0x0f
        val compression = b2 and 0x0f
        var pos = 4
        if (flags and F_SEQ != 0) pos += 4
        if (type == T_SERVER_ERROR) {
            pos += 4   // error code
        }
        val size = ((frame[pos].toInt() and 0xff) shl 24) or
            ((frame[pos + 1].toInt() and 0xff) shl 16) or
            ((frame[pos + 2].toInt() and 0xff) shl 8) or
            (frame[pos + 3].toInt() and 0xff)
        pos += 4
        if (size < 0 || pos + size > frame.size) return null to false
        var body = frame.copyOfRange(pos, pos + size)
        if (compression == C_GZIP) body = gunzip(body)
        if (type == T_SERVER_ERROR) {
            throw RuntimeException("服务端错误帧：${String(body, Charsets.UTF_8).take(160)}")
        }
        if (type != T_FULL_SERVER_RESPONSE) return null to false
        val j = JSONObject(String(body, Charsets.UTF_8))
        val result = j.optJSONObject("result") ?: return null to (flags and F_LAST_PACKET != 0)
        val text = result.optString("text", "")
        val utterances = result.optJSONArray("utterances")
        var definite = false
        if (utterances != null) {
            for (i in 0 until utterances.length()) {
                if (utterances.optJSONObject(i)?.optBoolean("definite") == true) definite = true
            }
        }
        return text to (flags and F_LAST_PACKET != 0 || definite)
    }

    private fun gzip(data: ByteArray): ByteArray {
        val bos = ByteArrayOutputStream()
        GZIPOutputStream(bos).use { it.write(data) }
        return bos.toByteArray()
    }

    private fun gunzip(data: ByteArray): ByteArray =
        GZIPInputStream(ByteArrayInputStream(data)).use { it.readBytes() }
}
