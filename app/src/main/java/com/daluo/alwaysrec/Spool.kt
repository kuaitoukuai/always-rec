package com.daluo.alwaysrec

import android.content.Context
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.Properties

data class SegmentMeta(
    val id: String,
    val audio: File,
    val createdAt: Long,
    val startedAt: Long,
    val durationMs: Long,
    val bytes: Long,
    val attempts: Int,
    val uploaded: Boolean,
    /** 崩溃后补回来的孤儿片段（没有准确的 durationMs）。 */
    val recovered: Boolean = false,
    /** 录制时的编码码率；老数据的 meta 里没有，为 0。 */
    val bitrate: Int = 0,
    /** 录制时是否启用了 VAD。 */
    val vad: Boolean = true,
)

data class SpoolStats(
    val clips: Int,
    val seconds: Long,
    val bytes: Long,
    /** 其中已经确认传到网盘的段数。 */
    val uploadedClips: Int = 0,
)

/** 待上传队列的整体情况，用于首页「归档」卡片和心跳。 */
data class PendingStats(
    val clips: Int,
    val bytes: Long,
    /** 最老一段的开始时间；队列为空返回 0。 */
    val oldestStartedAt: Long,
)

/**
 * 本地分片仓库。核心原则：**先落盘、上传成功才标记，绝不提前删**。
 *
 * 目录约定：
 *   files/rec/pending/<id>.aac  + <id>.meta   —— 待上传
 *   files/rec/done/<id>.aac     + <id>.meta   —— 已上传，保留若干天供本地回看
 *
 * 用 Properties 而不是 JSON，是为了不引入任何序列化依赖，字段也很少。
 */
class Spool(context: Context, private val keepDays: Int = 3) {

    private val root = File(context.filesDir, "rec").apply { mkdirs() }
    private val pendingDir = File(root, "pending").apply { mkdirs() }
    private val doneDir = File(root, "done").apply { mkdirs() }

