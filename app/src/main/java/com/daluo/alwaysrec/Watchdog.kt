package com.daluo.alwaysrec

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import java.util.concurrent.TimeUnit

/**
 * 录音看门狗。
 *
 * 为什么需要它：Android 14+ 不允许后台自动拉起 microphone 类型的前台服务，
 * 所以服务一旦被 ROM 杀掉，程序**没有任何办法自己恢复**，只能等人发现。
 * 11-15 就是这样：心跳在 11:09 停了，当天剩下的时间一段都没录，
 * 而人在看别的页面，完全不知道。
 *
 * 这个 Worker 每 30 分钟检查一次，只做两件事：
 *   1. 服务没在跑 → 发通知"录音已停止，请打开 App 恢复"；
 *   2. 服务在跑、但 6 小时没有新片段 → 提醒可能是麦克风被占用或没人说话。
 *
 * 它不负责上传，也不碰录音数据 —— 只负责在被静默杀死时喊一声。
 */
object Watchdog {

    private const val UNIQUE = "always_rec_watchdog"
    private const val CHANNEL = "always_rec_alerts"
    private const val NOTI_ID = 2001
    private const val PREFS = "watchdog"
    private const val K_LAST_NOTIFY = "last_notify_at"

    /** 同类提醒最多 2 小时一次，不要变成骚扰。 */
    private const val NOTIFY_GAP_MS = 2 * 3600_000L

    /** 服务活着但这么久没有新片段，就提醒一次（静音 6 小时很可能是麦克风被占）。 */
    internal const val SILENT_ALERT_MS = 6 * 3600_000L

    fun schedule(ctx: Context) {
        val req = PeriodicWorkRequestBuilder<WatchdogWorker>(30, TimeUnit.MINUTES).build()
        WorkManager.getInstance(ctx)
            .enqueueUniquePeriodicWork(UNIQUE, ExistingPeriodicWorkPolicy.UPDATE, req)
    }

    internal fun notify(ctx: Context, title: String, text: String) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            return
        }
        val nm = ctx.getSystemService(NotificationManager::class.java) ?: return

        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL, "录音异常提醒", NotificationManager.IMPORTANCE_DEFAULT)
                    .apply { description = "录音服务停止或长时间没有新录音时提醒" },
            )
        }

        val intent = Intent(ctx, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        val pi = PendingIntent.getActivity(
            ctx, 0, intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

        val n = NotificationCompat.Builder(ctx, CHANNEL)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentIntent(pi)
            .setAutoCancel(true)
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .build()
        runCatching { nm.notify(NOTI_ID, n) }
    }

    internal fun canNotify(ctx: Context): Boolean {
        val p = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val last = p.getLong(K_LAST_NOTIFY, 0L)
        if (System.currentTimeMillis() - last < NOTIFY_GAP_MS) return false
        p.edit().putLong(K_LAST_NOTIFY, System.currentTimeMillis()).apply()
        return true
    }
}

class WatchdogWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {

    override suspend fun doWork(): Result {
        val ctx = applicationContext

        /*
         * 夜间静默时段内一律不提醒。
         * 这段时间「没有心跳、没有新片段」是用户自己设的（0.7.0 夜间静默），
         * 半夜弹一条「录音已停止」只会把人吵醒，还会让人以为功能出错了。
         * 真出问题的话，静默一结束、下一轮 Worker 就会照常提醒。
         */
        if (QuietHours.isQuietNow(ctx)) return Result.success()

        // 用户亲手按过「停止录音」：这不是故障，别按小时提醒他。
        if (RecorderService.userStopped(ctx)) return Result.success()

        val last = Spool(ctx).lastActivityAt()

        /*
         * 静默刚结束的那个早上，last 还停在昨晚 22 点多，
         * 直接用 now - last 会算成「9 小时没录到内容」而误报。
         * 这里把基线抬到最近一个静默边界（也就是今早的结束点），
         * 让「多久没录到东西」只统计该录音的那段时间。
         */
        val baseline = maxOf(last, QuietHours.lastBoundary(ctx) ?: 0L)
        val silentFor = if (baseline > 0) System.currentTimeMillis() - baseline else Long.MAX_VALUE

        val problem = when {
            !RecorderService.running ->
                "录音服务已停止。最后一次录到内容：${Archive.humanAgo(last)}。\n" +
                    "Android 14+ 不允许后台自动恢复麦克风，需要手动打开 App 点「开始录音」。"

            silentFor > Watchdog.SILENT_ALERT_MS ->
                "已经 ${silentFor / 3600_000} 小时没有录到新内容。" +
                    "可能是长时间没人说话，也可能麦克风被其他应用占用。"

            else -> null
        }

        if (problem == null) return Result.success()
        if (!Watchdog.canNotify(ctx)) return Result.success()
        Watchdog.notify(ctx, "录音需要处理", problem)
        return Result.success()
    }
}
