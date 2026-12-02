package com.daluo.alwaysrec

import android.content.Context
import java.util.Calendar

/**
 * 夜间静默时段（0.7.0 新增）。
 *
 * **为什么不是「到点退出程序」**：
 * Android 14（API 34）起，系统禁止在后台启动 `microphone` 类型的前台服务，
 * 闹钟广播、WorkManager、BOOT_COMPLETED 全都不行 —— 一旦进程真的退出，
 * 第二天早上没有任何合法途径自己把麦克风重新打开（只能靠人点一下）。
 * 用户要的是「晚上别费电，早上自动继续录」，不是「必须我手动点开始」。
 *
 * 所以这里做的是**挂起录音**而不是退出进程：
 *   - 到 [startMin]：释放 AudioRecord、停心跳、停实时文字，前台通知改成「夜间静默」；
 *   - 到 [endMin]：闹钟唤醒 → 重新开麦，继续录。
 * 麦克风释放后 CPU 立刻进入深度休眠，耗电与「App 退出」几乎没差别
 * （差别只是那条 IMPORTANCE_MIN 的静默通知还在）。
 *
 * 默认 23:00 → 07:00，共 8 小时，出厂即开启。
 */
object QuietHours {

    private const val PREFS = "quiet_hours"
    private const val K_ENABLED = "enabled"
    private const val K_START = "start_min"
    private const val K_END = "end_min"

    /** 默认 23:00（1380 分）。 */
    const val DEFAULT_START = 23 * 60

    /** 默认 07:00（420 分）。 */
    const val DEFAULT_END = 7 * 60

    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun enabled(ctx: Context): Boolean = sp(ctx).getBoolean(K_ENABLED, true)

    /** 静默开始（当天第几分钟）。 */
    fun startMin(ctx: Context): Int = sp(ctx).getInt(K_START, DEFAULT_START).coerceIn(0, 1439)

    /** 静默结束（当天第几分钟）。 */
    fun endMin(ctx: Context): Int = sp(ctx).getInt(K_END, DEFAULT_END).coerceIn(0, 1439)

    fun setEnabled(ctx: Context, on: Boolean) {
        sp(ctx).edit().putBoolean(K_ENABLED, on).apply()
        // 关闭时要把已排的闹钟撤掉，否则半夜还会醒一次（白耗电）
        if (on) QuietAlarm.schedule(ctx) else QuietAlarm.cancel(ctx)
    }

    fun setStart(ctx: Context, minuteOfDay: Int) {
        sp(ctx).edit().putInt(K_START, minuteOfDay.coerceIn(0, 1439)).apply()
        QuietAlarm.reschedule(ctx)
    }

    fun setEnd(ctx: Context, minuteOfDay: Int) {
        sp(ctx).edit().putInt(K_END, minuteOfDay.coerceIn(0, 1439)).apply()
        QuietAlarm.reschedule(ctx)
    }

    /** 两段是否等长（用户把开始和结束设成同一个点 = 不静默）。 */
    fun isNoop(ctx: Context): Boolean = startMin(ctx) == endMin(ctx)

    /** 现在（或指定时刻）是否落在静默时段内。 */
    fun isQuietNow(ctx: Context, at: Long = System.currentTimeMillis()): Boolean {
        if (!enabled(ctx) || isNoop(ctx)) return false
        return inWindow(minuteOfDay(at), startMin(ctx), endMin(ctx))
    }

    /**
     * 判断某一分钟是否落在 [s, e) 这个窗口里。
     * s < e 是同一天内的窗口（如 12:00→14:00），s > e 是跨零点的窗口（如 23:00→07:00）。
     */
    private fun inWindow(m: Int, s: Int, e: Int): Boolean = when {
        s == e -> false
        s < e -> m in s until e
        else -> m >= s || m < e
    }

    private fun minuteOfDay(at: Long): Int {
        val c = Calendar.getInstance().apply { timeInMillis = at }
        return c.get(Calendar.HOUR_OF_DAY) * 60 + c.get(Calendar.MINUTE)
    }

    /**
     * 下一个「静默开始」或「静默结束」的时刻（epoch ms）。
     *
     * 闹钟只需要排这两个点：到开始点就该停，到结束点就该开。
     * 每次触发后重新排下一个，所以不需要算「今天还是明天」的复杂逻辑。
     * 留 5 秒余量，避免刚好卡在 23:00:00 的边界上反复横跳。
     */
    fun nextBoundary(ctx: Context, from: Long = System.currentTimeMillis()): Long? {
        if (!enabled(ctx) || isNoop(ctx)) return null
        var best = Long.MAX_VALUE
        for (dayOffset in 0..1) {
            for (min in intArrayOf(startMin(ctx), endMin(ctx))) {
                val c = Calendar.getInstance().apply {
                    timeInMillis = from
                    add(Calendar.DAY_OF_YEAR, dayOffset)
                    set(Calendar.HOUR_OF_DAY, min / 60)
                    set(Calendar.MINUTE, min % 60)
                    set(Calendar.SECOND, 5)
                    set(Calendar.MILLISECOND, 0)
                }
                if (c.timeInMillis > from + 30_000L) best = minOf(best, c.timeInMillis)
            }
        }
        return if (best == Long.MAX_VALUE) null else best
    }

    /** 距离静默时段结束还有多久（静默中才有意义）。 */
    fun millisUntilEnd(ctx: Context, from: Long = System.currentTimeMillis()): Long? {
        if (!isQuietNow(ctx, from)) return null
        val end = nextBoundary(ctx, from) ?: return null
        return (end - from).coerceAtLeast(0)
    }

    /**
     * 最近一个已经过去的边界（开始或结束点）。
     *
     * 看门狗用它把「夜间静默的 8 小时」从"多久没录到东西"里扣掉，
     * 否则每天早上 7:30 都会误报一次「已经 8 小时没有录到新内容」。
     */
    fun lastBoundary(ctx: Context, from: Long = System.currentTimeMillis()): Long? {
        if (!enabled(ctx) || isNoop(ctx)) return null
        var best = Long.MIN_VALUE
        for (dayOffset in -1..0) {
            for (min in intArrayOf(startMin(ctx), endMin(ctx))) {
                val c = Calendar.getInstance().apply {
                    timeInMillis = from
                    add(Calendar.DAY_OF_YEAR, dayOffset)
                    set(Calendar.HOUR_OF_DAY, min / 60)
                    set(Calendar.MINUTE, min % 60)
                    set(Calendar.SECOND, 0)
                    set(Calendar.MILLISECOND, 0)
                }
                if (c.timeInMillis <= from) best = maxOf(best, c.timeInMillis)
            }
        }
        return if (best == Long.MIN_VALUE) null else best
    }

    fun hhmm(minuteOfDay: Int): String =
        "%02d:%02d".format((minuteOfDay / 60) % 24, minuteOfDay % 60)

    /** 设置页 / 首页共用的一句话说明。 */
    fun describe(ctx: Context): String {
        if (!enabled(ctx)) return "已关闭（全天录音）"
        if (isNoop(ctx)) return "未生效（开始与结束时间相同）"
        val span = windowMinutes(ctx)
        return "${hhmm(startMin(ctx))} → ${hhmm(endMin(ctx))}（${span / 60} 小时 ${span % 60} 分）"
    }

    /** 窗口长度（分钟）。 */
    fun windowMinutes(ctx: Context): Int {
        val s = startMin(ctx)
        val e = endMin(ctx)
        return if (e >= s) e - s else e + 1440 - s
    }
}
