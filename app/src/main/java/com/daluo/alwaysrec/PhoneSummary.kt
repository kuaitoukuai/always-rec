package com.daluo.alwaysrec

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * 手机端自己生成概要（DeepSeek）。
 *
 * 和电脑端 backend/summary.py 用同一个模型、同一套提示词口径，
 * 区别只是数据来源在手机上：转写结果直接在本机，不依赖后端进程。
 *
 * 关键坑：DeepSeek 的 deepseek-flash / v4-pro 默认带思维链，
 * max_tokens 是「推理 + 正文」的总预算；不关思考时 1200 会被推理吃光，
 * 返回 200 但 content 是空串。所以必须显式 thinking=disabled。
 */
object PhoneSummary {

    private const val URL = "https://api.deepseek.com/chat/completions"

    private val client = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .writeTimeout(120, TimeUnit.SECONDS)
        .readTimeout(120, TimeUnit.SECONDS)
        .build()

    private val JSON = "application/json; charset=utf-8".toMediaType()

    /** 全天纪要。lines 为 (时间戳毫秒, 文本)，按时间正序。 */
    suspend fun daily(day: String, lines: List<Pair<Long, String>>): String? =
        chat(buildDailyPrompt(day, lines))

    /** 某一小时的概要。 */
    suspend fun hourly(hour: Int, lines: List<Pair<Long, String>>): String? =
        chat(buildHourlyPrompt(hour, lines))

    private fun buildDailyPrompt(day: String, lines: List<Pair<Long, String>>): String? {
        val joined = lines.joinToString("\n") { (ts, t) -> "${hhmm(ts)} $t" }
        if (joined.length < 30) return null
        return """
            下面是 $day 全天的语音转写时间线。请整理成一份当日纪要，格式：
            1. 先用 3-5 条要点概括今天主要发生了什么
            2. 再列「待办 / 需跟进」，没有就写「无」
            3. 只保留工作、决策、约定、待办等有信息量的内容；吃喝闲聊、电视短视频、背景音、语气词一律不写
            4. 每条要点要具体（谁、什么事、什么结论），不要写「讨论了某事」「沟通了进展」这类空话
            5. 总长度 400 字以内，不要用 Markdown 星号，不要加日期标题

            时间线：
            ${joined.take(20_000)}
        """.trimIndent()
    }

    private fun buildHourlyPrompt(hour: Int, lines: List<Pair<Long, String>>): String? {
        val joined = lines.joinToString("\n") { (_, t) -> t }
        if (joined.length < 20) return null
        val hh = "%02d".format(hour)
        return """
            下面是某天 $hh:00-$hh:59 这一小时的语音转写片段。请用 3-5 句话概括这一小时实际发生了什么，要求：
            1. 只保留工作、决策、约定、待办等有信息量的内容；吃喝闲聊、电视短视频、背景音、语气词一律不写
            2. 如果有明确的待办、约定、决策，单独点出来
            3. 如果整段都没有实质内容，只回「无有效内容」四个字
            4. 不要加标题，直接给正文

            转写内容：
            ${joined.take(12_000)}
        """.trimIndent()
    }

    private suspend fun chat(prompt: String?): String? = withContext(Dispatchers.IO) {
        if (prompt == null) return@withContext null
        val key = LocalConfig.DEEPSEEK_KEY
        if (key.isBlank()) return@withContext null

        val payload = JSONObject().apply {
            put("model", LocalConfig.DEEPSEEK_MODEL.ifBlank { "deepseek-flash" })
            put(
                "messages",
                JSONArray().put(
                    JSONObject().put("role", "user").put("content", prompt),
                ),
            )
            put("max_tokens", 1200)
            put("temperature", 0.3)
            // 关键：不关思考会被推理吃满 max_tokens，正文返回空串
            put("thinking", JSONObject().put("type", "disabled"))
        }

        val req = Request.Builder()
            .url(URL)
            .header("Authorization", "Bearer $key")
            .post(payload.toString().toRequestBody(JSON))
            .build()

        runCatching {
            client.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return@use null
                val body = resp.body?.string() ?: return@use null
                val text = JSONObject(body)
                    .getJSONArray("choices")
                    .getJSONObject(0)
                    .getJSONObject("message")
                    .optString("content", "")
                    .trim()
                text.ifEmpty { null }
            }
        }.getOrNull()
    }

    private fun hhmm(ts: Long): String =
        java.text.SimpleDateFormat("HH:mm", java.util.Locale.US).format(java.util.Date(ts))
}
