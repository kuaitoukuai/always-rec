package com.daluo.alwaysrec

import android.content.Context
import android.util.Base64
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec
import kotlin.random.Random

/**
 * 腾讯云「实时语音识别（WebSocket）」—— 手机端直连。
 *
 * 为什么是默认引擎：2026-11-07 的三引擎同片盲测 + 44 片全面评测里，
 * 16k_zh 在真实远场录音上的准确率最高，且国内直连、不需要代理。
 *
 * 协议要点（与 backend/asr.py::TencentRealtimeASR 完全一致）：
 *  1. 签名 = 除 signature 外全部参数按字典序拼 URL → HMAC-SHA1(SecretKey)
 *     → Base64 → URLEncoder（+ / = 必须转义，否则鉴权偶发 4002）
 *  2. 16k/16bit/单声道 PCM 按 200ms / 6400 字节推流，send_speed=3
 *     （官方错误码 4000：1 秒内最多发 3 秒音频）
 *  3. 收集 result.slice_type=2 的稳态句，收到 final=1 结束
 *
 * 手机单片 3 分钟（`RecConfig.maxSegmentMs`），按 3 倍速推流约 60 秒推完，
 * 既在 WAIT_SECONDS=120 内，也远低于官方「单次连接 5 分钟」上限。
 * 注意：0.6.0~0.6.1 曾把单片放到 30 分钟，推流要 10 分钟，必然超时。
 */
object TencentAsr {

    private const val HOST = "asr.cloud.tencent.com"
    private const val FRAME_BYTES = 6400          // 200ms × 32000 B/s
    private const val FRAME_SLEEP_MS = 67L        // 200ms / send_speed 3
    private const val WAIT_SECONDS = 120L
    private const val FALLBACK_ENGINE = "16k_zh"

