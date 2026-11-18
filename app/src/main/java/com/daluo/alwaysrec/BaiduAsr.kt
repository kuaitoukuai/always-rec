package com.daluo.alwaysrec

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import kotlin.math.abs

/**
 * 百度智能云「短语音识别标准版」—— 手机端自己转写，不经过电脑。
 *
 * 和电脑端 backend/asr.py 的 BaiduShortASR 是同一套接口、同一套凭据：
 *   1. API Key + Secret Key 换 access_token（30 天，本地缓存）
 *   2. POST vop.baidu.com/server_api，body 直接是裸 PCM（不再 base64，省 1/3 体积）
 *   3. 单次 ≤60 秒，超了按「最安静的 20ms 帧」切开，尽量不把一句话劈断
 *
 * 为什么从阿里换过来：qwen3-asr-flash 那套欠费了，手机端一条都没转出来
 * （2026-11-06 实测：122 段录音，0 段有文字）。百度这套电脑端跑了一整天，稳定。
 */
object BaiduAsr {

    private const val TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
    private const val ASR_URL = "https://vop.baidu.com/server_api"
    /** 极速版：官方标称准确率 +15%、速度 ×2，需在控制台给应用勾选该接口。 */
    private const val ASR_URL_FAST = "https://vop.baidu.com/pro_api"
    private const val PREFS = "baidu_asr"
    private const val K_TOKEN = "token"
    private const val K_EXP = "exp"
    private const val K_FP = "cred_fp"

    private const val RATE = 16_000
    private const val BYTES_PER_SEC = 32_000      // 16k 采样 × 2 字节 × 单声道
    private const val FRAME_BYTES = 640           // 20ms，找静音切点用
    private const val MAX_CHUNK_SEC = 55          // 留 5 秒余量给官方 60 秒上限

    private val client = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .writeTimeout(120, TimeUnit.SECONDS)
        .readTimeout(120, TimeUnit.SECONDS)
        // vop.baidu.com 对 HTTP/2 支持不稳定（偶发 RST_STREAM），
        // 电脑端走 requests 是 HTTP/1.1，这里保持一致最省事
        .protocols(listOf(okhttp3.Protocol.HTTP_1_1))
        .build()

    private val PCM = "audio/pcm;rate=16000".toMediaType()

    /** ok=true 表示这次调用有结论（哪怕结论是「没人说话」）；false 表示该重试。 */
    data class AsrResult(val ok: Boolean, val text: String?, val note: String = "")

    /**
     * 转写一个 aac 片段：本机解码成 PCM → 按 ≤55 秒切片 → 逐片调百度。
     * 任何一片失败就整段算失败，交给 Worker 下一轮重试。
     */
    suspend fun transcribe(
        ctx: Context,
        audio: java.io.File,
        fast: Boolean = false,
    ): AsrResult = withContext(Dispatchers.IO) {
        val key = AsrSettings.baiduKey(ctx)
        val secret = AsrSettings.baiduSecret(ctx)
        if (key.isBlank() || secret.isBlank()) return@withContext AsrResult(false, null, "未配置百度凭据")

        val pcm = AacDecoder.decodeToPcm(audio)
            ?: return@withContext AsrResult(false, null, "解码失败")
        if (pcm.isEmpty()) return@withContext AsrResult(true, null)

        val token = token(ctx, key, secret) ?: return@withContext AsrResult(false, null, "取 token 失败")

        val parts = mutableListOf<String>()
        for (chunk in split(pcm)) {
            val r = recognize(ctx, chunk, token, key, secret, fast = fast)
            if (!r.ok) return@withContext r
            r.text?.let { parts += it }
        }

        val text = parts.joinToString("").trim()
        if (text.isEmpty() || AliyunAsr.isJunk(text)) AsrResult(true, null) else AsrResult(true, text)
    }

    // ------------------------------------------------------------------ 鉴权

    private fun token(ctx: Context, key: String, secret: String): String? {
        val sp = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        // 0.4.0 支持运行时换号：缓存必须绑定凭据指纹，
        // 否则旧账号的 30 天 token 会让新 Key 一直不生效。
        val fp = (key + "|" + secret).hashCode().toString()
        val cached = sp.getString(K_TOKEN, null)
        val exp = sp.getLong(K_EXP, 0L)
        if (sp.getString(K_FP, null) == fp &&
            !cached.isNullOrBlank() && System.currentTimeMillis() < exp
        ) return cached

        val url = "$TOKEN_URL?grant_type=client_credentials&client_id=$key&client_secret=$secret"
        return runCatching {
            client.newCall(Request.Builder().url(url).get().build()).execute().use { resp ->
                val body = resp.body?.string() ?: return@use null
                val j = JSONObject(body)
                val t = j.optString("access_token").takeIf { it.isNotBlank() } ?: return@use null
                // 提前 1 小时过期，避免边界上拿到失效 token
                val ttl = (j.optLong("expires_in", 2_592_000L) - 3_600L) * 1000
                sp.edit().putString(K_TOKEN, t)
                    .putLong(K_EXP, System.currentTimeMillis() + ttl)
                    .putString(K_FP, fp)
                    .apply()
                t
            }
        }.getOrNull()
    }

