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
 * 引擎：优先百度短语音识别（看 BaiduAsr 的注释），没配凭据才回落到阿里。
 *
 * 网络约束：**只在 WiFi（UNMETERED）下转写**。识别要把 PCM 传给百度，
 * 55 秒音频约 1.7 MB，是 aac 的 4 倍，走蜂窝一天能吃掉几百 MB。
 * 蜂窝期间片段照录照存，任务在队列里等，一进 WiFi 自动补完，一段都不丢。
 *
 * 与上传解耦：上传走另一条 Worker（同样是 WiFi 优先）。
 * 文字落地在本地 transcripts/ 目录，即使上传失败也不会丢。
 * 与上传 Worker 通过 WorkLock.asr 互斥，避免同一段被两次 ASR。
 */
class TranscribeWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {

    companion object {
        private const val UNIQUE = "always_rec_transcribe"

        fun enqueue(ctx: Context) {
            val req = OneTimeWorkRequestBuilder<TranscribeWorker>()
                .setConstraints(
                    Constraints.Builder()
                        // 只在 WiFi 下转写：PCM 上传体积是 aac 的 4 倍，不烧蜂窝流量
                        .setRequiredNetworkType(NetworkType.UNMETERED)
                        .build(),
                )
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
                .build()
            WorkManager.getInstance(ctx)
                .enqueueUniqueWork(UNIQUE, ExistingWorkPolicy.APPEND_OR_REPLACE, req)
        }
    }

    override suspend fun doWork(): Result {
        if (!LocalAsr.available(applicationContext)) return Result.success()

        val spool = Spool(applicationContext)
        val store = TranscriptStore(applicationContext)

        var failed = 0
        var done = 0

        WorkLock.asr.withLock {
            // 跑两遍：第一遍执行期间可能又有片段封口，
            // 只取一次快照会漏掉它们（评审报告 P1-6）。
            repeat(2) { pass ->
                // recent 而不是 pending：上传成功会把 meta 挪进 done，
                // 只看 pending 的话「先传完再转写」的片段永远轮不到。
                val todo = spool.recent(2).filterNot { store.exists(it.id) }
                // 必须是 return@repeat：用 return@withLock 会跳出整个锁体，
                // 第一遍为空时第二遍根本不跑，封片期间产生的新片段要等下一轮。
                if (todo.isEmpty()) return@repeat

                for (meta in todo) {
                    val r = LocalAsr.transcribe(applicationContext, meta.audio)
                    if (!r.ok) {
                        android.util.Log.w(
                            "AlwaysRec",
                            "转写失败 ${meta.id} [${LocalAsr.current(applicationContext)?.key ?: "无引擎"}]: " +
                                r.note.ifBlank { "（无原因，检查引擎是否吞了异常）" },
                        )
                    }
                    when {
                        r.text != null -> {
                            store.save(meta.id, r.text)
                            applicationContext
                                .getSharedPreferences("asr_decode_failures", Context.MODE_PRIVATE)
                                .edit().remove(meta.id).apply()
                            done++
                        }
                        // 调用成功但没内容：写个空文件当作"已处理"标记，
                        // 否则统计里会被误算成"没解析"
                        r.ok -> {
                            store.save(meta.id, "")
                            done++
                        }
                        // 解码失败不一定是文件坏了：MediaCodec 被占用、系统升级后解码器
                        // 暂不可用、超时拿到半截 PCM 都会走到这里。先有限重试，
                        // 连续 3 次仍失败才认定为永久损坏写空标记。
                        r.note.startsWith("解码") -> {
                            val sp = applicationContext
                                .getSharedPreferences("asr_decode_failures", Context.MODE_PRIVATE)
                            val n = sp.getInt(meta.id, 0) + 1
                            sp.edit().putInt(meta.id, n).apply()
                            if (n >= 3) {
                                store.save(meta.id, "")
                                sp.edit().remove(meta.id).apply()
                                done++
                            } else {
                                android.util.Log.w("AlwaysRec", "解码失败 ${meta.id} 第 $n 次，稍后重试")
                                failed++
                            }
                        }
                        else -> failed++
                    }
                }
            }
        }

        // 转写完立刻推动上传，否则用户要等 15 分钟的周期任务才能在网上看到
        if (done > 0) runCatching { UploadWorker.runOnWifi(applicationContext) }

        // 收尾再看一眼：本次运行期间又封片的，追加一次任务。
        // 用 APPEND_OR_REPLACE 追加在自己后面是安全的（KEEP 会被自己挡住）。
        if (failed == 0 && spool.recent(2).any { !store.exists(it.id) }) {
            enqueue(applicationContext)
        }

        return if (failed == 0) Result.success() else Result.retry()
    }
}
