package com.daluo.alwaysrec

import android.content.Context
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 转写失败的记账与退避（0.6.2）。
 *
 * 为什么必须单独有这一层：0.6.1 之前转写只有两种结局 ——
 *  1. `ok=true` 且没有文字 → 写一个空 `<id>.txt`，`exists()` 从此为真，**永不重试**；
 *  2. `ok=false` → `Result.retry()`，WorkManager 每 30 秒重撞一次，**无限重试**。
 * 前者把一次超时变成永久丢内容（豆包 WS 超时、百度 3303/3307 就是这么丢的），
 * 后者把一次欠费变成每小时上百次计费请求。两个都不是正确答案。
 *
 * 这里的口径：
 *  - **空标记**只代表「确认这段没有人声」，由引擎的 `ok=true, text=null` 产生；
 *  - **失败**必须有次数、有原因、有下次可试时间，写进 prefs；
 *  - 连续失败到上限就写 `transcripts/_failed/<id>.json` 转人工，**既不重试也不写空标记**，
 *    否则「已解析」的统计会骗人；
 *  - 退避 5m → 30m → 2h → 12h → 24h，跨过一天的抖动（服务端限流、token 过期、
 *    账号级封禁恢复）都还有机会补上。
 *
 * 人工恢复方式：换到可用引擎后删掉对应的 `_failed/<id>.json`，下次 Worker 会当新片段重排。
 */
object TranscriptionRetry {

    private const val PREFS = "asr_retry"
    private const val K_ATTEMPTS = "n_"
    private const val K_NEXT = "t_"
    private const val K_NOTE = "e_"

    /** 普通失败的上限；到顶转人工。 */
    const val MAX_ATTEMPTS = 5

    /** 解码失败另算：多半是文件/解码器问题，重试 5 次跨 24 小时没意义。 */
    const val DECODE_ATTEMPTS = 3

    /** 第 1..5 次失败后的等待时间（毫秒）。 */
    private val BACKOFF_MS = longArrayOf(
        5 * 60_000L,          // 5 分钟：网络抖动、服务端 503、token 边界
        30 * 60_000L,         // 30 分钟：限流窗口
        2 * 60 * 60_000L,     // 2 小时
        12 * 60 * 60_000L,    // 12 小时：账号级风控通常按天恢复
        24 * 60 * 60_000L,    // 24 小时：最后一次机会
    )

    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    private fun failedDir(ctx: Context): File =
        File(ctx.filesDir, "transcripts/_failed").apply { mkdirs() }

    private fun failedFile(ctx: Context, clipId: String) = File(failedDir(ctx), "$clipId.json")

    /** 已经转人工（放弃自动重试）的片段。 */
    fun abandoned(ctx: Context, clipId: String): Boolean = failedFile(ctx, clipId).exists()

    /** 现在到点可以试了吗？没记过账的片段（新片）永远返回 true。 */
    fun due(ctx: Context, clipId: String): Boolean =
        sp(ctx).getLong(K_NEXT + clipId, 0L) <= System.currentTimeMillis()

    /**
     * 记一次失败。返回累计失败次数。
     *
     * 到达 [maxAttempts] 时写 `_failed/<id>.json` 并把计数清掉 ——
     * 计数留着只会让 UI 每次都要额外过滤一遍「已放弃但还有计数」的脏数据。
     */
    fun recordFailure(ctx: Context, clipId: String, note: String, maxAttempts: Int = MAX_ATTEMPTS): Int {
        val s = sp(ctx)
        val n = s.getInt(K_ATTEMPTS + clipId, 0) + 1
        val reason = note.ifBlank { "未知原因" }

        if (n >= maxAttempts) {
            runCatching { writeAbandoned(ctx, clipId, n, reason) }
            s.edit()
                .remove(K_ATTEMPTS + clipId)
                .remove(K_NEXT + clipId)
                .remove(K_NOTE + clipId)
                .apply()
            return n
        }

        val wait = BACKOFF_MS[minOf(n - 1, BACKOFF_MS.size - 1)]
        s.edit()
            .putInt(K_ATTEMPTS + clipId, n)
            .putLong(K_NEXT + clipId, System.currentTimeMillis() + wait)
            .putString(K_NOTE + clipId, reason.take(200))
            .apply()
        return n
    }

    /** 转写成功（含「确认没内容」）后清账。 */
    fun clear(ctx: Context, clipId: String) {
        sp(ctx).edit()
            .remove(K_ATTEMPTS + clipId)
            .remove(K_NEXT + clipId)
            .remove(K_NOTE + clipId)
            .apply()
    }

    /** 最近一次失败原因，给日志/页面用。 */
    fun lastNote(ctx: Context, clipId: String): String? =
        sp(ctx).getString(K_NOTE + clipId, null)

    /**
     * 这批片段里最早还有多久到点（毫秒）；都放弃或没剩下返回 null。
     * Worker 用它在退出前决定下一次什么时候跑，替代 WorkManager 的 Result.retry()。
     */
    fun nextDueInMs(ctx: Context, ids: Collection<String>): Long? {
        val s = sp(ctx)
        val now = System.currentTimeMillis()
        var best: Long? = null
        for (id in ids) {
            if (abandoned(ctx, id)) continue
            val wait = (s.getLong(K_NEXT + id, 0L) - now).coerceAtLeast(0L)
            val b = best
            if (b == null || wait < b) best = wait
        }
        return best
    }

    /** 已转人工的片段数。 */
    fun failedCount(ctx: Context): Int =
        failedDir(ctx).listFiles { f -> f.name.endsWith(".json") }?.size ?: 0

    /** 把某个片段重新放回自动队列（人工换引擎后调用）。 */
    fun retryNow(ctx: Context, clipId: String) {
        clear(ctx, clipId)
        runCatching { failedFile(ctx, clipId).delete() }
    }

    /** 把所有转人工的片段一次性放回自动队列，返回放回的段数。 */
    fun retryAllAbandoned(ctx: Context): Int {
        val files = failedDir(ctx).listFiles { f -> f.name.endsWith(".json") } ?: return 0
        var n = 0
        for (f in files) {
            val id = f.name.removeSuffix(".json")
            clear(ctx, id)
            if (runCatching { f.delete() }.getOrDefault(false)) n++
        }
        return n
    }

    private fun writeAbandoned(ctx: Context, clipId: String, attempts: Int, reason: String) {
        val stamp = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(Date())
        val obj = JSONObject().apply {
            put("clipId", clipId)
            put("attempts", attempts)
            put("lastError", reason)
            put("engine", AsrSettings.effective(ctx)?.key ?: "")
            put("failedAt", stamp)
            put(
                "hint",
                "音频仍在手机 rec/pending 或 rec/done 里；换到可用引擎后删除本文件，" +
                    "片段会自动重新排队转写。",
            )
        }
        failedFile(ctx, clipId).writeText(obj.toString(2), Charsets.UTF_8)
    }
}