    private val client = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(WAIT_SECONDS, TimeUnit.SECONDS)
        .writeTimeout(WAIT_SECONDS, TimeUnit.SECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    private val ERROR_HINTS = mapOf(
        4000 to "音频发送过快，调低 send_speed",
        4001 to "参数不合法，检查引擎与 voice_format",
        4002 to "鉴权失败：SecretId / SecretKey 不配对或签名有误",
        4003 to "AppID 未开通语音识别服务",
        4004 to "资源包耗尽：控制台开通后付费或买资源包",
        4005 to "账户欠费",
        4007 to "音频格式错误：必须 16k/16bit/单声道 PCM",
        4008 to "超过 15 秒未发送音频",
        6001 to "境外调用：国内站请关闭代理",
    )

    suspend fun transcribe(ctx: Context, audio: File): BaiduAsr.AsrResult = withContext(Dispatchers.IO) {
        val appId = AsrSettings.tencentAppId(ctx)
        val secretId = AsrSettings.tencentSecretId(ctx)
        val secretKey = AsrSettings.tencentSecretKey(ctx)
        if (appId.isBlank() || secretId.isBlank() || secretKey.isBlank()) {
            return@withContext BaiduAsr.AsrResult(false, null, "未配置腾讯云凭据")
        }

        val pcm = AacDecoder.decodeToPcm(audio)
            ?: return@withContext BaiduAsr.AsrResult(false, null, "解码失败")
        if (pcm.isEmpty()) return@withContext BaiduAsr.AsrResult(true, null)

        val primary = AsrSettings.tencentModel(ctx)
        var result = once(appId, secretId, secretKey, primary, pcm)
        // 大模型 2.0 引擎没开通后付费时会 4004；自动降级到有免费额度的标准引擎，
        // 与电脑端 backend/asr.py 的 fallback_engine 行为一致
        if (!result.ok && result.note.startsWith("4004") && primary != FALLBACK_ENGINE) {
            result = once(appId, secretId, secretKey, FALLBACK_ENGINE, pcm)
        }
        result
    }

    private fun once(
        appId: String,
        secretId: String,
        secretKey: String,
        engine: String,
        pcm: ByteArray,
    ): BaiduAsr.AsrResult {
        val url = buildUrl(appId, secretId, secretKey, engine)
        val done = CountDownLatch(1)
        val collected = StringBuilder()
        val error = java.util.concurrent.atomic.AtomicReference<String?>(null)
        val receivedFinal = java.util.concurrent.atomic.AtomicBoolean(false)
        var ws: WebSocket? = null

        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                // OkHttp 的回调跑在读线程，推流要另起线程，否则收不到服务端消息
                Thread {
                    try {
                        var i = 0
                        while (i < pcm.size) {
                            val end = minOf(i + FRAME_BYTES, pcm.size)
                            val frame = pcm.toByteString(i, end - i)
                            if (!webSocket.send(frame)) break
                            i = end
                            if (i < pcm.size) Thread.sleep(FRAME_SLEEP_MS)
                        }
                        webSocket.send("{\"type\":\"end\"}")
                    } catch (t: Throwable) {
                        error.set("推流失败 ${t.javaClass.simpleName}: ${t.message}")
                        done.countDown()
                    }
                }.apply { isDaemon = true; name = "tencent-asr-pump" }.start()
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val j = runCatching { JSONObject(text) }.getOrNull() ?: return
                val code = j.optInt("code", 0)
                if (code != 0) {
                    val hint = ERROR_HINTS[code].orEmpty()
                    error.set("$code ${j.optString("message")}${if (hint.isEmpty()) "" else " —— $hint"}")
                    done.countDown()
                    return
                }
                // 握手包（只有 code/message/voice_id）走到这里，忽略即可
                if (j.optInt("final", 0) == 1) {
                    receivedFinal.set(true)
                    done.countDown()
                    return
                }
                val r = j.optJSONObject("result") ?: return
                if (r.optInt("slice_type", -1) == 2) {
                    val piece = r.optString("voice_text_str", "").trim()
                    if (piece.isNotEmpty()) {
                        synchronized(collected) {
                            if (collected.isNotEmpty()) collected.append(' ')
                            collected.append(piece)
                        }
                    }
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                error.set("WebSocket 失败 ${t.javaClass.simpleName}: ${t.message}")
                done.countDown()
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                // 关键：服务端提前关闭连接时 OkHttp 走 onClosed（不是 onFailure）。
                // 若不置错误，上层会把「一个字都没收到」当成「这段没人说话」写空 txt，
                // 该片段会被 store.exists() 永久跳过，再也转不回来。
                if (!receivedFinal.get() && error.get() == null) {
                    error.set("WebSocket 提前关闭 code=$code reason=$reason")
                }
                done.countDown()
            }
        }

        return try {
            ws = client.newWebSocket(Request.Builder().url(url).build(), listener)
            if (!done.await(WAIT_SECONDS, TimeUnit.SECONDS)) {
                BaiduAsr.AsrResult(false, null, "腾讯识别超时（${WAIT_SECONDS}s）")
            } else {
                val err = error.get()
                when {
                    err != null -> BaiduAsr.AsrResult(false, null, err)
                    !receivedFinal.get() ->
                        BaiduAsr.AsrResult(false, null, "腾讯识别未收到结束帧（final=1），不写空结果")
                    else -> {
                        val out = collected.toString().trim()
                        if (out.isEmpty() || AliyunAsr.isJunk(out)) {
                            BaiduAsr.AsrResult(true, null)
                        } else {
                            BaiduAsr.AsrResult(true, out)
                        }
                    }
                }
            }
        } catch (t: Throwable) {
            BaiduAsr.AsrResult(false, null, "腾讯识别异常 ${t.javaClass.simpleName}: ${t.message}")
        } finally {
            runCatching { ws?.cancel() }
        }
    }

    /** 按官方文档生成带签名的 wss URL；voice_id 每次连接必须重新生成。 */
    internal fun buildUrl(
        appId: String,
        secretId: String,
        secretKey: String,
        engine: String,
    ): String {
        val now = System.currentTimeMillis() / 1000L
        val params = sortedMapOf(
            "secretid" to secretId,
            "timestamp" to now.toString(),
            "expired" to (now + 3600L).toString(),
            "nonce" to Random.nextInt(100_000, 999_999_999).toString(),
            "engine_model_type" to engine,
            "voice_id" to UUID.randomUUID().toString().replace("-", ""),
            "voice_format" to "1",
            "needvad" to "1",
        )
        val query = params.entries.joinToString("&") { "${it.key}=${it.value}" }
        val signSrc = "$HOST/asr/v2/$appId?$query"
        val mac = Mac.getInstance("HmacSHA1")
        mac.init(SecretKeySpec(secretKey.toByteArray(Charsets.UTF_8), "HmacSHA1"))
        val rawSig = Base64.encodeToString(mac.doFinal(signSrc.toByteArray(Charsets.UTF_8)), Base64.NO_WRAP)
        return "wss://$signSrc&signature=${URLEncoder.encode(rawSig, "UTF-8")}"
    }
}