    private val stamp = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US)

    /**
     * 片段 id 形如 20261116_143012_4821。
     *
     * 到点续段时，上一段刚封、下一段立刻开，秒级时间戳会撞在一起，
     * 只剩 4 位随机数兜底 —— 真撞上就会两个片段写同一个文件，前一段直接消失。
     * 所以这里落盘前先查一遍，撞了就重新摇。
     */
    fun newId(): String {
        repeat(50) {
            val id = "${stamp.format(Date())}_${(1000..9999).random()}"
            val aac = File(pendingDir, "$id.aac")
            val meta = File(pendingDir, "$id.meta")
            if (!aac.exists() && !meta.exists()) return id
        }
        return "${stamp.format(Date())}_${System.nanoTime() % 10000}"
    }

    fun newAudioFile(id: String): File = File(pendingDir, "$id.aac")

    /** 分片写完时调用，落一份元数据。 */
    fun commit(
        id: String,
        audio: File,
        durationMs: Long,
        startedAt: Long,
        bitrate: Int = 0,
        vad: Boolean = true,
    ) {
        val p = Properties().apply {
            setProperty("id", id)
            setProperty("createdAt", System.currentTimeMillis().toString())
            setProperty("startedAt", startedAt.toString())
            setProperty("durationMs", durationMs.toString())
            setProperty("bytes", audio.length().toString())
            setProperty("attempts", "0")
            setProperty("uploaded", "false")
            // 记下录制时的参数，上传元数据 JSON 时按事实写，而不是按当前默认值猜
            setProperty("bitrate", bitrate.toString())
            setProperty("vad", vad.toString())
        }
        File(pendingDir, "$id.meta").outputStream().use { p.store(it, null) }
    }

    fun pending(): List<SegmentMeta> =
        pendingDir.listFiles { f -> f.name.endsWith(".meta") }
            ?.mapNotNull { readMeta(it) }
            ?.sortedBy { it.createdAt }
            ?: emptyList()

    /**
     * 最近 N 天的片段（待上传 + 已上传都算）。
     *
     * 转写和上传是两条独立链路：上传成功会把 meta 从 pending 挪到 done，
     * 如果转写只看 pending，那么「先传完、后转写」的片段就永远轮不到。
     */
    fun recent(days: Int = 2): List<SegmentMeta> {
        val cutoff = System.currentTimeMillis() - days * 24L * 3600_000L
        return (pending() + (doneDir.listFiles { f -> f.name.endsWith(".meta") }
            ?.mapNotNull { readMeta(it) } ?: emptyList()))
            .filter { it.startedAt >= cutoff }
            .distinctBy { it.id }
            .sortedBy { it.startedAt }
    }

    /**
     * 抢救孤儿片段。
     *
     * 进程被杀 / 崩溃时，正在写的那一片只有 .aac，没有 .meta，
     * 而 pending() 只认 .meta —— 结果这段音频永远传不出去，也不会报错。
     * ADTS 每帧自带头，残缺文件照样能解码，所以启动时补一份 meta 把它救回来。
     *
     * 时长填 0：不重新解码，后端会用容器时长补上。
     */
    fun recoverOrphans(): Int {
        val have = pendingDir.listFiles { f -> f.name.endsWith(".meta") }
            ?.map { it.name.removeSuffix(".meta") }
            ?.toHashSet()
            ?: hashSetOf()

        var n = 0
        pendingDir.listFiles { f -> f.name.endsWith(".aac") }?.forEach { f ->
            val id = f.name.removeSuffix(".aac")
            if (id in have || f.length() < 2_048) return@forEach

            val started = runCatching {
                stamp.parse(id.substringBeforeLast('_'))?.time
            }.getOrNull() ?: f.lastModified()

            val p = Properties().apply {
                setProperty("id", id)
                setProperty("createdAt", f.lastModified().toString())
                setProperty("startedAt", started.toString())
                setProperty("durationMs", "0")
                setProperty("bytes", f.length().toString())
                setProperty("attempts", "0")
                setProperty("uploaded", "false")
                setProperty("recovered", "true")
            }
            runCatching {
                File(pendingDir, "$id.meta").outputStream().use { p.store(it, null) }
                n++
            }
        }
        return n
    }

    fun markAttempt(meta: SegmentMeta, success: Boolean) {
        val metaFile = File(pendingDir, "${meta.id}.meta")
        if (!metaFile.exists()) return
        val p = Properties().apply { metaFile.inputStream().use { load(it) } }
        p.setProperty("attempts", (p.getProperty("attempts")?.toIntOrNull() ?: 0).plus(1).toString())
        if (success) p.setProperty("uploaded", "true")
        metaFile.outputStream().use { p.store(it, null) }
        if (success && meta.audio.exists()) {
            // 只有两个文件都搬进 done 才算迁移完成；任一步失败要把已搬的搬回 pending，
            // 并把 uploaded 标回 false，保证片段仍留在待上传队列里，下一轮可重试。
            val doneAudio = File(doneDir, meta.audio.name)
            val doneMeta = File(doneDir, metaFile.name)
            val audioMoved = meta.audio.renameTo(doneAudio)
            val metaMoved = if (audioMoved) metaFile.renameTo(doneMeta) else false
            if (!audioMoved || !metaMoved) {
                // 回滚：音频成功、meta 失败是常见组合（done 下同名残留等）
                if (audioMoved) doneAudio.renameTo(meta.audio)
                if (metaMoved) doneMeta.renameTo(metaFile)
                p.setProperty("uploaded", "false")
                runCatching { metaFile.outputStream().use { out -> p.store(out, null) } }
            }
        }
    }

    /**
     * 清理已完成且超过保留期的分片。
     * 这是唯一会删音频的地方，且只删「已确认上传成功」的。
     */
    fun pruneUploaded() {
        val cutoff = System.currentTimeMillis() - keepDays * 24L * 3600_000L
        doneDir.listFiles()?.forEach { f ->
            if (f.name.endsWith(".meta")) {
                val created = readProps(f)?.getProperty("createdAt")?.toLongOrNull() ?: return@forEach
                if (created < cutoff) {
                    val id = f.name.removeSuffix(".meta")
                    File(doneDir, "$id.aac").delete()
                    f.delete()
                }
            }
        }
    }

    /**
     * 有录音片段的日期（yyyy-MM-dd，待上传 + 已上传都算）。
     *
     * 「今日记录」原来只按 transcripts 目录下的 .txt 列日期，于是「录了但没解析」的那天
     * 在页面上连日期都翻不到，看起来像凭空丢了一天（2026-11-14/15 就是这样）。
     */
    fun days(): List<String> {
        val out = HashSet<String>()
        for (dir in listOf(pendingDir, doneDir)) {
            dir.listFiles { f -> f.name.endsWith(".aac") }?.forEach { f ->
                val d = f.name.substringBefore('_')
                if (d.length == 8) out.add("${d.substring(0, 4)}-${d.substring(4, 6)}-${d.substring(6, 8)}")
            }
        }
        return out.toList()
    }

    fun stats(): Pair<Int, Long> {
        val files = pendingDir.listFiles { f -> f.name.endsWith(".aac") } ?: return 0 to 0L
        return files.size to files.sumOf { it.length() }
    }

    /** 待上传队列概况：段数、体积、最老一段的开始时间。 */
    fun pendingStats(): PendingStats {
        val pending = pending()
        if (pending.isEmpty()) return PendingStats(0, 0L, 0L)
        return PendingStats(
            clips = pending.size,
            bytes = pending.sumOf { it.audio.length() },
            oldestStartedAt = pending.minOf { it.startedAt },
        )
    }

    /** 已完成（已确认上传）但还在本地保留的段数。 */
    fun doneCount(): Int =
        doneDir.listFiles { f -> f.name.endsWith(".aac") }?.size ?: 0

    /**
     * 最近一次落盘的时间（任一 aac 的最后修改时间）。
     * 看门狗用它判断"录音其实已经停了，只是没人发现"。
     */
    fun lastActivityAt(): Long {
        var max = 0L
        for (dir in listOf(pendingDir, doneDir)) {
            dir.listFiles { f -> f.name.endsWith(".aac") }?.forEach {
                if (it.lastModified() > max) max = it.lastModified()
            }
        }
        return max
    }

    /**
     * 某一天的采集统计。day 格式 yyyy-MM-dd。
     *
     * 时长直接从 .meta 里的 durationMs 累加，不重新解码音频 —— 录的时候已经算好了。
     * uploadedClips 用来回答"今天录的传上去了没有"。
     */
    fun statsForDay(day: String): SpoolStats {
        val prefix = day.replace("-", "")
        var clips = 0
        var ms = 0L
        var bytes = 0L
        var uploaded = 0
        for ((dir, isDone) in listOf(pendingDir to false, doneDir to true)) {
            dir.listFiles { f -> f.name.endsWith(".aac") && f.name.startsWith(prefix) }
                ?.forEach { f ->
                    clips++
                    bytes += f.length()
                    ms += durationOf(f)
                    if (isDone) uploaded++
                }
        }
        return SpoolStats(clips, ms / 1000, bytes, uploaded)
    }

    private fun durationOf(audio: File): Long {
        val meta = File(audio.parentFile, "${audio.nameWithoutExtension}.meta")
        if (!meta.exists()) return 0L
        return runCatching {
            meta.readLines()
                .firstOrNull { it.startsWith("durationMs=") }
                ?.substringAfter("=")
                ?.trim()
                ?.toLongOrNull() ?: 0L
        }.getOrDefault(0L)
    }

    private fun readProps(f: File): Properties? = runCatching {
        Properties().apply { f.inputStream().use { load(it) } }
    }.getOrNull()

    private fun readMeta(metaFile: File): SegmentMeta? {
        val p = readProps(metaFile) ?: return null
        val id = p.getProperty("id") ?: return null
        val audio = File(metaFile.parentFile, "$id.aac")
        if (!audio.exists()) return null
        return SegmentMeta(
            id = id,
            audio = audio,
            createdAt = p.getProperty("createdAt")?.toLongOrNull() ?: 0L,
            startedAt = p.getProperty("startedAt")?.toLongOrNull() ?: 0L,
            durationMs = p.getProperty("durationMs")?.toLongOrNull() ?: 0L,
            bytes = p.getProperty("bytes")?.toLongOrNull() ?: 0L,
            attempts = p.getProperty("attempts")?.toIntOrNull() ?: 0,
            uploaded = p.getProperty("uploaded")?.toBoolean() ?: false,
            recovered = p.getProperty("recovered")?.toBoolean() ?: false,
            bitrate = p.getProperty("bitrate")?.toIntOrNull() ?: 0,
            vad = p.getProperty("vad")?.toBoolean() ?: true,
        )
    }
}
