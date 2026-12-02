package com.daluo.alwaysrec

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build

/**
 * 夜间静默的定时器。
 *
 * 两条线各管一半，缺一不可：
 *  1. **23:00 停** —— 服务自己看着表停（录音时 CPU 本来就是醒的，读帧循环每秒查一次
 *     比闹钟更准，也不会因为系统压闹钟而晚停十几分钟）。
 *  2. **07:00 开** —— 必须靠 [AlarmManager]，因为静默期间 CPU 深度休眠，
 *     coroutine 的 delay 会被一起冻住，只有 `RTC_WAKEUP` 闹钟能把机器叫醒。
 *
 * Android 12+ 精确闹钟需要 `SCHEDULE_EXACT_ALARM` 权限，且用户可以随时撤销；
 * 拿不到就退回 `setAndAllowWhileIdle`（允许晚几分钟，但不会不响）。
 * 国产 ROM 还会额外限制「自启动」，所以 App 被后台清掉时这里也无能为力 ——
 * 那种情况由 [QuietReceiver] 发一条通知提醒用户点一下。
 */
object QuietAlarm {

    private const val REQ_CODE = 3301

    fun schedule(ctx: Context) {
        val at = QuietHours.nextBoundary(ctx) ?: run {
            cancel(ctx)
            return
        }
        val am = ctx.getSystemService(AlarmManager::class.java) ?: return
        val pi = pendingIntent(ctx)
        val exact = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            runCatching { am.canScheduleExactAlarms() }.getOrDefault(false)
        } else {
            true
        }
        runCatching {
            if (exact) {
                am.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, pi)
            } else {
                am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, pi)
            }
        }
    }

    /** 改过设置后重排：先把旧的撤掉，避免同一个 PendingIntent 上叠两条。 */
    fun reschedule(ctx: Context) {
        cancel(ctx)
        schedule(ctx)
    }

    fun cancel(ctx: Context) {
        val am = ctx.getSystemService(AlarmManager::class.java) ?: return
        runCatching { am.cancel(pendingIntent(ctx)) }
    }

    /** 精确闹钟是否可用（设置页用它决定是否提示用户去系统里放行）。 */
    fun canScheduleExact(ctx: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) return true
        val am = ctx.getSystemService(AlarmManager::class.java) ?: return false
        return runCatching { am.canScheduleExactAlarms() }.getOrDefault(false)
    }

    private fun pendingIntent(ctx: Context): PendingIntent {
        val i = Intent(ctx, QuietReceiver::class.java)
            .setAction(QuietReceiver.ACTION_QUIET_TICK)
        return PendingIntent.getBroadcast(
            ctx,
            REQ_CODE,
            i,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
    }
}

/**
 * 静默边界到点时的广播。
 *
 * 它是**唯一**能在 CPU 休眠时把 App 叫醒的入口，所以这里的逻辑必须足够短、
 * 足够稳：不联网、不解析、不算统计，只做三件事 —— 开/停录音、必要时提醒、排下一个闹钟。
 */
class QuietReceiver : BroadcastReceiver() {

    companion object {
        const val ACTION_QUIET_TICK = "com.daluo.alwaysrec.action.QUIET_TICK"
    }

    override fun onReceive(ctx: Context, intent: Intent?) {
        if (intent?.action != ACTION_QUIET_TICK) return

        val app = ctx.applicationContext
        val quiet = QuietHours.isQuietNow(app)

        if (quiet) {
            // 到点了该停。服务在跑时读帧循环最迟 1 秒内自己会停，
            // 这里再补一次信号，让「正在录的那一段」立刻收尾（不留半截文件）。
            if (RecorderService.running) RecorderService.pauseForQuiet(app)
        } else {
            if (RecorderService.running) {
                RecorderService.requestResume(app)
            } else if (!RecorderService.userStopped(app)) {
                // 夜里服务被系统杀掉了。早上没法自己去开麦克风（Android 14+ 限制），
                // 只能发一条通知让用户点一下 —— 这是所有常驻录音 App 的共同天花板。
                // 用户自己按过「停止录音」的就不提醒了，那不是故障。
                Watchdog.notify(
                    app,
                    "该开始录音了",
                    "夜间静默已结束（${QuietHours.hhmm(QuietHours.endMin(app))}）。" +
                        "录音服务在夜里被系统停止了，点这条通知打开 App 点「开始录音」即可恢复。",
                )
            }
        }

        // 边界是一次性的，排下一个（今晚的开始点 / 明早的结束点）
        QuietAlarm.schedule(app)
    }
}
