package com.daluo.alwaysrec

import android.content.Context
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 「归档」的单一事实来源。
 *
 * 0.6.0 把程序拆成两件互不依赖的事：
 *   1) 归档：录 → 落盘 → 传网盘（必须无条件可靠，出了 bug 也要能自证）
 *   2) 解析：转写 / 摘要 / 使用（可以晚、可以换地方、可以重跑）
 *
 * 这一层只回答第 1 件事的三个问题：
 *   - 今天到底录了多少？（本地已落盘）
 *   - 传上去了多少？（网盘确认）
 *   - 没传上去的有多老？上次成功是什么时候？卡在哪？
 *
 * 数字全部来自磁盘实际状态，不依赖任何"上传任务以为自己做过了"的记忆。
 */
data class ArchiveSnapshot(
    /** 今天已落盘的段数 / 时长 / 体积（含已上传和待上传）。 */
    val todayClips: Int,
    val todaySeconds: Long,
    val todayBytes: Long,
    /** 今天已确认上传的段数（磁盘上落在 done/ 的）。 */
    val todayUploaded: Int,
    /** 当前待上传队列。 */
    val pendingClips: Int,
    val pendingBytes: Long,
    /** 最老一段待上传音频的开始时间；队列为空为 0。 */
    val pendingOldestAt: Long,
    /** 本地仍保留的已上传段数。 */
    val doneClips: Int,
    /** 进程内累计的今日成功上传次数（含秒传）。 */
    val uploadedToday: Int,
    val lastSuccessAt: Long,
    val lastError: String,
    val lastErrorAt: Long,
) {
    val hasBacklog: Boolean get() = pendingClips > 0

    /** 一句话给首页用：先回答"存了没有"。 */
    fun headline(): String = when {
        todayClips == 0 && pendingClips == 0 -> "今天还没有录到内容"
        pendingClips == 0 -> "今天 $todayClips 段已全部上传"
        todayUploaded == 0 && pendingClips > 0 -> "今天 $todayClips 段都还在本机，等上传"
        else -> "今天 $todayClips 段，已传 $todayUploaded 段，待传 $pendingClips 段"
    }
}

object Archive {

    private const val PREFS = "archive"
    private const val K_LAST_OK = "last_success_at"
    private const val K_LAST_ERR = "last_error"
    private const val K_ERR_AT = "last_error_at"
    private const val K_UP_DAY = "upload_day"
    private const val K_UP_N = "upload_count"

    private val dayFmt = SimpleDateFormat("yyyy-MM-dd", Locale.US)

    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun snapshot(ctx: Context): ArchiveSnapshot = runCatching {
        val today = dayFmt.format(Date())
        val spool = Spool(ctx)
        val s = spool.statsForDay(today)
        val p = spool.pendingStats()
        val prefs = sp(ctx)
        val upDay = prefs.getString(K_UP_DAY, "").orEmpty()
        ArchiveSnapshot(
            todayClips = s.clips,
            todaySeconds = s.seconds,
            todayBytes = s.bytes,
            todayUploaded = s.uploadedClips,
            pendingClips = p.clips,
            pendingBytes = p.bytes,
            pendingOldestAt = p.oldestStartedAt,
            doneClips = spool.doneCount(),
            uploadedToday = if (upDay == today) prefs.getInt(K_UP_N, 0) else 0,
            lastSuccessAt = prefs.getLong(K_LAST_OK, 0L),
            lastError = prefs.getString(K_LAST_ERR, "").orEmpty(),
            lastErrorAt = prefs.getLong(K_ERR_AT, 0L),
        )
    }.getOrElse {
        ArchiveSnapshot(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, "", 0)
    }

    /** 上传成功（音频 + 元数据都确认）后调用。 */
    fun markUploaded(ctx: Context, count: Int = 1) {
        if (count <= 0) return
        val today = dayFmt.format(Date())
        val p = sp(ctx)
        val n = if (p.getString(K_UP_DAY, "") == today) p.getInt(K_UP_N, 0) else 0
        p.edit()
            .putLong(K_LAST_OK, System.currentTimeMillis())
            .putString(K_UP_DAY, today)
            .putInt(K_UP_N, n + count)
            .apply()
    }

    /**
     * 记录一次失败原因。
     *
     * 要能直接给人看：BDUSS 失效、容量满、文件繁忙，处理方式完全不同。
     * 成功之后自动清掉，避免旧错误一直挂在首页上误导判断。
     */
    fun markError(ctx: Context, message: String) {
        if (message.isBlank()) return
        sp(ctx).edit()
            .putString(K_LAST_ERR, message.take(160))
            .putLong(K_ERR_AT, System.currentTimeMillis())
            .apply()
    }

    fun clearError(ctx: Context) {
        sp(ctx).edit().remove(K_LAST_ERR).remove(K_ERR_AT).apply()
    }

    /** 「3 小时前」这种人话，用于 UI。 */
    fun humanAgo(at: Long, now: Long = System.currentTimeMillis()): String {
        if (at <= 0) return "—"
        val d = now - at
        return when {
            d < 60_000 -> "刚刚"
            d < 3600_000 -> "${d / 60_000} 分钟前"
            d < 24 * 3600_000L -> "${d / 3600_000} 小时前"
            else -> "${d / (24 * 3600_000L)} 天前"
        }
    }

    fun clock(at: Long): String =
        if (at <= 0) "—"
        else SimpleDateFormat("MM-dd HH:mm", Locale.US).format(Date(at))
}
