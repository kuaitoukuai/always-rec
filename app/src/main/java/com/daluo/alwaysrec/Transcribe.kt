package com.daluo.alwaysrec

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.sync.withLock
import java.util.concurrent.TimeUnit

/**
 * 后台自动转写（手机本地完成，不依赖电脑）。
 *
 * 触发时机：每录完一个片段（SegmentEngine 关闭片段时）就排一次。
 * 策略用 APPEND_OR_REPLACE 而不是 KEEP —— KEEP 会在旧任务运行时丢掉新请求，
 * 新片段就得等下一次事件才转写。
 *
 * 引擎：见 [LocalAsr]，用户选的引擎不可用时按 [AsrSettings.FALLBACK] 回落。
 *
 * 网络约束：**只在 WiFi（UNMETERED）下转写**。识别要把 PCM 传给服务商，
 * 3 分钟音频约 5.8MB，是 aac 的近 3 倍，走蜂窝一天能吃掉几百 MB。
 * 蜂窝期间片段照录照存，任务在队列里等，一进 WiFi 自动补完，一段都不丢。
 *
 * 与上传解耦：上传走另一条 Worker（同样是 WiFi 优先）。
 * 文字落地在本地 transcripts/ 目录，即使上传失败也不会丢。
 * 与上传 Worker 通过 WorkLock.asr 互斥，避免同一段被两次 ASR。
 *
 * 0.6.2 起，失败不再走 `Result.retry()`，改由 [TranscriptionRetry] 记账退避：
 * 只有「确认没人说话」才写空标记，失败到上限写 `_failed/<id>.json` 转人工。
 * 这样既不会把一次超时变成永久空文件，也不会把一次欠费变成无限重试。
 */
class TranscribeWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {

    companion object {
        private const val UNIQUE = "always_rec_transcribe"
        private const val TAG = "AlwaysRec"

        /**
         * 排一次转写。[delayMs] > 0 时按退避时间延后（WorkManager 会持久化，关机也不丢）。
         */
        fun enqueue(ctx: Context, delayMs: Long = 0L) {
            val builder = OneTimeWorkRequestBuilder<TranscribeWorker>()
                .setConstraints(
                    Constraints.Builder()
                        // 只在 WiFi 下转写：PCM 传输体积是 aac 的近 3 倍，不烧蜂窝流量
                        .setRequiredNetworkType(NetworkType.UNMETERED)
                        .build(),
                )
                // WorkManager 自己的重试只在极端情况下兜底，正常退避由 TranscriptionRetry 控制
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
            if (delayMs > 0) builder.setInitialDelay(delayMs, TimeUnit.MILLISECONDS)
            WorkManager.getInstance(ctx)
                .enqueueUniqueWork(UNIQUE, ExistingWorkPolicy.APPEND_OR_REPLACE, builder.build())
        }
    }

    override suspend fun doWork(): Result {
        // 0.6.0 默认不做手机端转写：归档优先，解析交给电脑。
        // 打开开关后行为与 0.5.x 一致，但**不再影响上传**（上传 Worker 已不调用 ASR）。
        if (!AsrSettings.phoneTranscribeEnabled(applicationContext)) return Result.success()
        if (!LocalAsr.available(applicationContext)) return Result.success()

        val ctx = applicationContext
        val spool = Spool(ctx)
        val store = TranscriptStore(ctx)

        var abandoned = 0
        var waiting = 0
        var done = 0

        WorkLock.asr.withLock {
            // 跑两遍：第一遍执行期间可能又有片段封口，
            // 只取一次快照会漏掉它们（评审报告 P1-6）。
            repeat(2) { pass ->
                // recent 而不是 pending：上传成功会把 meta 挪进 done，
                // 只看 pending 的话「先传完再转写」的片段永远轮不到。
                val todo = spool.recent(2)
                    .filterNot { store.exists(it.id) }
                    // 已转人工的不再碰（否则每次运行都白撞一次配额）
                    .filterNot { TranscriptionRetry.abandoned(ctx, it.id) }
                    // 还没到退避时间的也不碰
                    .filter { TranscriptionRetry.due(ctx, it.id) }
                // 必须是 return@repeat：用 return@withLock 会跳出整个锁体，
                // 第一遍为空时第二遍根本不跑，封片期间产生的新片段要等下一轮。
                if (todo.isEmpty()) return@repeat

                for (meta in todo) {
                    val r = LocalAsr.transcribe(ctx, meta.audio)
                    when {
                        // 有文字：落盘 + 补传 txt + 清账
                        r.text != null -> {
                            store.save(meta.id, r.text)
                            // 文本走独立的补传队列：音频归档早就不等它了，
                            // 这里只是让网盘上多一份 *.txt，后端可以省一次 ASR。
                            UploadWorker.queueText(ctx, meta.id, r.text.ifEmpty { " " })
                            TranscriptionRetry.clear(ctx, meta.id)
                            done++
                        }

                        // 调用成功但没内容：写个空文件当作"已处理"标记，
                        // 否则统计里会被误算成"没解析"。这是**唯一**该写空标记的分支。
                        r.ok -> {
                            store.save(meta.id, "")
                            UploadWorker.queueText(ctx, meta.id, " ")
                            TranscriptionRetry.clear(ctx, meta.id)
                            done++
                        }

                        // 失败：记账退避。解码失败只给 3 次机会（多半是文件或解码器问题），
                        // 其余按 5 次、最长退到 24 小时。到顶写 _failed 转人工。
                        else -> {
                            val max = if (r.note.contains("解码")) {
                                TranscriptionRetry.DECODE_ATTEMPTS
                            } else {
                                TranscriptionRetry.MAX_ATTEMPTS
                            }
                            val n = TranscriptionRetry.recordFailure(ctx, meta.id, r.note, max)
                            if (n >= max) {
                                abandoned++
                                android.util.Log.w(
                                    TAG,
                                    "转写放弃 ${meta.id}（$n 次，已转人工）: ${r.note.ifBlank { "无原因" }}",
                                )
                            } else {
                                waiting++
                                android.util.Log.w(
                                    TAG,
                                    "转写失败 ${meta.id} 第 $n 次" +
                                        " [${LocalAsr.current(ctx)?.key ?: "无引擎"}]: " +
                                        r.note.ifBlank { "（无原因，检查引擎是否吞了异常）" },
                                )
                            }
                        }
                    }
                }
            }
        }

        // 转写完立刻推动上传，否则用户要等 15 分钟的周期任务才能在网盘上看到
        if (done > 0) runCatching { UploadWorker.runOnWifi(ctx) }

        // 收尾排下一次：把「还没转写的片段」按最晚到期时间交给 WorkManager 定时唤醒。
        // 不用 Result.retry() 的原因：它的指数退避从 30 秒起，和这里 5m/30m/2h/12h 的
        // 两套节奏会互相打架 —— 前者会让失败片段每 30 秒白撞一次配额。
        val remaining = spool.recent(2)
            .filterNot { store.exists(it.id) }
            .map { it.id }
        val next = TranscriptionRetry.nextDueInMs(ctx, remaining)
        if (next != null) enqueue(ctx, next)

        if (abandoned > 0 || waiting > 0) {
            android.util.Log.i(
                TAG,
                "本轮转写：完成 $done，退避中 $waiting，转人工 $abandoned；" +
                    "下次 ${next?.let { "${it / 60_000} 分钟后" } ?: "不再排期"}",
            )
        }

        return Result.success()
    }
}
