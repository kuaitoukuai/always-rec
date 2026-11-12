package com.daluo.alwaysrec

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.File
import java.net.InetSocketAddress
import java.net.Proxy
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.TimeUnit

/**
 * Groq Whisper（OpenAI 兼容 /audio/transcriptions）—— 手机端实验性引擎。
 *
 * 评测结论：加业务专名 prompt + 换 whisper-large-v3 后，锚点片 12/12 命中，
 * 是三家里的单项最高分；但 Whisper 会在噪声片「复读提示词」，必须逐段过滤。
 *
 * 与电脑端 backend/asr.py::GroqWhisper 的差别：
 *  - Groq 不吃裸 ADTS AAC，这里用 [AacDecoder] 解成 PCM 后包 44 字节 WAV 头
 *  - 境外服务，国内直连返回 403；[AsrSettings.groqProxy] 可填 host:port 走代理
 *  - prompt 只放名词短语，不写「请用简体中文转写」这类指令句（会被原样复读）
 */
object GroqAsr {

    private const val ENDPOINT = "https://api.groq.com/openai/v1/audio/transcriptions"
    private const val RATE = 16_000

    /** 提示词回声 / Whisper 常见幻觉，只在「整句就是它」时命中。 */
    private val ECHO_PATTERNS = listOf(
        "请用简体中文", "带标点", "解说或补充内容", "字幕提供", "字幕志愿者",
        "请不吝点赞", "明镜与点点栏目", "点点栏目", "中文办公室业务对话",
    )

    // OkHttpClient 必须复用：每片新建一个会累积连接池与空闲线程，全天几百片很可观。
    @Volatile private var cachedClient: OkHttpClient? = null
    @Volatile private var cachedProxySpec: String = ""

    private fun httpClient(spec: String): OkHttpClient {
        cachedClient?.let { if (cachedProxySpec == spec) return it }
        val built = OkHttpClient.Builder()
            .connectTimeout(20, TimeUnit.SECONDS)
            .writeTimeout(120, TimeUnit.SECONDS)
            .readTimeout(120, TimeUnit.SECONDS)
            .apply { proxyFor(spec)?.let { proxy(it) } }
            .build()
        cachedClient = built
        cachedProxySpec = spec
        return built
    }

    suspend fun transcribe(ctx: Context, audio: File): BaiduAsr.AsrResult = withContext(Dispatchers.IO) {
        val key = AsrSettings.groqKey(ctx)
        if (key.isBlank()) return@withContext BaiduAsr.AsrResult(false, null, "未配置 Groq API Key")

        val pcm = AacDecoder.decodeToPcm(audio)
            ?: return@withContext BaiduAsr.AsrResult(false, null, "解码失败")
        if (pcm.isEmpty()) return@withContext BaiduAsr.AsrResult(true, null)

        val body = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart("model", AsrSettings.groqModel(ctx))
            .addFormDataPart("language", "zh")
            .addFormDataPart("response_format", "verbose_json")
            .addFormDataPart("temperature", "0")
            .apply {
                val prompt = AsrSettings.groqPrompt(ctx)
                if (prompt.isNotBlank()) addFormDataPart("prompt", prompt)
            }
            .addFormDataPart(
                "file", "clip.wav",
                toWav(pcm).toRequestBody("audio/wav".toMediaType()),
            )
            .build()

        val req = Request.Builder()
            .url(ENDPOINT)
            .header("Authorization", "Bearer $key")
            .post(body)
            .build()

        val proxySpec = AsrSettings.groqProxy(ctx).trim()
        if (proxySpec.isNotBlank() && proxyFor(proxySpec) == null) {
            return@withContext BaiduAsr.AsrResult(
                false, null,
                "代理格式错误：$proxySpec（应填 host:port，如 192.168.1.5:7897）",
            )
        }
        val client = httpClient(proxySpec)

        return@withContext try {
            client.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) {
                    val hint = when (resp.code) {
                        401 -> "（API Key 无效）"
                        403 -> "（多为地区限制：请在设置里填代理 host:port）"
                        else -> ""
                    }
                    return@use BaiduAsr.AsrResult(false, null, "Groq HTTP ${resp.code}$hint")
                }
                val raw = resp.body?.string().orEmpty()
                val j = runCatching { JSONObject(raw) }.getOrNull()
                    ?: return@use BaiduAsr.AsrResult(false, null, "响应不是 JSON")

                val parts = StringBuilder()
                val segs = j.optJSONArray("segments")
                if (segs != null && segs.length() > 0) {
                    for (i in 0 until segs.length()) {
                        val t = segs.optJSONObject(i)?.optString("text", "").orEmpty().trim()
                        if (t.isEmpty() || isEcho(t) || AliyunAsr.isJunk(t)) continue
                        if (parts.isNotEmpty()) parts.append(' ')
                        parts.append(t)
                    }
                }
                // 所有 segment 都被过滤（或根本没有 segments）时回退到整段 text，
                // 否则「一句被误判=整片判空」，Text 会被写成空 txt 永久丢失。
                if (parts.isEmpty()) {
                    val t = j.optString("text", "").trim()
                    if (t.isNotEmpty() && !isEcho(t) && !AliyunAsr.isJunk(t)) parts.append(t)
                }
                val out = parts.toString().trim()
                if (out.isEmpty()) BaiduAsr.AsrResult(true, null)
                else BaiduAsr.AsrResult(true, out)
            }
        } catch (t: Throwable) {
            BaiduAsr.AsrResult(false, null, "Groq 网络异常 ${t.javaClass.simpleName}: ${t.message}")
        }
    }

    /** 不能对长句做 contains：真实对话里出现「订阅/转发」不该被判成回声。 */
    private fun isEcho(text: String): Boolean {
        val t = text.trim()
        return ECHO_PATTERNS.any { phrase ->
            t == phrase || (t.startsWith(phrase) && t.length <= phrase.length + 6)
        }
    }

    private fun proxyFor(spec: String): Proxy? {
        if (spec.isBlank()) return null
        val parts = spec.split(":")
        if (parts.size != 2) return null
        val port = parts[1].toIntOrNull() ?: return null
        return runCatching { Proxy(Proxy.Type.HTTP, InetSocketAddress(parts[0].trim(), port)) }.getOrNull()
    }

    /** 16k / 16bit / 单声道 PCM → 标准 44 字节头的 WAV。 */
    internal fun toWav(pcm: ByteArray): ByteArray {
        val buf = ByteBuffer.allocate(44 + pcm.size).order(ByteOrder.LITTLE_ENDIAN)
        buf.put("RIFF".toByteArray(Charsets.US_ASCII))
        buf.putInt(36 + pcm.size)
        buf.put("WAVE".toByteArray(Charsets.US_ASCII))
        buf.put("fmt ".toByteArray(Charsets.US_ASCII))
        buf.putInt(16)             // fmt chunk 长度
        buf.putShort(1)            // PCM
        buf.putShort(1)            // 单声道
        buf.putInt(RATE)
        buf.putInt(RATE * 2)       // byteRate
        buf.putShort(2)            // blockAlign
        buf.putShort(16)           // bitsPerSample
        buf.put("data".toByteArray(Charsets.US_ASCII))
        buf.putInt(pcm.size)
        buf.put(pcm)
        return buf.array()
    }
}