    // ------------------------------------------------------------------ 识别

    private fun recognize(
        ctx: Context,
        pcm: ByteArray,
        token: String,
        key: String,
        secret: String,
        fast: Boolean = false,
        retried: Boolean = false,
    ): AsrResult {
        val base = if (fast) ASR_URL_FAST else ASR_URL
        // 极速版（pro_api）只认 dev_pid=80001，标准版（server_api）认 1537。
        // 之前两个分支都写死 1537，选「极速版」必然报参数错误。
        val pid = if (fast) 80001 else 1537
        val url = "$base?dev_pid=$pid&cuid=${cuid(ctx)}&token=$token"
        val resp = runCatching {
            client.newCall(
                Request.Builder().url(url).post(pcm.toRequestBody(PCM)).build(),
            ).execute()
        }.getOrNull() ?: return AsrResult(false, null, "网络异常")

        resp.use {
            if (!it.isSuccessful) return AsrResult(false, null, "HTTP ${it.code}")
            val body = it.body?.string() ?: return AsrResult(false, null, "空响应")
            val j = runCatching { JSONObject(body) }.getOrNull()
                ?: return AsrResult(false, null, "响应不是 JSON")

            return when (val err = j.optInt("err_no", -1)) {
                0 -> {
                    val arr = j.optJSONArray("result")
                    val text = buildString {
                        for (i in 0 until (arr?.length() ?: 0)) append(arr!!.optString(i))
                    }.trim()
                    AsrResult(true, text.ifEmpty { null })
                }

                // token 失效 → 强制刷新后重来一次
                110, 111 -> if (retried) {
                    AsrResult(false, null, "token 失效")
                } else {
                    ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                        .edit().remove(K_TOKEN).apply()
                    val fresh = token(ctx, key, secret)
                    if (fresh == null) AsrResult(false, null, "刷新 token 失败")
                    else recognize(ctx, pcm, fresh, key, secret, fast = fast, retried = true)
                }

                // 3301 = 音频质量差/没听清。这是「确认这段没内容」，写空标记是诚实的结论。
                3301 -> AsrResult(true, null)

                // 3303/3307 = 百度服务端临时故障（服务不可用 / 请求超限），**不是**「没人说话」。
                // 0.6.2 之前三个码一起当静音，等于把一次服务端抖动变成永久空标记。
                // 这里按 backend/asr.py 的口径先原样重试一次，仍失败才报错交给记账重试。
                3303, 3307 -> if (retried) {
                    AsrResult(false, null, "百度服务端错误 err_no=$err ${j.optString("err_msg")}")
                } else {
                    recognize(ctx, pcm, token, key, secret, fast = fast, retried = true)
                }

                else -> AsrResult(false, null, "err_no=$err ${j.optString("err_msg")}")
            }
        }
    }

    private fun cuid(ctx: Context): String = "alwaysrec-" + DeviceInfo.id(ctx)

    // ------------------------------------------------------------ 长音频切片

    /** 每片 ≤55 秒；超长时在末尾 6 秒里找能量最低的一帧下刀。 */
    internal fun split(pcm: ByteArray): List<ByteArray> {
        val limit = MAX_CHUNK_SEC * BYTES_PER_SEC
        if (pcm.size <= limit) return listOf(pcm)

        val out = mutableListOf<ByteArray>()
        var pos = 0
        while (pos < pcm.size) {
            var end = minOf(pos + limit, pcm.size)
            if (end < pcm.size) {
                val from = maxOf(pos + BYTES_PER_SEC, end - 6 * BYTES_PER_SEC)
                end = quietCut(pcm, from, end)
            }
            out += pcm.copyOfRange(pos, end)
            pos = end
        }
        return out
    }

    private fun quietCut(pcm: ByteArray, from: Int, to: Int): Int {
        if (to - from < FRAME_BYTES * 4) return to
        val n = (to - from) / FRAME_BYTES
        var bestIdx = -1
        var best = Long.MAX_VALUE
        // 别把切点推到窗口最前面，至少跳过 1/3
        for (k in maxOf(1, n / 3) until n) {
            val p = from + k * FRAME_BYTES
            var sum = 0L
            var i = p
            while (i < p + FRAME_BYTES) {
                val v = ((pcm[i + 1].toInt() and 0xFF) shl 8) or (pcm[i].toInt() and 0xFF)
                val s = if (v >= 0x8000) v - 0x10000 else v
                sum += abs(s)
                i += 2
            }
            if (sum < best) {
                best = sum
                bestIdx = k
            }
        }
        return if (bestIdx > 0) from + bestIdx * FRAME_BYTES else to
    }
}
